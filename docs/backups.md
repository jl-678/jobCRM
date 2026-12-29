# Consistent SQLite backups and staged restore

The backup command is for SQLite plus local private media. Archives contain
personal data and, with --config-file, deployment secrets. Store them privately
(mode 0600), outside MEDIA_ROOT and outside disposable container storage. Copy
verified archives to another protected location according to your own retention
policy. Nothing here schedules backups for you.

## Download a local copy from Account

Sign in as an administrator (a Django superuser), open **Account → Local backup**,
and choose **Download backup**. The browser downloads a timestamped `.tar.gz`
archive containing the complete SQLite database, all uploaded files under media,
and the same checksummed metadata used by the command-line backup. This includes
every account/workspace and credential hashes, so ordinary workspace owners and
staff accounts cannot download a full backup. API read tokens cannot authorize it.

The download requires an authenticated browser session, current workspace
membership, and a CSRF-protected POST. Keep the archive private. It contains no
application/Docker image, production environment file, or external provider data.
Continue backing up deployment secrets/configuration separately.

Online downloads use a short-lived SQLite `BEGIN IMMEDIATE` writer lock while the
database and media are copied into private staging storage. Other SQLite writes
may wait during that interval. The database snapshot includes committed WAL data;
document-reference checks and record counts are read from the copied database.
Compression and browser transfer happen after the writer lock is released.
If the database is already busy or a referenced file is missing, the download fails
with an Account message; no incomplete archive is returned. Private staging files
are removed after generation, and the temporary archive is closed/removed when
the response finishes or is closed.

Use this feature with SQLite and local filesystem storage. Keep administrative
migrations and out-of-band media changes stopped during generation. For large
datasets that exceed the web server/proxy request timeout or available temporary
disk space, use the stopped-writer command-line procedure below. The command-line
backup and Docker update script retain their existing stopped-writer requirement.
Neither path schedules backups automatically.

Restore a downloaded archive using the verification/staging and deliberate live
recovery instructions below, or use the browser recovery flow described next.

## Recover by uploading a downloaded backup

1. Sign in as an administrator and open **Account → Local backup → Recover from
   a backup**.
2. Upload the `.tar.gz` file. Uploading only validates and stages the archive;
   current records and files remain unchanged.
3. Review its creation time, application version, record counts, and administrator
   usernames. The backup must have an active administrator with a workspace.
4. Enter your **current** administrator password, check the replacement confirmation,
   and choose **Restore this backup**. The upload expires after 30 minutes and is
   bound to the uploading administrator and workspace. Cancel removes a pending
   upload without changing current data.
5. After recovery, sign in using credentials from the backup. All browser sessions
   are cleared, including sessions stored inside the backup.

Recovery replaces all accounts/workspaces, records, and media. Later changes are
removed. Settings and application code stay as configured; an archived environment
file is never activated. API credential state and reminder state come from the
backup, so any changes made to them after that backup are also reverted.

Archives are checked for unsafe paths/links, duplicate entries, size/member limits,
file inventories and SHA-256 hashes, SQLite integrity/foreign keys, document
references, and model record counts. These checks detect damage, not the origin of
an archive: upload your own trusted backups. The database schema and applied
migration history must match the running app. Use matching code and the manual
server procedure for older incompatible schemas. No automatic migration runs
against an uploaded database.

Before changing live data, recovery saves a complete safety archive at:

```text
BACKUP_ROOT/recovery/<recovery-id>/before-restore.tar.gz
```

An exclusive filesystem gate drains existing web requests/downloads and reminder
batches, then pauses new ones during installation. The gate is shared across web
workers and the notification container through the SQLite data directory. Keep
other administrative commands, migrations, scripts, and out-of-band file changes
stopped during recovery. All deployed web/worker processes must run this release
before using recovery; an older process does not participate in its gate.

The SQLite backup API restores into the existing database file instead of renaming
it under open connections. Media contents are replaced without renaming the media
mount point, so Docker's existing data/media volumes remain in use. Temporary media
copies use the reserved `.jobcrm-restore-` prefix and are removed after installation.

If installation fails, the app attempts to restore the safety archive automatically.
If the process is interrupted or rollback cannot finish, a durable recovery journal
keeps requests and reminders paused with HTTP 503. **Do not delete the journal to
bypass this pause.** Recover the pre-restore data pair with:

```bash
# Native: run with the same protected environment and paths as the web app.
python manage.py recover_interrupted_restore

# Docker: use the same Compose project and application environment.
docker compose exec web python manage.py recover_interrupted_restore
# If web is stopped, use a one-off container sharing its volumes instead:
docker compose run --rm --no-deps web python manage.py recover_interrupted_restore
```

The command recovers the saved database and media, clears browser sessions, and
only then removes the journal. Keep the safety archive until recovery is accepted.
If this command fails, inspect its recovery directory and use the manual procedure
below with all services stopped. The journal lives beside SQLite as
`.jobcrm-recovery.json`; the adjacent `.jobcrm-operation.lock` coordinates processes.

Configure `BACKUP_ROOT` as a private writable directory outside media/static paths.
Docker explicitly uses `/app/backups` on its persistent backups volume. The native
production example uses `/var/lib/jobcrm/backups`; native development defaults to
`./backups`. Pending uploads, staged data, and safety archives are private server
files. Completed recoveries retain their safety archive; expired unused uploads
remain on the server until an administrator removes their recovery directories.
Never remove a directory referenced by an active recovery journal.

Browser defaults are 512 MiB compressed upload, 5 GiB extracted payload, and 100,000
archive members, configured through `BACKUP_UPLOAD_MAX_BYTES`,
`BACKUP_EXTRACT_MAX_BYTES`, and `BACKUP_EXTRACT_MAX_MEMBERS`. Also configure the HTTPS
proxy's body-size limit and web/proxy timeouts for the expected archive size. Leave
space for upload/staging, the safety archive, and temporary copies of both media
sets. Use manual offline recovery for data too large for a web request. Recovery
requires file-backed SQLite, local filesystem storage, and the shared local data
volume; PostgreSQL/remote media and multi-host SQLite are unsupported.

## Stop writers first

SQLite's online backup API makes the database copy consistent, but it cannot
atomically snapshot documents. **Stop the web service and every other writer**
(including administrative commands/uploads/deletions), and wait for workers to
drain. Keep all writers stopped for the complete snapshot. The required
`--writers-stopped` option is an operator acknowledgement, not an automatic lock
or proof that other processes have stopped. Do not claim a consistent recovery
point if this procedure was not followed.

Docker:

```bash
docker compose stop
docker compose run --rm web python manage.py backup --writers-stopped --output /app/backups/before-upgrade.tar.gz
docker compose up -d
# Copy the archive out; the backup named volume also survives container replacement.
docker compose cp web:/app/backups/before-upgrade.tar.gz ./backups/before-upgrade.tar.gz
```

Create a private local `backups` directory before the last command. Use a unique
filename for each backup; the command refuses overwriting an archive. If the
web service is still stopped, use a one-off container sharing the backups volume
to copy out the archive, or start web after the snapshot. Save `.env.production`
separately in a protected location; it is not mounted inside the container by
env_file. APP_REVISION can identify a release/commit in backup metadata.

Native (same wrapper as the native deployment guide):

```bash
sudo systemctl stop jobcrm
sudo -u jobcrm /opt/jobcrm/.venv/bin/python /opt/jobcrm/scripts/manage_production.py --env-file /etc/jobcrm/jobcrm.env backup --writers-stopped --output /var/lib/jobcrm/backups/before-upgrade.tar.gz --config-file /etc/jobcrm/jobcrm.env
sudo systemctl start jobcrm
```

If backup fails, investigate before upgrading. Exit status is nonzero and no
complete archive is published. A backup includes:

- `db.sqlite3`, copied with Python's SQLite online backup API, including committed
  WAL contents when WAL is enabled; no unsafe live-file copy is used.
- `media/`, with every document version. Missing referenced files or media
  symlinks/special files cause failure rather than an ambiguous backup.
- `metadata.json`: UTC timestamp, VERSION, optional APP_REVISION, Python/Django
  versions, per-model record counts, non-secret configuration and SHA-256 hashes.
- Optional `deployment.env` from --config-file; otherwise back up your protected
  environment file separately. Never publish backup archives.

## Verify and stage without overwriting anything

Use matching application code and Python 3.12. This command only verifies/stages;
it never installs a backup into live storage:

```bash
python scripts/restore_backup.py /safe/backup.tar.gz /safe/new-restore-staging
```

The destination must not exist. The script rejects traversal/links/special files,
checks the file inventory and hashes, SQLite quick_check and foreign keys, and
creates private staged data. It never switches live configuration or overwrites
an existing directory. On failure its newly created staging directory is removed.
Hashes detect corruption; they do not authenticate an untrusted archive. Only
restore archives from your trusted backup store.

For Docker, use the same script inside a one-off web container, with a **new**
staging directory on the persistent backups volume, for example:
`docker compose run --rm web python scripts/restore_backup.py /app/backups/backup.tar.gz /app/backups/restore-staging`.

## Deliberate live recovery

1. Block application writes, stop Gunicorn/all writers, and keep the current data
   intact as a rollback copy. Ensure enough disk space for both copies.
2. Verify/stage the selected backup using matching code as above. Review metadata
   version, configuration and record counts; protect any staged environment file.
3. Prefer **new empty data and media directories/volumes**. Copy staged db.sqlite3
   and the complete media tree there. Do not merge with old media or retain old
   SQLite `-wal`/`-shm` sidecars alongside a replaced database. Retain the original
   database and sidecars together in their stopped rollback location.
4. Restore ownership/permissions for jobcrm (UID/GID 10001 in Docker); SQLite needs
   write access to the containing directory. Use 0700 directories/0600 data files.
5. Point SQLITE_PATH/MEDIA_ROOT (or Compose mounts in a reviewed override) to the
   recovered pair. Restore appropriate environment configuration separately;
   never blindly activate a configuration from an untrusted archive.
6. With writers still stopped, run `check` and inspect schema/migrations before
   applying any upgrade. Compare per-model counts to metadata using the same
   application's ORM; the isolated smoke test demonstrates this workflow.
7. Start the application behind the proxy. Verify login, representative records,
   authorized document download/PDF view, and health; check logs. Retain the
   stopped original data until recovery has been accepted.

Never delete named volumes or run restore against live data as a shortcut.
Practice this once with a copy before you need it.
