"""Run file-backed backup/recovery drills outside the application's real data."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class OnlineBackupTests(SimpleTestCase):
    def test_download_round_trip_locks_writers_and_includes_wal(self):
        with TemporaryDirectory(prefix='jobcrm-online-backup-test-') as directory:
            root = Path(directory)
            result = subprocess.run([sys.executable, '-c', '''
import django, io, json, os, sqlite3, tempfile
from pathlib import Path
from unittest.mock import patch

django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import Client
from core.backups import BackupBusy, BackupError, build_archive, writer_lock
from jobs.models import JobOpportunity, JobDocument
from scripts.restore_backup import restore

call_command('migrate', interactive=False, verbosity=0)
admin = get_user_model().objects.create_superuser('download-admin', password='test-password')
other = get_user_model().objects.create_user('second-workspace')
job = JobOpportunity.objects.create(workspace=other.memberships.get().workspace, title='Other workspace included')
document = JobDocument.objects.create(workspace=job.workspace, job=job, uploaded_by=other,
    file=ContentFile(b'Private document bytes', name='resume.txt'), original_filename='resume.txt')
root = Path(os.environ['SQLITE_PATH']).parent
client = Client()
client.force_login(admin)

# Exercise both SQLite journaling modes, including committed WAL data.
for mode in ('DELETE', 'WAL'):
    with connection.cursor() as cursor:
        cursor.execute('PRAGMA journal_mode=' + mode)
        cursor.execute('PRAGMA wal_autocheckpoint=0')
    JobOpportunity.objects.filter(pk=job.pk).update(title='Recovered ' + mode)
    if mode == 'WAL':
        assert Path(os.environ['SQLITE_PATH'] + '-wal').stat().st_size > 0
    import core.backups as backups
    original_copytree = backups.shutil.copytree
    observed = []
    def checked_copytree(*args, **kwargs):
        if not observed:
            contender = sqlite3.connect(os.environ['SQLITE_PATH'], timeout=0)
            try:
                try:
                    contender.execute('BEGIN IMMEDIATE')
                except sqlite3.OperationalError:
                    observed.append('writer blocked during snapshot')
                else:
                    raise AssertionError('Snapshot did not block a concurrent writer')
            finally:
                contender.close()
        return original_copytree(*args, **kwargs)
    original_open = backups.tarfile.open
    original_temporary_file = tempfile.TemporaryFile
    downloaded_files = []
    def tracked_temporary_file(*args, **kwargs):
        stream = original_temporary_file(*args, **kwargs)
        downloaded_files.append(stream)
        return stream
    def checked_compression(*args, **kwargs):
        contender = sqlite3.connect(os.environ['SQLITE_PATH'], timeout=0)
        contender.execute('BEGIN IMMEDIATE')
        contender.rollback()
        contender.close()
        observed.append('writer released before compression')
        return original_open(*args, **kwargs)
    with patch('core.backups.shutil.copytree', side_effect=checked_copytree), patch('core.backups.tarfile.open', side_effect=checked_compression), patch('accounts.views.tempfile.TemporaryFile', side_effect=tracked_temporary_file):
        response = client.post('/account/backup/')
    assert response.status_code == 200, response.content if not response.streaming else response.status_code
    archive = root / ('download-' + mode + '.tar.gz')
    with archive.open('wb') as output:
        for block in response.streaming_content:
            output.write(block)
    response.close()
    assert downloaded_files[0].closed
    assert observed == ['writer blocked during snapshot', 'writer released before compression'], observed
    metadata = restore(archive, root / ('restored-' + mode))
    assert metadata['record_counts']['accounts.User'] == 2
    assert metadata['record_counts']['jobs.JobDocument'] == 1
    with sqlite3.connect(root / ('restored-' + mode) / 'db.sqlite3') as recovered:
        assert recovered.execute('SELECT title FROM jobs_jobopportunity').fetchone()[0] == 'Recovered ' + mode
    assert (root / ('restored-' + mode) / 'media' / document.file.name).read_bytes() == b'Private document bytes'
    assert not (root / ('restored-' + mode) / 'deployment.env').exists()

# An occupied writer lock fails safely, without publishing an archive.
holder = sqlite3.connect(os.environ['SQLITE_PATH'])
holder.execute('BEGIN IMMEDIATE')
try:
    try:
        build_archive(io.BytesIO(), online=True)
    except BackupBusy:
        pass
    else:
        raise AssertionError('Expected busy failure')
finally:
    holder.rollback()
    holder.close()

# Missing files produce a failure; the lock is released so writes can resume.
document.file.delete(save=False)
try:
    build_archive(io.BytesIO(), online=True)
except BackupError:
    pass
else:
    raise AssertionError('Missing document was accepted')
with writer_lock(Path(os.environ['SQLITE_PATH']), online=True):
    pass
assert not list(root.glob('.jobcrm-backup-*'))
'''], cwd=settings.BASE_DIR, env={**os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings',
                'DEBUG': 'True', 'DB_ENGINE': 'sqlite', 'SECRET_KEY': 'test-only-key',
                'ALLOWED_HOSTS': 'testserver,localhost', 'SECURE_SSL_REDIRECT': 'False',
                'SQLITE_PATH': str(root / 'source.sqlite3'), 'MEDIA_ROOT': str(root / 'media')},
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
