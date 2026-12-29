# Workflow

## Job fields

Each job has four independent fields. You set them; nothing changes them automatically.

| Field | Question it answers | Values (default first) |
| --- | --- | --- |
| Status | Where is this in the hiring process? | identified, applied, interviewing, offer, on_hold, closed |
| Interest | How much do I want it? | medium, high, low |
| Outreach plan | How will I approach the hiring team? | not_set, warm_intro_first, full_sequence, qualify_first, apply_only |
| Networking status | How far has my network got me? | not_assessed, cold, outreach_underway, warm_connection, referral_secured, engaged |

Outreach plans:

- **warm_intro_first:** wait for an introduction before any cold outreach.
- **full_sequence:** run the three-touch sequence described below.
- **qualify_first:** ask about unknowns such as pay or location, then decide.
- **apply_only:** apply without outreach.

Networking status: *cold* means no helpful connection, *outreach_underway* means you are waiting on replies, *warm_connection* means someone can help, *referral_secured* means the introduction or referral happened, and *engaged* means you are talking with the hiring team.

Task **priority** is separate. It means urgency and has nothing to do with job interest.

An active job is flagged as inactive when its last activity (or its creation, if it has none) is older than `JOB_INACTIVITY_DAYS`, 14 by default. Editing a job or completing a task does not reset that clock.

## Exploring

Exploring holds jobs and people you might pursue. Entries never appear in job counts, tasks or activity history.

**Jobs.** Save a posting URL; company, title and notes are optional. The app never fetches the page. Saving the same URL again opens the existing entry. **Pursue** lets you review the details, choose or create a company, and create a job with status Identified, or link an existing job without changing it.

**People.** Only a first name is required. **Convert to contact** creates a contact or links an existing one. Possible duplicates must be resolved by you. Converting creates no tasks or activities.

Dismissed entries can be restored. The original saved entry is kept after promotion or conversion.

## Activities and tasks

An activity is something that happened. A task is something to do. Either can link to a company, a job and any number of contacts.

- Activities record a **direction**: outbound, inbound or unknown.
- **Log activity & complete** on a task records what happened and closes the task in one step.
- Completing a task by itself does not create an activity.
- Deleting a job, company or contact keeps the related activities and tasks and clears the link. Deleting a job also deletes its uploaded documents.

Both use a **networking type**: general networking, hiring team outreach, job/company networking, or job follow-up.

## Outreach sequences

A sequence tracks up to three touches for one person, for one job or for no job.

| Touch | Purpose | Suggested timing |
| --- | --- | --- |
| 1 | Introduction | |
| 2 | Personal follow-up | 5–7 business days after touch 1 |
| 3 | Optional, only with something useful to add | 7–10 business days after touch 2 |

Business days are Monday to Friday; holidays are not excluded. The dates are suggestions. No task exists until you save it, and nothing is sent for you.

- Log an activity with a cold outreach stage, or send an email with one, to record a touch. Recording touch 2 or 3 completes its follow-up task.
- **They responded** pauses the remaining follow-ups. Declined, closed and no longer pursuing cancel them.
- Closing a job ends its sequences. Putting it on hold pauses them.
- Two jobs at the same company have separate sequences.

## Upgrading a database from before the four job fields

New installs can ignore this. For an existing SQLite database, stop everything that writes to it, then preview and apply:

```bash
python manage.py migrate_job_fields --report /safe/path/dry-run.json
python manage.py migrate_job_fields --apply --writers-stopped \
  --backup /safe/path/before.sqlite3 --report /safe/path/review.json
python manage.py migrate
```

The command backs up the database and reports every changed job. To undo it, restore the backup with the older code. For PostgreSQL, take a native backup and run `migrate`.
