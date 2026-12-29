# Settings

Settings come from environment variables. Start with `.env.example` for local use or `deploy/production.env.example` for a server. Variables already set in the environment win over `.env`. Relative paths start at the project folder.

## Core

| Variable | Default | Notes |
| --- | --- | --- |
| `DEBUG` | `True` | Must be `False` on a server; Gunicorn refuses to start otherwise |
| `SECRET_KEY` | random at each start | Required when `DEBUG=False` |
| `ALLOWED_HOSTS` | localhost addresses | Required when `DEBUG=False`; `*` is rejected |
| `CSRF_TRUSTED_ORIGINS` | empty | Full HTTPS origins, comma separated |
| `TIME_ZONE` | `UTC` | Decides what counts as today, in the app and the API |
| `JOB_INACTIVITY_DAYS` | `14` | When an active job is flagged as quiet |
| `LOG_LEVEL` | `INFO` | |

## Storage

| Variable | Default | Notes |
| --- | --- | --- |
| `SQLITE_PATH` | `data/db.sqlite3` | Keep it on a local disk, never a network share |
| `MEDIA_ROOT` | `media` | Private uploads; never serve this folder |
| `BACKUP_ROOT` | `backups` | Private |
| `STATIC_ROOT` | `staticfiles` | Output of `collectstatic` |
| `BACKUP_UPLOAD_MAX_BYTES` | 512 MiB | Browser restore limits |
| `BACKUP_EXTRACT_MAX_BYTES` | 5 GiB | |
| `BACKUP_EXTRACT_MAX_MEMBERS` | `100000` | |
| `DB_ENGINE` | `sqlite` | `postgresql` is available but untested |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | | PostgreSQL only |

## HTTPS and proxy

| Variable | Default | Notes |
| --- | --- | --- |
| `SECURE_SSL_REDIRECT` | on when `DEBUG=False` | `/health/` is exempt |
| `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | on when `DEBUG=False` | |
| `TRUST_PROXY_HEADERS` | `False` | Compose sets it to `True`. Turn it on only when every request comes through a proxy that replaces `X-Forwarded-Proto`. |
| `SECURE_HSTS_SECONDS` | `0` | Turn on once HTTPS works. `check --deploy` warns until you do. |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS`, `SECURE_HSTS_PRELOAD` | `False` | |

## Server

| Variable | Default |
| --- | --- |
| `GUNICORN_BIND` | `127.0.0.1:8000` |
| `GUNICORN_WORKERS`, `GUNICORN_THREADS` | `1`, `2` |
| `GUNICORN_TIMEOUT` | `60` seconds |
| `HEALTHCHECK_HOST` | `localhost`; must be in `ALLOWED_HOSTS` |
| `JOBCRM_ENV_FILE` | `.env.production` (Compose) |
| `JOBCRM_IMAGE` | `ghcr.io/jl-678/jobcrm:latest` (Compose) |
| `JOBCRM_BIND_ADDRESS`, `JOBCRM_PORT` | `127.0.0.1`, `8000` (Compose) |
| `APP_REVISION` | `unknown`; recorded in backups |

## Email and reminders

See [email](email.md) and [notifications](notifications.md) for `EMAIL_*`, `CRM_EMAIL_*`, `DEFAULT_FROM_EMAIL`, `APP_BASE_URL` and `PUSHOVER_APP_TOKEN`.

`/health/` is public and returns only `ok` or `unavailable`.
