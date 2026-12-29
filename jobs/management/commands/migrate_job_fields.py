"""Dry-run and verify the one-time job field migration without touching task history."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

PLANS = {'high': 'full_sequence', 'medium': 'qualify_first', 'low': 'apply_only'}
STATUSES = {'networking': 'identified', 'applied_working': 'applied'}
TARGETS = [('jobs', '0009_job_fields'), ('activities', '0006_activity_direction')]


def fingerprints():
    """Hash every column except the newly added direction, with stable row order."""
    result = {}
    with connection.cursor() as cursor:
        tables = connection.introspection.table_names(cursor)
        for table in ('tasks_task', 'tasks_task_contacts', 'activities_activity', 'activities_activity_contacts',
                      'outbound_email_outboundemail', 'outreach_outreachsequence', 'outreach_outreachfollowup'):
            if table not in tables:
                continue
            columns = sorted(col.name for col in connection.introspection.get_table_description(cursor, table) if col.name != 'direction')
            quote = connection.ops.quote_name
            cursor.execute(f"SELECT {', '.join(map(quote, columns))} FROM {quote(table)} ORDER BY {quote('id')}")
            digest, count = hashlib.sha256(), 0
            for row in cursor:
                digest.update((json.dumps(row, default=str, ensure_ascii=False) + '\n').encode())
                count += 1
            result[table] = {'columns': columns, 'count': count, 'sha256': digest.hexdigest()}
    return result


def snapshot():
    executor = MigrationExecutor(connection)
    apps = executor.loader.project_state(list(executor.loader.applied_migrations)).apps
    Job, Saved = apps.get_model('jobs', 'JobOpportunity'), apps.get_model('jobs', 'SavedJob')
    legacy = any(field.name == 'priority' for field in Job._meta.fields)
    jobs = []
    for job in Job.objects.order_by('id'):
        old = {'status': job.status, 'priority': job.priority} if legacy else None
        plan = ('full_sequence' if job.status == 'applied_working' else PLANS[job.priority]) if legacy else job.outreach_plan
        jobs.append({'id': str(job.pk), 'workspace_id': str(job.workspace_id), 'title': job.title, 'old': old,
                     'status': STATUSES.get(job.status, job.status) if legacy else job.status,
                     'interest': job.priority if legacy else job.interest, 'outreach_plan': plan,
                     'networking_status': job.networking_status,
                     'notes_appended': bool(legacy and (job.status in STATUSES or plan != PLANS[job.priority]))})
    saved_field = 'priority' if legacy else 'interest'
    saved = [{'id': str(item.pk), 'interest': getattr(item, saved_field)} for item in Saved.objects.order_by('id')]
    pending = executor.migration_plan(TARGETS)
    prerequisites = [f'{migration.app_label}.{migration.name}' for migration, _ in pending
                     if (migration.app_label, migration.name) not in TARGETS]
    report = {'generated_at': timezone.now().isoformat(), 'dry_run': True, 'already_migrated': not legacy,
              'prerequisite_migrations': prerequisites,
              'status_history': 'No structured status history is stored; activities, tasks and API audits are retained.',
              'unconverted_history': [], 'jobs': jobs, 'exploring': saved,
              'steps': {'add_outreach_plan': len(jobs) if legacy else 0,
                        'map_outreach_plan': len(jobs) if legacy else 0,
                        'rename_priority_to_interest': len(jobs) if legacy else 0,
                        'rename_exploring_priority_to_interest': len(saved) if legacy else 0,
                        'map_status': sum(bool(j['old'] and j['old']['status'] in STATUSES) for j in jobs),
                        'convert_status_history': 0,
                        'append_notes': sum(j['notes_appended'] for j in jobs)},
              'preserved_tables': fingerprints()}
    with connection.cursor() as cursor:
        cursor.execute('SELECT COUNT(*) FROM activities_activity')
        report['steps']['existing_activity_direction_unknown'] = cursor.fetchone()[0] if legacy else 0
    return report


def write_report(path, report):
    # Review data is private; never overwrite an earlier migration report.
    with path.open('x') as stream:
        os.chmod(path, 0o600)
        json.dump(report, stream, indent=2)
        stream.write('\n')


def finish_report(path, report):
    """Keep the durable pre-migration report if writing the final report fails."""
    import tempfile
    descriptor, temporary = tempfile.mkstemp(prefix='.job-fields-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(report, stream, indent=2)
            stream.write('\n')
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Command(BaseCommand):
    help = 'Dry run by default. --apply requires stopped writers, a new SQLite backup path and a new report path.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--writers-stopped', action='store_true')
        parser.add_argument('--backup', type=Path)
        parser.add_argument('--report', type=Path)

    def handle(self, *args, **options):
        report = snapshot()
        path = options['report']
        if path and path.exists():
            raise CommandError('Report already exists; choose a new path.')
        if not options['apply']:
            if path:
                write_report(path, report)
            self.stdout.write(json.dumps(report, indent=2))
            return
        if report['already_migrated']:
            raise CommandError('Already migrated; use the original report for pre-migration values.')
        if report['prerequisite_migrations']:
            raise CommandError('Older migrations must be applied before this field migration. '
                               'No backup or database changes made. See docs/workflow.md. Pending: '
                               + ', '.join(report['prerequisite_migrations']))
        if not options['writers_stopped'] or not options['backup'] or not path:
            raise CommandError('--apply requires --writers-stopped, --backup and --report. Stop web/MCP/background writers first.')
        if connection.vendor != 'sqlite':
            raise CommandError('For PostgreSQL: stop writers, save this dry-run report, take a native backup, then run migrate. See docs/workflow.md.')
        backup = options['backup']
        if backup.exists():
            raise CommandError('Backup already exists; choose a new path.')
        # SQLite backup API provides a consistent snapshot, unlike copying a WAL database.
        with backup.open('xb'):
            os.chmod(backup, 0o600)
        with sqlite3.connect(str(connection.settings_dict['NAME'])) as source, sqlite3.connect(str(backup)) as destination:
            source.backup(destination)
        report['backup'] = str(backup.resolve())
        write_report(path, report)  # Durable pre-migration values even if migration fails.
        MigrationExecutor(connection).migrate(TARGETS)
        actual = snapshot()
        expected = [{k: v for k, v in row.items() if k not in ('old', 'notes_appended')} for row in report['jobs']]
        observed = [{k: v for k, v in row.items() if k not in ('old', 'notes_appended')} for row in actual['jobs']]
        unchanged = report['preserved_tables'] == actual['preserved_tables']
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM activities_activity WHERE direction <> 'unknown'")
            unknown = cursor.fetchone()[0] == 0
        report.update(dry_run=False, verified=expected == observed and report['exploring'] == actual['exploring'] and unchanged and unknown,
                      after_preserved_tables=actual['preserved_tables'], existing_activities_unknown=unknown)
        finish_report(path, report)
        if not report['verified']:
            raise CommandError(f'Migration verification failed. Preserve the backup and inspect {path}.')
        self.stdout.write(self.style.SUCCESS(f'Migrated and verified {len(expected)} jobs. Review report: {path}'))
