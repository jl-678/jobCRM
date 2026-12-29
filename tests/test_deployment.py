import io
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.conf import settings
from django.db import DatabaseError
from django.test import TestCase, SimpleTestCase, override_settings
from scripts.restore_backup import restore


class GunicornConfigurationTests(SimpleTestCase):
    def test_service_configuration_does_not_start_a_home_directory_control_socket(self):
        from gunicorn.app.wsgiapp import WSGIApplication
        from gunicorn.arbiter import Arbiter

        with patch.object(sys, 'argv', [
            'gunicorn', '--config', str(settings.BASE_DIR / 'gunicorn.conf.py'),
            'config.wsgi:application',
        ]), patch.dict(os.environ, {'GUNICORN_CMD_ARGS': ''}):
            application = WSGIApplication()
        arbiter = Mock(cfg=application.cfg)
        with patch('gunicorn.ctl.server.ControlSocketServer') as control_server:
            Arbiter._start_control_server(arbiter)
        control_server.assert_not_called()
        arbiter._get_control_socket_path.assert_not_called()


class DockerBuildTests(SimpleTestCase):
    def test_collectstatic_build_command_sets_up_django_without_runtime_secrets(self):
        command = next(
            line.removeprefix('RUN ')
            for line in (settings.BASE_DIR / 'Dockerfile').read_text().splitlines()
            if line.startswith('RUN python -c ')
        )
        arguments = shlex.split(command)
        arguments[0] = sys.executable
        with TemporaryDirectory() as directory:
            root = Path(directory)
            environment = {
                **os.environ, 'DEBUG': 'False', 'DB_ENGINE': 'sqlite',
                'SQLITE_PATH': str(root / 'data/db.sqlite3'),
                'MEDIA_ROOT': str(root / 'media'), 'STATIC_ROOT': str(root / 'staticfiles'),
            }
            for key in ['DJANGO_SETTINGS_MODULE', 'SECRET_KEY', 'ALLOWED_HOSTS']:
                environment.pop(key, None)
            result = subprocess.run(
                arguments, cwd=settings.BASE_DIR, env=environment,
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for asset in ['css/app.css', 'vendor/bootstrap/bootstrap.min.css']:
                self.assertTrue((root / 'staticfiles' / asset).is_file(), asset)
            self.assertFalse((root / 'data/db.sqlite3').exists())


class HealthTests(TestCase):
    def test_anonymous_health_is_minimal_and_read_only(self):
        response = self.client.get('/health/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'ok\n')
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertEqual(self.client.post('/health/').status_code, 405)

    def test_database_failure_does_not_disclose_details(self):
        with patch('core.health.connection.cursor', side_effect=DatabaseError('private connection information')), self.assertLogs('core.health'):
            response = self.client.get('/health/')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b'unavailable\n')

    @override_settings(SECURE_SSL_REDIRECT=True, SECURE_REDIRECT_EXEMPT=[r'^health/$'])
    def test_http_probe_only_is_exempt_from_https_redirect(self):
        self.assertEqual(self.client.get('/health/').status_code, 200)
        self.assertEqual(self.client.get('/login/').status_code, 301)


class BackupSmokeTests(SimpleTestCase):
    def test_round_trip_isolated_data_refusal_and_source_preservation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            environment = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings', 'DEBUG': 'True', 'DB_ENGINE': 'sqlite', 'SQLITE_PATH': str(root/'source.sqlite3'), 'MEDIA_ROOT': str(root/'media')}
            def run(*args):
                return subprocess.run([sys.executable, *args], cwd=settings.BASE_DIR, env=environment, text=True, capture_output=True, timeout=30)
            result = run('manage.py', 'migrate', '--noinput')
            self.assertEqual(result.returncode, 0, result.stderr)
            result = run('-c', """
import django
django.setup()
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from jobs.models import JobOpportunity, JobDocument
user = get_user_model().objects.create_user('backup-user')
job = JobOpportunity.objects.create(workspace=user.memberships.get().workspace, title='Backed up')
JobDocument.objects.create(workspace=job.workspace, job=job, uploaded_by=user, document_type='resume', original_filename='resume.txt', file=ContentFile(b'Private resume', name='resume.txt'))
""")
            self.assertEqual(result.returncode, 0, result.stderr)
            original = (root/'source.sqlite3').read_bytes()
            archive = root/'snapshot.tar.gz'
            result = run('manage.py', 'backup', '--output', str(archive))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(archive.exists())
            result = run('manage.py', 'backup', '--writers-stopped', '--output', str(archive))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
            metadata = restore(archive, root/'restored')
            self.assertIn('created_at', metadata)
            self.assertEqual(metadata['record_counts']['jobs.JobDocument'], 1)
            with sqlite3.connect(root/'restored/db.sqlite3') as connection:
                self.assertEqual(connection.execute('SELECT title FROM jobs_jobopportunity').fetchone()[0], 'Backed up')
            self.assertEqual(next((root/'restored/media').rglob('*.txt')).read_bytes(), b'Private resume')
            self.assertEqual((root/'source.sqlite3').read_bytes(), original)
            self.assertNotEqual(run('manage.py', 'backup', '--writers-stopped', '--output', str(archive)).returncode, 0)
            with self.assertRaises(FileExistsError):
                restore(archive, root/'restored')

    def test_restore_rejects_path_traversal_without_writing_outside_staging(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with tarfile.open(root/'bad.tar.gz', 'w:gz') as archive:
                entry = tarfile.TarInfo('../outside')
                entry.size = 3
                archive.addfile(entry, io.BytesIO(b'bad'))
            with self.assertRaises(ValueError):
                restore(root/'bad.tar.gz', root/'stage')
            self.assertFalse((root/'outside').exists())
            self.assertFalse((root/'stage').exists())

    def test_sqlite_online_backup_includes_committed_wal(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            environment = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings', 'DEBUG': 'True', 'DB_ENGINE': 'sqlite', 'SQLITE_PATH': str(root/'source.sqlite3'), 'MEDIA_ROOT': str(root/'media')}
            result = subprocess.run([sys.executable, '-c', '''
import django, os
from pathlib import Path
django.setup()
from django.core.management import call_command
from django.db import connection
from django.contrib.auth import get_user_model
call_command('migrate', interactive=False, verbosity=0)
with connection.cursor() as cursor:
    cursor.execute('PRAGMA journal_mode=WAL')
    cursor.execute('PRAGMA wal_autocheckpoint=0')
user = get_user_model().objects.create_user('wal-backed-user')
source = Path(os.environ['SQLITE_PATH'])
assert Path(str(source) + '-wal').stat().st_size > 0
archive = source.parent / 'wal.tar.gz'
call_command('backup', writers_stopped=True, output=archive)
from scripts.restore_backup import restore
metadata = restore(archive, source.parent/'recovered')
import sqlite3
with sqlite3.connect(source.parent/'recovered/db.sqlite3') as restored:
    assert restored.execute("SELECT username FROM accounts_user WHERE username='wal-backed-user'").fetchone()[0] == 'wal-backed-user'
assert metadata['record_counts']['accounts.User'] == 1
'''], env=environment, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


from django.test import TransactionTestCase


class UploadTransactionBoundaryTests(TransactionTestCase):
    def test_upload_refuses_an_outer_transaction_before_writing_files(self):
        from django.contrib.auth import get_user_model
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.db import transaction
        from jobs.models import JobOpportunity, JobDocument
        from jobs.services import save_documents
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            user = get_user_model().objects.create_user('durable-upload')
            job = JobOpportunity.objects.create(workspace=user.memberships.get().workspace, title='Job')
            with self.assertRaises(RuntimeError), transaction.atomic():
                save_documents(job=job, user=user, files=[SimpleUploadedFile('resume.txt', b'Resume')], document_types=['resume'])
            self.assertFalse(JobDocument.objects.exists())
            self.assertFalse(list(Path(directory).rglob('*')))


class SyntheticFixtureMigrationTests(SimpleTestCase):
    def test_fixture_round_trip_preserves_uuids_relationships_and_documents(self):
        import shutil
        with TemporaryDirectory(prefix='jobcrm-migration-') as directory:
            root = Path(directory)
            source_env = {**os.environ, 'DJANGO_SETTINGS_MODULE':'config.settings', 'DB_ENGINE':'sqlite', 'DEBUG':'True', 'SQLITE_PATH':str(root/'source.sqlite3'), 'MEDIA_ROOT':str(root/'source-media')}
            def run(env, *arguments):
                result = subprocess.run([sys.executable, *arguments], cwd=settings.BASE_DIR, env=env, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            run(source_env, 'manage.py', 'migrate', '--noinput')
            run(source_env, '-c', '''
import django
django.setup()
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity, JobContact, JobDocument
from activities.models import Activity
from tasks.models import Task
users = [get_user_model().objects.create_user(name) for name in ['synthetic-a', 'synthetic-b']]
a, b = users
ws = a.memberships.get().workspace
from contacts.saved_models import SavedContact
SavedContact.objects.create(workspace=ws, first_name='Future connection', email='future@example.test', notes='Consider reconnecting')
company = Company.objects.create(workspace=ws, name='Synthetic Company')
first = Contact.objects.create(workspace=ws, first_name='Alice', company=company)
second = Contact.objects.create(workspace=ws, first_name='Bob')
job = JobOpportunity.objects.create(workspace=ws, title='Synthetic job', company=company)
for person in [first, second]: JobContact.objects.create(job=job, contact=person, role='referral')
for name, kind in [('resume.txt', 'resume'), ('letter.txt', 'cover_letter')]:
    JobDocument.objects.create(job=job, workspace=ws, uploaded_by=a, original_filename=name, document_type=kind, file=ContentFile(b'Synthetic document', name=name))
Activity.objects.create(workspace=ws, created_by=a, company=company, subject='Company only')
activity = Activity.objects.create(workspace=ws, created_by=a, job=job, company=company, subject='Linked conversation')
activity.contacts.add(first, second)
Activity.objects.create(workspace=b.memberships.get().workspace, created_by=b, subject='Private unassociated')
Task.objects.create(workspace=ws, assigned_to=a, title='Company followup', company=company)
task = Task.objects.create(workspace=ws, assigned_to=a, title='Completed followup', job=job)
task.contacts.add(first, second)
task.set_completed(True)
''')
            fixture = root/'fixture.json'
            run(source_env, 'manage.py', 'dumpdata', '--natural-foreign', '--exclude=contenttypes', '--exclude=auth.permission', '--exclude=sessions.session', '--output', str(fixture))
            source_manifest = run(source_env, 'scripts/database_manifest.py')
            target_env = {**source_env, 'SQLITE_PATH':str(root/'target.sqlite3'), 'MEDIA_ROOT':str(root/'target-media')}
            shutil.copytree(root/'source-media', root/'target-media')
            run(target_env, 'manage.py', 'migrate', '--noinput')
            run(target_env, 'manage.py', 'loaddata', str(fixture))
            self.assertEqual(source_manifest, run(target_env, 'scripts/database_manifest.py'))
            for source in (root/'source-media').rglob('*'):
                if source.is_file():
                    self.assertEqual(source.read_bytes(), (root/'target-media'/source.relative_to(root/'source-media')).read_bytes())
