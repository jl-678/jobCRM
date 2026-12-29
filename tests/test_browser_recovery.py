"""Real file-backed recovery and failure drills using isolated subprocesses."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class BrowserRecoveryTests(SimpleTestCase):
    def test_recovery_roundtrip_and_failures(self):
        with TemporaryDirectory(prefix='jobcrm-browser-recovery-') as directory:
            root = Path(directory)
            result = subprocess.run([sys.executable, '-c', r'''
import django, io, json, os, sqlite3, tarfile
from pathlib import Path
from unittest.mock import patch

django.setup()
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection, connections
from django.test import Client, override_settings
from django.contrib.sessions.models import Session
from core.recovery import load_upload, RecoveryError, stage_upload
from core.recovery_lock import journal_path, operation_lock, RecoveryUnavailable
from jobs.models import JobOpportunity, JobDocument
from scripts.restore_backup import restore

root = Path(os.environ['SQLITE_PATH']).parent
call_command('migrate', interactive=False, verbosity=0)
admin = get_user_model().objects.create_superuser('admin', password='test-password')
other = get_user_model().objects.create_user('other')
workspace = admin.memberships.get().workspace
job = JobOpportunity.objects.create(workspace=workspace, title='Original job')
doc = JobDocument.objects.create(workspace=workspace, job=job, uploaded_by=admin,
    file=ContentFile(b'original document', name='resume.txt'), original_filename='resume.txt')
client = Client()


def login():
    client.force_login(get_user_model().objects.get(pk=admin.pk))


def download():
    login()
    response = client.post('/account/backup/')
    assert response.status_code == 200
    data = b''.join(response.streaming_content)
    response.close()
    return data


def upload(data):
    login()
    response = client.post('/account/recovery/', {'backup': SimpleUploadedFile('download.tar.gz', data)})
    assert response.status_code == 302, response.content
    identifier = response.url.rstrip('/').split('/')[-1]
    preview = client.get(response.url)
    assert preview.status_code == 200, preview.content
    assert b'Original job' not in preview.content  # no arbitrary record content in review
    return identifier


def confirm(identifier):
    return client.post('/account/recovery/confirm/', {'recovery_id': identifier,
        'password': 'test-password', 'confirm_restore': 'on'})


for mode in ('DELETE', 'WAL'):
    with connection.cursor() as cursor:
        cursor.execute('PRAGMA journal_mode=' + mode)
    backup = download()
    JobOpportunity.objects.filter(pk=job.pk).update(title='Current ' + mode)
    extra = JobDocument.objects.create(workspace=workspace, job=job, uploaded_by=admin,
        file=ContentFile(b'newer upload', name='extra.txt'), original_filename='extra.txt')
    identifier = upload(backup)
    assert JobOpportunity.objects.get(pk=job.pk).title == 'Current ' + mode
    assert JobDocument.objects.filter(pk=extra.pk).exists()
    inode = Path(os.environ['SQLITE_PATH']).stat().st_ino
    response = confirm(identifier)
    assert response.status_code == 302 and response.url == '/login/', response.content
    assert Path(os.environ['SQLITE_PATH']).stat().st_ino == inode
    assert JobOpportunity.objects.get(pk=job.pk).title == 'Original job'
    assert not JobDocument.objects.filter(pk=extra.pk).exists()
    assert not (Path(os.environ['MEDIA_ROOT']) / extra.file.name).exists()
    assert (Path(os.environ['MEDIA_ROOT']) / doc.file.name).read_bytes() == b'original document'
    assert not journal_path().exists()
    assert Session.objects.count() == 0
    assert client.get('/jobs/').status_code == 302
    recovery_dir = Path(os.environ['BACKUP_ROOT']) / 'recovery' / identifier
    safety = recovery_dir / 'before-restore.tar.gz'
    assert safety.is_file() and safety.stat().st_mode & 0o777 == 0o600
    restore(safety, root / ('verified-safety-' + mode))
    with sqlite3.connect(root / ('verified-safety-' + mode) / 'db.sqlite3') as copied:
        assert copied.execute('SELECT title FROM jobs_jobopportunity').fetchone()[0] == 'Current ' + mode
    assert (root / ('verified-safety-' + mode) / 'media' / extra.file.name).read_bytes() == b'newer upload'
    assert not (recovery_dir / 'uploaded.tar.gz').exists()

# Validation failures must not alter current data.
login()
for invalid in (b'not a tar archive',):
    response = client.post('/account/recovery/', {'backup': SimpleUploadedFile('bad.tar.gz', invalid)})
    assert response.status_code == 200 and b'could not be validated' in response.content
assert JobOpportunity.objects.get(pk=job.pk).title == 'Original job'
backup = download()
with override_settings(BACKUP_EXTRACT_MAX_MEMBERS=1):
    try:
        stage_upload(SimpleUploadedFile('limit.tar.gz', backup), user=admin, workspace=workspace)
    except RecoveryError:
        pass
    else:
        raise AssertionError('Member limit was not enforced')

identifier = upload(backup)
try:
    load_upload(identifier, user=other, workspace=other.memberships.get().workspace)
except RecoveryError:
    pass
else:
    raise AssertionError('Cross-user upload access allowed')
manifest_path = Path(os.environ['BACKUP_ROOT']) / 'recovery' / identifier / 'manifest.json'
manifest = json.loads(manifest_path.read_text())
manifest['expires_at'] = 0
manifest_path.write_text(json.dumps(manifest))
assert confirm(identifier).status_code == 302

# A schema mismatch is rejected before current data is changed.
with connection.cursor() as cursor:
    cursor.execute('CREATE TABLE incompatible_schema (id INTEGER)')
response = client.post('/account/recovery/', {'backup': SimpleUploadedFile('old-schema.tar.gz', backup)})
assert response.status_code == 200 and b'schema differs' in response.content
with connection.cursor() as cursor:
    cursor.execute('DROP TABLE incompatible_schema')

# Inject failure after installation: automatic rollback must recover the current pair.
identifier = upload(backup)
JobOpportunity.objects.filter(pk=job.pk).update(title='Before failed restore')
preserved_document = JobDocument.objects.create(workspace=workspace, job=job, uploaded_by=admin,
    file=ContentFile(b'keep this newer file after failure', name='preserved.txt'), original_filename='preserved.txt')
import core.recovery as recovery
original_install = recovery.install
calls = []
def fail_once(stage):
    original_install(stage)
    calls.append(stage)
    if len(calls) == 1:
        raise OSError('simulated install failure')
with patch('core.recovery.install', side_effect=fail_once):
    response = confirm(identifier)
assert response.status_code == 200 and b'previous database and files were restored' in response.content
assert JobOpportunity.objects.get(pk=job.pk).title == 'Before failed restore'
assert JobDocument.objects.filter(pk=preserved_document.pk).exists()
assert (Path(os.environ['MEDIA_ROOT']) / preserved_document.file.name).read_bytes() == b'keep this newer file after failure'
assert not journal_path().exists()

# If both apply and rollback fail, keep the app closed until the recovery command.
identifier = upload(backup)
with patch('core.recovery.install', side_effect=OSError('simulated storage outage')):
    response = confirm(identifier)
assert response.status_code == 503
assert journal_path().exists()
assert client.get('/jobs/').status_code == 503
try:
    call_command('notification_worker', once=True)
except RecoveryUnavailable:
    pass
else:
    raise AssertionError('Worker ran during interrupted recovery')
call_command('recover_interrupted_restore', stdout=io.StringIO())
assert not journal_path().exists()
assert JobOpportunity.objects.get(pk=job.pk).title == 'Before failed restore'
login()
assert client.get('/jobs/').status_code == 200

# A hard interruption after the restored pair was installed must remain gated.
identifier = upload(backup)
def interrupted_install(stage):
    original_install(stage)
    raise SystemExit('simulated worker termination')
try:
    with patch('core.recovery.install', side_effect=interrupted_install):
        confirm(identifier)
except SystemExit:
    pass
else:
    raise AssertionError('The interrupted request unexpectedly completed')
assert journal_path().exists()
assert client.get('/health/').status_code == 503
call_command('recover_interrupted_restore', stdout=io.StringIO())
assert JobOpportunity.objects.get(pk=job.pk).title == 'Before failed restore'
assert (Path(os.environ['MEDIA_ROOT']) / preserved_document.file.name).read_bytes() == b'keep this newer file after failure'

# Cross-process gating must block requests during an exclusive operation.
import subprocess, sys
with operation_lock(exclusive=True):
    child = subprocess.run([sys.executable, '-c', "import django; django.setup(); from django.test import Client; r=Client().get('/health/'); assert r.status_code == 503"],
        env=os.environ, capture_output=True, text=True, timeout=6)
    assert child.returncode == 0, child.stderr
'''], cwd=settings.BASE_DIR, env={**os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings',
                'DEBUG': 'True', 'DB_ENGINE': 'sqlite', 'SECRET_KEY': 'test-only-key',
                'ALLOWED_HOSTS': 'testserver,localhost', 'SECURE_SSL_REDIRECT': 'False',
                'SQLITE_PATH': str(root / 'source.sqlite3'), 'MEDIA_ROOT': str(root / 'media'),
                'BACKUP_ROOT': str(root / 'backups')}, capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
