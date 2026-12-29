# Docker deployment

You need Docker Compose and an HTTPS reverse proxy. The container redirects plain
HTTP to HTTPS, so opening port 8000 directly in a browser will not work. To try
the app without a proxy, use the quick start in the [README](../README.md).

## Configure and pull

```bash
cp deploy/production.env.example .env.production
chmod 600 .env.production
python3.12 -c 'import secrets; print(secrets.token_urlsafe(64))'
```

Put the generated value in `SECRET_KEY`. Set the real domain in ALLOWED_HOSTS and
CSRF_TRUSTED_ORIGINS. Keep `localhost` in ALLOWED_HOSTS for the local health probe,
or set HEALTHCHECK_HOST to another allowed host. Never commit this file. Compose
sets DEBUG=False and container storage paths regardless of example native paths.
Pre-built multi-architecture images (`linux/amd64` and `linux/arm64`) are published
to `ghcr.io/jl-678/jobcrm:latest` (override with `JOBCRM_IMAGE`, e.g., to pin a
version tag). No secret is needed during image build; collectstatic uses a transient
build key. The base image tracks maintained Python 3.12 slim Debian; requirements are pinned.

```bash
docker compose config --quiet
docker compose pull
```

To build the image locally from source instead of pulling from GitHub Container
Registry, pass the build override file:

```bash
docker compose -f compose.yaml -f compose.build.yaml build
```

Named volumes `data`, `media`, and `backups` persist across container replacement.
Use the same Compose project name/directory on upgrades (`-p jobcrm` is an option
if consistently used on **every** command). Never use `down --volumes` for routine
operations. Keep active SQLite storage on a local disk, never SMB/NFS. Media and
backups contain private personal data; restrict host and Docker access.

The image runs as UID/GID 10001. Code and collected static remain root-owned;
only persistent data/media/backups mount points are owned by the service account. New named volumes inherit the image directories'
ownership. For existing volumes migrated from a different UID, repair ownership
during a maintenance window. If replacing named volumes with bind mounts, create
the host directories first with UID/GID 10001 and mode 0700, for example on Linux:
`sudo install -d -o 10001 -g 10001 -m 0700 /srv/jobcrm/data /srv/jobcrm/media /srv/jobcrm/backups`.
Do not run the web process as root or make these paths world-writable.

## Initialize and start

```bash
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py createsuperuser
docker compose up -d web notifications
docker compose ps
docker compose logs --tail=100 web notifications
```

Startup does not apply migrations. Gunicorn is the exec-form main command;
TERM permits a 30-second graceful drain within Compose's 45-second stop period.
The default is one worker/two threads to keep SQLite write contention modest.
Automatic restart is `unless-stopped`; an unhealthy status alone does not force
Docker to restart an otherwise running process. Investigate failed probes.

Compose publishes the app on `127.0.0.1:8000` only, so just this machine can reach
it. Change the port with `JOBCRM_PORT`. If your proxy runs on another host, set
`JOBCRM_BIND_ADDRESS` to a private address and use a firewall so only the proxy
can connect. Compose trusts forwarded headers, so anyone who can reach this port
directly could fake them.

## HTTPS proxy

Configure TLS and forward the original valid Host. Strip incoming forwarding
headers and replace `X-Forwarded-Proto` with the proxy's actual scheme. Compose
already sets `TRUST_PROXY_HEADERS=True`; without a correct header, HTTPS
redirects will loop.

Example directives inside an existing Nginx **HTTPS** server's location `/`:

```nginx
proxy_pass http://127.0.0.1:8000;
proxy_set_header Host $host;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Forwarded-Host "";
```

Set an appropriate request-body limit for multi-document uploads (20 MiB per
file) and request timeouts at the proxy. Do not configure an alias for media.
WhiteNoise handles `/static/`; private PDF view/download URLs remain Django views.
Restrict or rate-limit public access to `/health/` at the proxy if appropriate;
it returns only ok/unavailable. Local HTTP health probes bypass HTTPS redirects,
not Host validation. Verify valid HTTPS login and uploaded-document authorization
before admitting users. HSTS is off until you enable it in [settings](production-settings.md).

## Commands, upgrades and backups

Running container: `docker compose exec web python manage.py <command>`.
Stopped service: `docker compose run --rm web python manage.py <command>`.
Management commands inherit the same environment and persistent volumes.

For a routine update, run from the repository:

```bash
bash scripts/update-docker.sh
```

The script uses `.env.production` by default, or `JOBCRM_ENV_FILE` if set. If the
existing deployment uses a custom Compose project name, pass the **same** name:

```bash
bash scripts/update-docker.sh -p jobcrm
# Example of a protected environment file in another directory:
JOBCRM_ENV_FILE=/secure/jobcrm.env bash scripts/update-docker.sh -p jobcrm
```

Compose global options (such as `-p` and `--env-file`) are forwarded to every
Compose command. `--env-file` supplies Compose interpolation variables;
`JOBCRM_ENV_FILE` selects the container's application environment file. Existing
exported settings such as `JOBCRM_PORT` still apply. The script resolves the
repository directory itself, so invoking it by absolute path also works.

The script asks `Download the latest version from the repository? [Y/n]`.
Press Enter to accept Yes. If you enter `n`, it asks
`Do you want to pull an older version? [y/N]`:

- No (or Enter) rebuilds the current local checkout, skipping Git checks/downloads.
- Yes fetches repository history and asks for a full or abbreviated Git commit ID
  (at least seven hexadecimal characters). Invalid, unavailable, or ambiguous IDs
  prompt again. End-of-input cancels before Docker is touched.

Older-version selection requires a clean tracked checkout and uses the current
branch's configured remote, falling back to `origin` when unavailable. Git fetch
expands shallow clones to obtain history; a missing commit may also be requested
directly from the remote. Network/authentication errors during the initial fetch
stop the update with the running services untouched. Untracked-file collisions
are protected by Git's normal checkout checks.

The selected commit is checked out with detached HEAD before the normal backup,
build, migration, and startup steps. Branch history is preserved. The script loads
its functions before checkout so it can finish even if that commit contains an
older copy of this script. Subsequent invocations use the script at the selected
commit. To resume latest-branch updates, first run `git switch YOUR_DEPLOYMENT_BRANCH`
and then rerun the update script.

**Selecting older code does not restore the database or media to an older state.**
The backup taken during this run captures the current data. If the target code
requires an older schema, restore its matching earlier data backup using the
[recovery procedure](backups.md) before serving it; this script does not reverse
migrations or automatically restore data. The target commit must contain the
Docker/Compose deployment configuration expected by the script.

When Yes is selected at the initial latest-version prompt, the script pulls the latest code from the current branch's configured
upstream using `git pull --ff-only --no-rebase --no-autostash`. Configure that
branch to track the GitHub branch you deploy. Commit or stash tracked changes
before running it; detached checkouts, missing upstreams, divergent history,
and pull failures stop the update before touching Docker or stopping web.
Git authentication must already be configured on the deployment host.

It then checks Docker/configuration and requires an existing web container, retains
its image under a unique `jobcrm:before-update-...` tag, stops all project services, backs up SQLite
and media to `/app/backups/before-update-<timestamp>-<pid>.tar.gz`, pulls the latest
pre-built image (or rebuilds locally when `--build` is passed or an older Git commit
is selected), runs migrations, and waits up to 120 seconds
for the service to become healthy. After a successful health check, it removes
the retained previous image tag; Docker deletes the old image if no other tags
or containers require it. Cleanup uses no force or broad pruning. If cleanup
fails, the updated service stays running and a warning identifies the retained
tag. Failed updates retain the previous image for recovery.
Named volumes are preserved. **The app is
offline during backup, build, and migration.** Stop any other database/media
writers before running it. This helper targets the default SQLite deployment.
It does not alter your environment file or prune unrelated
images or backups. It requires Docker Compose with `up --wait --wait-timeout` support
([Docker reference](https://docs.docker.com/reference/cli/docker/compose/up/)).

If a step fails, the script exits immediately and reports the failed stage,
backup destination, and retained image tag. Web may remain stopped or unhealthy;
inspect `docker compose ps` and `docker compose logs --tail=100 web notifications` using the
same project/environment options. Fix the problem before retrying. For a failure
before migrations, `docker compose start web` can restart the existing container.
After migrations have started, review the schema and the recovery procedure
below before returning to an older image. Backups stay in the backups volume;
copy them to a separate protected location as described in [backups](backups.md).

The equivalent manual procedure is:

Upgrade with all writes stopped:

1. `docker compose stop web` (wait for graceful shutdown; stop any other writers).
2. Take a verified snapshot as described in [backups](backups.md).
3. Pull the updated image (`docker compose pull`), or build locally from source
   with `docker compose -f compose.yaml -f compose.build.yaml build`.
4. `docker compose run --rm web python manage.py migrate`.
5. `docker compose up -d`; inspect health, logs, login, data and a document.

Retain the prior image/code and pre-upgrade backup. Rollback after a schema change
requires restoring the matching database and media together, not just the old
image. Do not run destructive reverse migrations automatically.

Configuration is described in [production settings](production-settings.md).

## Notification worker

Compose defines `web` and `notifications`, sharing the same application image,
environment, and persistent volumes. The worker runs `notification_worker` and
publishes no ports. Run one notification worker; the database claim mechanism
also guards against ordinary overlapping delivery attempts. No Redis or broker is required.
Configure providers and delivery rules using [task notifications](notifications.md).

`scripts/update-docker.sh` stops **all** project services before backing up or
migrating, including notification writers. This also works on an older deployment
that only has a web container. It updates the shared image once, migrates, starts
both services, and waits for both health checks before removing the retained image
tag. The worker heartbeat advances only after a successful batch. On a failed
upgrade, inspect both services and keep the backup; the script does not roll back
schema changes. Ensure custom external writers are stopped separately.
