#!/usr/bin/env bash
# Pull the latest checkout and update an existing Docker Compose deployment.
set -Eeuo pipefail

usage() {
  cat <<'HELP'
Usage: bash scripts/update-docker.sh [--build] [Docker Compose global options]

Optionally pull the current branch from its upstream, back up SQLite and media,
pull the latest pre-built image (or rebuild locally with --build), migrate, and
restart web and the notification worker.
Remove the previous image after the updated service passes its health check.
Prompts to download the latest code [Y/n]; press Enter to accept Yes.
Choose No for a second prompt: pull an older version [y/N].
Choose No again to deploy the current checkout, or Yes to enter a Git commit ID.
Older-version selection fetches and validates the commit, checks it out detached,
and builds that commit locally.
Downloading requires a clean tracked checkout. Latest requires a branch/upstream;
older-version selection uses that branch's remote, or origin when unavailable.
The app is offline during backup, image update, and migration.
Stop any other processes that write to the database or uploaded files first.

Examples:
  bash scripts/update-docker.sh
  bash scripts/update-docker.sh -p jobcrm
  bash scripts/update-docker.sh --build -p jobcrm
  JOBCRM_ENV_FILE=/secure/jobcrm.env bash scripts/update-docker.sh

Use the same project name and environment settings as the existing deployment.
Latest pulls are fast-forward-only. Selecting old code does not restore old data.
This script does not remove volumes or restore data.
HELP
}

if [[ "${1:-}" == '--help' || "${1:-}" == '-h' ]]; then
  usage
  exit 0
fi

# Load the entire function before pulling: Git may replace this script on disk.
main() {
  project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
  cd -- "$project_dir"
  build_from_source=false
  compose_args=()
  for arg in "$@"; do
    if [[ "$arg" == '--build' ]]; then
      build_from_source=true
    else
      compose_args+=("$arg")
    fi
  done
  phase='preflight'
  service_stopped=false
  backup_path=''
  previous_image=''

  on_error() {
    local status=$?
    trap - ERR
    printf '\nUpdate failed during %s (exit %s).\n' "$phase" "$status" >&2
    if [[ "$service_stopped" == true ]]; then
      printf 'The web or notification worker service may be stopped or unhealthy. Check Compose status and logs.\n' >&2
      printf 'No automatic rollback was attempted; migrations may have changed the schema.\n' >&2
    fi
    if [[ -n "$backup_path" ]]; then
      printf 'Backup destination: %s (only complete if the backup step succeeded).\n' "$backup_path" >&2
    fi
    if [[ -n "$previous_image" ]]; then
      printf 'Previous image retained as: %s\n' "$previous_image" >&2
    fi
    exit "$status"
  }
  trap on_error ERR

  require_clean_checkout() {
    command -v git >/dev/null || { printf 'Git is required to update the checkout.\n' >&2; exit 1; }
    checkout_status="$(git status --porcelain --untracked-files=no)"
    if [[ -n "$checkout_status" ]]; then
      printf 'Commit or stash tracked changes before updating. The web service has not been stopped.\n' >&2
      exit 1
    fi
  }

  select_older_version() {
    local branch remote commit_id resolved_commit
    require_clean_checkout
    branch="$(git symbolic-ref --quiet --short HEAD || true)"
    remote='origin'
    if [[ -n "$branch" ]]; then
      remote="$(git config --get "branch.$branch.remote" || true)"
      remote="${remote:-origin}"
    fi
    printf 'Fetching available versions from %s...\n' "$remote"
    if [[ "$(git rev-parse --is-shallow-repository)" == true ]]; then
      git fetch --unshallow --tags -- "$remote"
    else
      git fetch --tags -- "$remote"
    fi
    while true; do
      printf 'Git commit ID (full or abbreviated, at least 7 hexadecimal characters): '
      if ! IFS= read -r commit_id; then
        printf '\nNo response received. Update cancelled.\n' >&2
        exit 1
      fi
      if [[ ! "$commit_id" =~ ^[[:xdigit:]]{7,64}$ ]]; then
        printf 'Invalid commit ID. Enter a full or abbreviated hexadecimal Git commit ID.\n' >&2
        continue
      fi
      commit_id="$(printf '%s' "$commit_id" | tr '[:upper:]' '[:lower:]')"
      resolved_commit=''
      if ! resolved_commit="$(git rev-parse --verify --end-of-options "$commit_id^{commit}" 2>/dev/null)"; then
        # A full hash may exist remotely without being in the fetched branch history.
        if ! git fetch -- "$remote" "$commit_id"; then
          printf 'Commit could not be downloaded. Check the ID and try again.\n' >&2
          continue
        fi
        if ! resolved_commit="$(git rev-parse --verify --end-of-options "$commit_id^{commit}" 2>/dev/null)"; then
          printf 'Commit not found or ambiguous. Check the ID and try again.\n' >&2
          continue
        fi
      fi
      git switch --detach "$resolved_commit"
      build_from_source=true
      printf 'Selected commit: %s (detached HEAD; branch history is unchanged).\n' "$resolved_commit"
      printf 'This selects application code only; existing database and media are not restored.\n'
      break
    done
  }

  phase='Git update'
  while true; do
    printf 'Download the latest version from the repository? [Y/n] '
    if ! IFS= read -r download_latest; then
      printf '\nNo response received. Update cancelled.\n' >&2
      exit 1
    fi
    case "$download_latest" in
      ''|[Yy]|[Yy][Ee][Ss])
        require_clean_checkout
        git symbolic-ref --quiet HEAD >/dev/null
        git rev-parse --verify '@{upstream}' >/dev/null
        printf 'Pulling the latest code from the current branch upstream...\n'
        git pull --ff-only --no-rebase --no-autostash
        break
        ;;
      [Nn]|[Nn][Oo])
        while true; do
          printf 'Do you want to pull an older version? [y/N] '
          if ! IFS= read -r download_older; then
            printf '\nNo response received. Update cancelled.\n' >&2
            exit 1
          fi
          case "$download_older" in
            [Yy]|[Yy][Ee][Ss]) select_older_version; break ;;
            ''|[Nn]|[Nn][Oo]) printf 'Skipping download; deploying the current checkout.\n'; break ;;
            *) printf 'Please enter Y or N, or press Enter for No.\n' ;;
          esac
        done
        break
        ;;
      *) printf 'Please enter Y or N, or press Enter for Yes.\n' ;;
    esac
  done

  phase='Docker preflight'
  compose=(docker compose --project-directory "$project_dir" -f "$project_dir/compose.yaml")
  if [[ "$build_from_source" == true && -f "$project_dir/compose.build.yaml" ]]; then
    compose+=(-f "$project_dir/compose.build.yaml")
  fi
  if [[ ${#compose_args[@]} -gt 0 ]]; then
    compose+=("${compose_args[@]}")
  fi
  command -v docker >/dev/null || { printf 'Docker is required. Install/start Docker and try again.\n' >&2; exit 1; }
  docker compose version >/dev/null
  docker info >/dev/null
  "${compose[@]}" config --quiet
  up_help="$("${compose[@]}" up --help)"
  if [[ "$up_help" != *'--wait-timeout'* ]]; then
    printf 'Update Docker Compose to a version supporting up --wait and --wait-timeout.\n' >&2
    exit 1
  fi
  container_id="$("${compose[@]}" ps --all --quiet web)"
  if [[ -z "$container_id" || "$container_id" == *$'\n'* ]]; then
    printf 'Expected one existing web container. Check the Compose project name and environment.\n' >&2
    printf 'For a first installation, follow docs/docker-deployment.md.\n' >&2
    exit 1
  fi

  stamp="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  previous_image="jobcrm:before-update-$stamp"
  image_id="$(docker inspect --format '{{.Image}}' "$container_id")"
  docker image tag "$image_id" "$previous_image"
  printf 'Retained previous image: %s\n' "$previous_image"

  phase='stopping application writers'
  # Stop every service, including workers, before taking a consistent backup.
  # No service names: this also supports upgrading older web-only deployments.
  service_stopped=true
  "${compose[@]}" stop

  phase='backup'
  backup_path="/app/backups/before-update-$stamp.tar.gz"
  "${compose[@]}" run --rm --no-deps -T --pull never web \
    python manage.py backup --writers-stopped --output "$backup_path"

  if [[ "$build_from_source" == true ]]; then
    phase='image build'
    "${compose[@]}" build --pull web
  else
    phase='image pull'
    "${compose[@]}" pull web
  fi

  phase='database migrations'
  "${compose[@]}" run --rm --no-deps -T --pull never web python manage.py migrate --noinput

  phase='startup and health check'
  "${compose[@]}" up --detach --no-deps --no-build --pull never --wait --wait-timeout 120 web notifications
  service_stopped=false
  "${compose[@]}" ps web notifications

  phase='previous image cleanup'
  # Remove only this update's retained tag. Docker preserves other tags and refuses
  # to remove images still needed by containers; never force removal or prune.
  if docker image rm "$previous_image"; then
    printf 'Removed previous image tag: %s\n' "$previous_image"
    previous_image=''
  else
    printf 'Warning: update succeeded, but the previous image could not be removed: %s\n' "$previous_image" >&2
  fi

  printf '\nUpdate complete. Backup saved in the backups volume: %s\n' "$backup_path"
  if [[ -n "$previous_image" ]]; then
    printf 'Previous image retained as: %s\n' "$previous_image"
  fi
}

main "$@"
