# jobCRM

A self-hosted CRM for running a job search: jobs, companies, people, conversations and follow-ups in one place.

I vibecoded this, mostly with OpenAI Codex, to answer one question: *who should I follow up with today?* It is a personal project shared as is. Read the code before trusting it with your data.

A separate MCP server, jobcrm-mcp, lets an AI assistant such as Claude read and update the CRM through the API. The CRM works fully without it.

## What it does

- **Today:** overdue and upcoming tasks, active jobs, and jobs that have gone quiet.
- **Jobs:** status, interest, outreach plan and networking status are four separate fields, because how much you want a job and how you plan to pursue it are different questions.
- **Contacts and companies:** link people to jobs and keep the full history of each conversation.
- **Activities and tasks:** what happened, and what needs to happen next.
- **Exploring:** a holding area for jobs and people you haven't committed to yet.
- **Outreach sequences:** suggested follow-up tasks that pause when someone replies.
- **Documents:** resumes and cover letters stored per job (PDF, DOCX, TXT).
- **Optional:** reminders by email or Pushover, and sending email from the app after you preview and confirm it.

Built with Python 3.12, Django 5.2, SQLite, Bootstrap and HTMX. There is no JavaScript build step.

## Quick start (macOS or Linux)

You need Python 3.12. From the project folder:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open <http://127.0.0.1:8000/> and sign in with the account you just created. There is no public sign-up. Add more accounts in `/admin/`; each gets its own private workspace.

Before regular use, set `SECRET_KEY` in `.env`. Without it, everyone is signed out whenever the server restarts. Generate one with:

```bash
python -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())'
```

Also set `TIME_ZONE`, which decides what counts as "today."

### Try it with demo data

```bash
python manage.py load_demo_data
```

This adds a separate `demo` account and prints its password. Every person and company in it is made up, and dates are set relative to today. It does not touch other accounts. Run it with `--replace` to rebuild the demo.

`runserver` is for local use only. To run it as a service, see [Docker](docs/docker-deployment.md) or [native Linux](docs/native-production.md).

## Your data

Everything stays on your machine: the database in `data/`, uploads in `media/`, backups in `backups/`. Git ignores all three, along with `.env`.

The database will hold private conversations with real people. Don't expose the app to the internet without HTTPS, and don't commit or share those folders. If you connect an AI assistant, whatever it reads goes to that AI provider.

## Documentation

| Guide | Covers |
| --- | --- |
| [Workflow](docs/workflow.md) | Fields, Exploring, activities, tasks and outreach sequences |
| [Email](docs/email.md) | Optional sending, preview and recovery |
| [Notifications](docs/notifications.md) | Email and Pushover reminders |
| [Backups](docs/backups.md) | Backup, restore and recovery |
| [Docker](docs/docker-deployment.md) / [Native Linux](docs/native-production.md) | Running it as a service |
| [Settings](docs/production-settings.md) | Environment variables |
| [API](docs/api.md) | Tokens, scopes and endpoints ([OpenAPI](docs/api-openapi.json)) |

## Tests

```bash
python manage.py check
python manage.py test
python manage.py makemigrations --check --dry-run
python manage.py export_api_schema --check
```

Tests use temporary databases and never touch your data. Some browser-script tests need Node.js and are skipped without it.

## Known limits

- SQLite is the supported database. PostgreSQL settings exist but have not been tested.
- One workspace per account, with no sharing between users.
- Uploads are checked for file type, not scanned for malware.
- There is no login rate limiting. Add it at your proxy if the app is reachable by others.

## License

[MIT](LICENSE). Bootstrap and HTMX are included under their own licenses in `static/vendor/`.
