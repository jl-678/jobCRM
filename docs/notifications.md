# Task notifications

Task reminders are off until you turn them on under Account. They use the same mail
server settings as [outbound email](email.md) but are controlled separately.
Reminders for [outreach sequences](workflow.md#outreach-sequences) stop when the
sequence pauses or ends.

Reminders are sent to the task assignee using personal preferences under Account.
Enable Email, Pushover, or both. Set a delivery time, IANA timezone such as
America/New_York, and default lead time (initially 1 day at 09:00). Each task can
use those defaults, turn reminders off, choose 0–365 days before its due date,
or specify an exact date/time. The exact timestamp field uses the app timezone
shown beside the field. Relative reminders use the recipient's notification timezone.

Email and Pushover reminders include the task's linked contact names. Tasks with
no linked contacts show `Contacts: None`.

New tasks use assignee defaults, including tasks created through the API. Channels start disabled, so configure Account
before expecting alerts. Tasks without a due date need an exact timestamp reminder.
Calendar days are used, rather than fixed 24-hour offsets. Spring DST gaps move
forward to the equivalent valid local time; repeated autumn times use the first occurrence.

## Server configuration

Set these in the production environment file, using the supplied example:

- `APP_BASE_URL`: browser-reachable HTTPS address, used for task links. If empty,
  messages omit the link. Normal authentication applies when opening tasks.
- `PUSHOVER_APP_TOKEN`: register a Pushover application and store its token here.
  Enter your personal Pushover user key under Account. Alerts use normal priority.
- `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`,
  `DEFAULT_FROM_EMAIL`: authenticated SMTP provider settings.
- `EMAIL_USE_TLS=True` for STARTTLS (usually port 587), or `EMAIL_USE_SSL=True`
  for implicit TLS (usually port 465). Do not enable both.

The server needs outbound SMTP access and HTTPS access to api.pushover.net.
Pushover clients must be set up on the receiving devices. Provider credentials
remain server-side. Personal email addresses and Pushover user keys are stored
in the database and included in database backups; protect these as private data.
Provider errors in delivery history are sanitized to avoid storing credentials.

Use Account's Save and test buttons to validate each enabled channel. These send
one immediate test with a bounded network timeout; task delivery runs in the worker.
A successful provider acceptance does not guarantee inbox/device arrival.

## Docker operations

For an existing deployment use `bash scripts/update-docker.sh` with your usual
Compose project arguments. It stops all project services, backs up, builds,
migrates, and starts both web and notifications with health checks.

For a new installation follow the Docker deployment guide, then:

```bash
docker compose up -d web notifications
docker compose ps
docker compose logs --tail=100 notifications
```

The worker checks every minute and uses the same image, environment, and data
volume as web, without publishing ports. Its health check monitors a successful
batch heartbeat. Restart policy is `unless-stopped`; Docker does not restart a
container solely because it is unhealthy. Monitor Compose health and logs.

For native development, run a separate terminal process:

```bash
python manage.py notification_worker
```

Use `python manage.py notification_worker --once` for a single batch. To inspect
email locally, set `EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend`.
Do not use the console backend for production delivery.

## Delivery behavior

A batch reconciles reminders with current tasks and preferences. Changes take
effect on the next batch. Completing a task, turning reminders off, disabling a
channel, removing workspace membership, or deactivating the assignee cancels pending
notifications. Moving a due date or changing an assignee replaces pending deliveries.
Deleting a task deletes its delivery history. An already accepted message cannot
be recalled; an edit racing an outbound request may still allow that request.

Transient failures retry up to five attempts with increasing delays. Permanent
provider errors stop retries. Channels track delivery independently. An interrupted
attempt has a five-minute lease before recovery. Provider timeouts or crashes after
acceptance can cause a duplicate; exactly-once external delivery is not guaranteed.
Messages over 24 hours late are marked missed, including after prolonged downtime.
Tasks created after their reminder time send on the next batch if within that window.

Account shows your 20 most recently scheduled deliveries and their status/errors.
Reopening a completed task does not resend a reminder already sent for that same
recipient, channel, and timestamp. Changing the reminder timestamp creates a new
reminder. Changing personal defaults also reschedules pending tasks that inherit
them. Repeated overdue alerts and daily digests are not included.
