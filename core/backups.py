"""Private SQLite/media archives shared by administrative downloads and the CLI."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone

import django
from django.apps import apps
from django.conf import settings
from django.core.files.storage import FileSystemStorage, default_storage
from core.recovery_lock import operation_lock


class BackupError(Exception):
    """A safe, user-facing backup failure; never include paths or secrets."""


class BackupBusy(BackupError):
    pass


def download_available():
    return (settings.DATABASES['default']['ENGINE'] == 'django.db.backends.sqlite3'
            and isinstance(default_storage, FileSystemStorage))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextmanager
def writer_lock(database, *, online):
    """Serialize live snapshots with SQLite writers across processes, including WAL."""
    if not online:
        yield
        return
    connection = sqlite3.connect(database.as_uri() + '?mode=rw', uri=True, timeout=1)
    try:
        try:
            connection.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError:
            raise BackupBusy('The database is busy. Please try downloading the backup again shortly.') from None
        yield
    finally:
        connection.rollback()
        connection.close()


def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def snapshot(database, media, stage, *, online):
    with writer_lock(database, online=online):
        copied_database = stage / 'db.sqlite3'
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(copied_database)) as destination:
                source.backup(destination)
                if destination.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise BackupError('Database integrity check failed.')
                if destination.execute('PRAGMA foreign_key_check').fetchall():
                    raise BackupError('Database foreign-key check failed.')
        if not media.is_dir():
            raise BackupError('The uploaded-file directory is unavailable.')
        # Reject symlinks and special files rather than archive data outside media.
        for entry in media.rglob('*'):
            if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
                raise BackupError('Uploaded files contain a symlink or special file; backup cancelled.')
        shutil.copytree(media, stage / 'media')
        # Metadata and file validation must describe the copied database, not live
        # ORM reads which might observe another point in time.
        with closing(sqlite3.connect(copied_database.as_uri() + '?mode=ro&immutable=1', uri=True)) as copied:
            document_table = quote_identifier(apps.get_model('jobs', 'JobDocument')._meta.db_table)
            for (filename,) in copied.execute(f'SELECT file FROM {document_table}'):
                name = Path(filename)
                if name.is_absolute() or '..' in name.parts or not (stage / 'media' / name).is_file():
                    raise BackupError('A document references a missing or unsafe file; repair it before backing up.')
            counts = {model._meta.label: copied.execute(
                f'SELECT COUNT(*) FROM {quote_identifier(model._meta.db_table)}').fetchone()[0]
                for model in apps.get_models()}
        captured_at = datetime.now(timezone.utc).isoformat()
    return counts, captured_at


def build_archive(fileobj, *, online=False, config_file=None):
    with operation_lock():
        return _build_archive(fileobj, online=online, config_file=config_file)


def _build_archive(fileobj, *, online=False, config_file=None):
    """Finish a restore-compatible archive before the caller publishes/serves it.

    CLI callers stop all writers themselves. Online callers hold a database writer
    lock through snapshot staging. Compression happens after releasing that lock.
    Administrative operations and out-of-band filesystem changes must not run
    concurrently with an online backup.
    """
    if not download_available():
        raise BackupError('Backup downloads require SQLite and local file storage.')
    database = Path(settings.DATABASES['default']['NAME']).resolve()
    media = Path(settings.MEDIA_ROOT).resolve()
    if not database.is_file():
        raise BackupError('The SQLite database is unavailable.')
    try:
        with tempfile.TemporaryDirectory(prefix='jobcrm-backup-') as directory:
            stage = Path(directory)
            counts, captured_at = snapshot(database, media, stage, online=online)
            if config_file is not None:
                shutil.copyfile(config_file, stage / 'deployment.env')
            metadata = {
                'format_version': 1,
                'created_at': captured_at,
                'application_version': (settings.BASE_DIR / 'VERSION').read_text().strip(),
                'revision': os.environ.get('APP_REVISION', 'unknown'),
                'python_version': platform.python_version(),
                'django_version': django.get_version(),
                'record_counts': counts,
                'configuration': {'DB_ENGINE': 'sqlite', 'TIME_ZONE': settings.TIME_ZONE,
                                  'JOB_INACTIVITY_DAYS': settings.JOB_INACTIVITY_DAYS},
                'sha256': {path.relative_to(stage).as_posix(): digest(path)
                           for path in sorted(stage.rglob('*')) if path.is_file()},
            }
            (stage / 'metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
            with tarfile.open(fileobj=fileobj, mode='w:gz') as archive:
                for path in sorted(stage.iterdir()):
                    archive.add(path, arcname=path.name)
            fileobj.flush()
            return metadata
    except BackupError:
        raise
    except (OSError, sqlite3.Error, tarfile.TarError):
        raise BackupError('The backup could not be completed. Check storage and try again.') from None
