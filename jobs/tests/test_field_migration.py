"""Exercise the deploy command against an actual legacy database, never the live DB."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from django.conf import settings
from django.test import SimpleTestCase


class JobFieldMigrationTests(SimpleTestCase):
    def test_dry_run_backup_mapping_and_preservation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, 'DB_ENGINE': 'sqlite', 'SQLITE_PATH': str(root / 'legacy.sqlite3'),
                   'MEDIA_ROOT': str(root / 'media'), 'BACKUP_ROOT': str(root / 'backups'),
                   'DEBUG': 'True', 'LOG_LEVEL': 'ERROR'}

            def run(*args):
                result = subprocess.run([sys.executable, str(settings.BASE_DIR / 'manage.py'), *args],
                                        cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result

            run('shell', '-c', '''
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
ex = MigrationExecutor(connection)
previous = {'jobs': '0008_jobcontact_updated_at', 'activities': '0005_alter_activity_networking_type'}
targets = [(app, previous.get(app, name)) for app, name in ex.loader.graph.leaf_nodes()]
ex.migrate(targets)
apps = ex.loader.project_state(targets).apps
User, Workspace = apps.get_model('accounts','User'), apps.get_model('core','Workspace')
u = User.objects.create(username='legacy')
w = Workspace.objects.create(name='Legacy workspace')
Job = apps.get_model('jobs','JobOpportunity')
for status in ('identified','networking','applied','applied_working','interviewing','offer','on_hold','rejected','withdrawn','closed'):
    for priority in ('high','medium','low'):
        Job.objects.create(workspace=w,title=status+' '+priority,status=status,priority=priority,networking_status='referral_secured',notes='Original notes')
job=Job.objects.get(title='applied_working low')
contact=apps.get_model('contacts','Contact').objects.create(workspace=w,first_name='Recruiter')
task=apps.get_model('tasks','Task').objects.create(workspace=w,job=job,assigned_to=u,title='Retain urgency',priority='high')
a=apps.get_model('activities','Activity').objects.create(workspace=w,job=job,created_by=u,subject='Old touch',outreach_stage='touch_1')
a.contacts.add(contact)
apps.get_model('outreach','OutreachSequence').objects.create(workspace=w,job=job,contact=contact)
apps.get_model('outbound_email','OutboundEmail').objects.create(workspace=w,job=job,created_by=u,subject='Keep draft',body='Original body')
apps.get_model('jobs','SavedJob').objects.create(workspace=w,url='https://example.test/job',priority='low')
''')
            dry_path, report_path, backup = root / 'dry.json', root / 'review.json', root / 'backup.sqlite3'
            run('migrate_job_fields', '--report', str(dry_path))
            dry = json.loads(dry_path.read_text())
            self.assertTrue(dry['dry_run'])
            self.assertEqual(dry['steps']['map_status'], 6)
            self.assertEqual(dry['steps']['append_notes'], 6)
            self.assertEqual(dry['steps']['map_outreach_plan'], 30)
            self.assertEqual(dry['steps']['existing_activity_direction_unknown'], 1)
            run('migrate_job_fields', '--apply', '--writers-stopped', '--backup', str(backup), '--report', str(report_path))
            report = json.loads(report_path.read_text())
            self.assertTrue(report['verified'])
            self.assertFalse(report['dry_run'])
            self.assertTrue(backup.exists())
            self.assertEqual(report['preserved_tables'], report['after_preserved_tables'])
            self.assertEqual(len(report['jobs']), 30)
            self.assertTrue(all(j['networking_status'] == 'referral_secured' for j in report['jobs']))
            self.assertTrue(all(j['interest'] == j['old']['priority'] for j in report['jobs']))
            self.assertTrue(all(j['outreach_plan'] == 'full_sequence' for j in report['jobs'] if j['old']['status'] == 'applied_working'))
            run('shell', '-c', '''
from jobs.models import JobOpportunity, SavedJob
from activities.models import Activity
from accounts.models import User
job=JobOpportunity.objects.get(title='applied_working low')
assert job.status == 'applied'
assert job.notes.startswith('Original notes\\n[')
assert 'status was applied_working; priority was low' in job.notes
assert JobOpportunity.objects.get(title='identified high').notes == 'Original notes'
assert SavedJob.objects.get().interest == 'low'
assert Activity.objects.get().direction == 'unknown'
a=Activity.objects.create(workspace=job.workspace,job=job,created_by=User.objects.get(username='legacy'),subject='New')
assert a.direction == 'outbound'
job.status='interviewing'; job.save()
assert job.networking_status == 'referral_secured'
''')

    def test_older_migrations_are_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / 'old.sqlite3'
            env = {**os.environ, 'DB_ENGINE': 'sqlite', 'SQLITE_PATH': str(database),
                   'MEDIA_ROOT': str(root / 'media'), 'DEBUG': 'True', 'LOG_LEVEL': 'ERROR'}
            command = [sys.executable, str(settings.BASE_DIR / 'manage.py')]
            seed = subprocess.run(command + ['shell', '-c', '''
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
MigrationExecutor(connection).migrate([('jobs','0008_jobcontact_updated_at'),('activities','0002_add_interview_activity_types')])
'''], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True)
            self.assertEqual(seed.returncode, 0, seed.stdout + seed.stderr)
            before = database.read_bytes()
            backup, report = root / 'backup.sqlite3', root / 'report.json'
            result = subprocess.run(command + ['migrate_job_fields', '--apply', '--writers-stopped',
                '--backup', str(backup), '--report', str(report)], env=env, cwd=settings.BASE_DIR,
                capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Older migrations', result.stderr)
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse(backup.exists())
            self.assertFalse(report.exists())

    def test_collapse_terminal_job_statuses_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, 'DB_ENGINE': 'sqlite', 'SQLITE_PATH': str(root / 'terminal.sqlite3'),
                   'MEDIA_ROOT': str(root / 'media'), 'BACKUP_ROOT': str(root / 'backups'),
                   'DEBUG': 'True', 'LOG_LEVEL': 'ERROR'}

            def run(*args):
                result = subprocess.run([sys.executable, str(settings.BASE_DIR / 'manage.py'), *args],
                                        cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result

            run('shell', '-c', '''
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
ex = MigrationExecutor(connection)
previous = {'jobs': '0009_job_fields'}
targets = [(app, previous.get(app, name)) for app, name in ex.loader.graph.leaf_nodes()]
ex.migrate(targets)
apps = ex.loader.project_state(targets).apps
w = apps.get_model('core', 'Workspace').objects.create(name='W')
Job = apps.get_model('jobs', 'JobOpportunity')
Job.objects.create(workspace=w, title='Rej', status='rejected', notes='Initial')
Job.objects.create(workspace=w, title='With', status='withdrawn', notes='')
Job.objects.create(workspace=w, title='Hold', status='on_hold', notes='Paused')
Job.objects.create(workspace=w, title='Done', status='closed', notes='Already closed')
''')
            run('migrate', '--noinput')
            run('shell', '-c', '''
from jobs.models import JobOpportunity
rej = JobOpportunity.objects.get(title='Rej')
assert rej.status == 'closed'
assert rej.notes.startswith('Initial\\n[')
assert 'status was rejected; collapsed into closed.' in rej.notes
withdrawn = JobOpportunity.objects.get(title='With')
assert withdrawn.status == 'closed'
assert 'status was withdrawn; collapsed into closed.' in withdrawn.notes
hold = JobOpportunity.objects.get(title='Hold')
assert hold.status == 'on_hold' and hold.notes == 'Paused'
done = JobOpportunity.objects.get(title='Done')
assert done.status == 'closed' and done.notes == 'Already closed'
assert set(JobOpportunity.Status.values) == {'identified', 'applied', 'interviewing', 'offer', 'on_hold', 'closed'}
''')
