"""Validate uploads and replace SQLite/media under the exclusive recovery gate."""
from contextlib import closing
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import uuid

from django.apps import apps
from django.conf import settings
from django.db import connections
from django.utils import timezone

from core.backups import BackupError, build_archive, digest, download_available, quote_identifier
from core.recovery_lock import database_path, journal_path, operation_lock, RecoveryUnavailable
from scripts.restore_backup import restore


class RecoveryError(BackupError):
    pass


def recovery_root():
    root = Path(settings.BACKUP_ROOT).resolve() / 'recovery'
    media = Path(settings.MEDIA_ROOT).resolve()
    if root.is_relative_to(media) or media.is_relative_to(root):
        raise RecoveryError('Recovery storage must be separate from uploaded files.')
    database = database_path()
    if database is not None and database.is_relative_to(media):
        raise RecoveryError('The SQLite database must be outside the uploaded-file directory.')
    public = [Path(settings.STATIC_ROOT).resolve()]
    public += [Path(item[1] if isinstance(item, (tuple, list)) else item).resolve() for item in settings.STATICFILES_DIRS]
    if any(root.is_relative_to(path) or path.is_relative_to(root) for path in public):
        raise RecoveryError('Recovery storage must be outside public static directories.')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    fsync_directory(root.parent)
    return root


def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_json(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix='.recovery-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def pending_directory(identifier):
    try:
        identifier = str(uuid.UUID(str(identifier)))
    except (ValueError, TypeError, AttributeError):
        raise RecoveryError('Recovery upload not found. Please upload the backup again.') from None
    return recovery_root() / identifier


def schema_signature(connection):
    return connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()


def validate_stage(stage, metadata):
    database = database_path()
    if database is None or not download_available():
        raise RecoveryError('Recovery requires SQLite and local file storage.')
    # Older snapshots may include empty SQLite sidecars created by validation.
    # The archive verifier rejects nonempty WAL data; no sidecars are installed.
    for name in ('db.sqlite3-wal', 'db.sqlite3-shm'):
        (stage / name).unlink(missing_ok=True)
    allowed = {'db.sqlite3', 'media', 'metadata.json', 'deployment.env'}
    if any(path.name not in allowed for path in stage.iterdir()):
        raise RecoveryError('This is not a supported jobCRM backup.')
    if any(path.name.startswith('.jobcrm-restore-') for path in (stage / 'media').iterdir()):
        raise RecoveryError('The backup contains reserved recovery paths.')
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as current:
        signature = schema_signature(current)
    with closing(sqlite3.connect((stage / 'db.sqlite3').as_uri() + '?mode=ro&immutable=1', uri=True)) as copied:
        if signature != schema_signature(copied):
            raise RecoveryError('The backup schema differs from this app. Use matching application code or the server recovery procedure.')
        live_migrations = None
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as current:
            live_migrations = current.execute('SELECT app, name FROM django_migrations ORDER BY app, name').fetchall()
        if live_migrations != copied.execute('SELECT app, name FROM django_migrations ORDER BY app, name').fetchall():
            raise RecoveryError('The backup migration history differs from this app. Use the server recovery procedure.')
        counts = metadata.get('record_counts')
        if not isinstance(counts, dict):
            raise RecoveryError('Backup record counts are missing.')
        for model in apps.get_models():
            count = copied.execute(f'SELECT COUNT(*) FROM {quote_identifier(model._meta.db_table)}').fetchone()[0]
            if counts.get(model._meta.label) != count:
                raise RecoveryError('Backup record counts do not match its database.')
        document_table = quote_identifier(apps.get_model('jobs', 'JobDocument')._meta.db_table)
        for (filename,) in copied.execute(f'SELECT file FROM {document_table}'):
            name = Path(filename)
            if name.is_absolute() or '..' in name.parts or not (stage / 'media' / name).is_file():
                raise RecoveryError('A document is missing from the backup.')
        user_table = quote_identifier(apps.get_model(settings.AUTH_USER_MODEL)._meta.db_table)
        membership_table = quote_identifier(apps.get_model('core', 'WorkspaceMembership')._meta.db_table)
        administrators = [row[0] for row in copied.execute(
            f'SELECT u.username FROM {user_table} u JOIN {membership_table} m ON m.user_id=u.id '
            'WHERE u.is_active=1 AND u.is_superuser=1 ORDER BY u.username')]
        if not administrators:
            raise RecoveryError('The backup has no active administrator with a workspace.')
    return administrators


def unpack(archive, stage):
    return restore(archive, stage, max_bytes=settings.BACKUP_EXTRACT_MAX_BYTES,
                   max_members=settings.BACKUP_EXTRACT_MAX_MEMBERS)


def stage_upload(upload, *, user, workspace):
    if not download_available() or database_path() is None:
        raise RecoveryError('Recovery requires SQLite and local file storage.')
    identifier = str(uuid.uuid4())
    directory = pending_directory(identifier)
    directory.mkdir(mode=0o700)
    fsync_directory(directory.parent)
    try:
        size = 0
        archive = directory / 'uploaded.tar.gz'
        with archive.open('xb') as stream:
            archive.chmod(0o600)
            for chunk in upload.chunks():
                size += len(chunk)
                if size > settings.BACKUP_UPLOAD_MAX_BYTES:
                    raise RecoveryError('The uploaded backup exceeds the configured size limit.')
                stream.write(chunk)
        metadata = unpack(archive, directory / 'stage')
        administrators = validate_stage(directory / 'stage', metadata)
        manifest = {'id': identifier, 'user_id': str(user.pk), 'workspace_id': str(workspace.pk),
            'expires_at': (timezone.now() + timedelta(minutes=30)).timestamp(),
            'sha256': digest(archive), 'status': 'pending', 'metadata': metadata,
            'administrators': administrators}
        atomic_json(directory / 'manifest.json', manifest)
        return manifest
    except Exception as error:
        shutil.rmtree(directory)
        if isinstance(error, RecoveryError):
            raise
        raise RecoveryError('The backup could not be validated. Check the archive and available storage.') from None


def load_upload(identifier, *, user, workspace):
    directory = pending_directory(identifier)
    try:
        manifest = json.loads((directory / 'manifest.json').read_text())
    except (OSError, ValueError):
        raise RecoveryError('Recovery upload not found. Please upload the backup again.') from None
    if (manifest.get('id') != directory.name or manifest.get('user_id') != str(user.pk)
            or manifest.get('workspace_id') != str(workspace.pk) or manifest.get('status') != 'pending'):
        raise RecoveryError('Recovery upload not found. Please upload the backup again.')
    if manifest['expires_at'] < timezone.now().timestamp():
        raise RecoveryError('This upload expired. Please upload the backup again.')
    return directory, manifest


def cancel_upload(identifier, *, user, workspace):
    directory, _ = load_upload(identifier, user=user, workspace=workspace)
    if (directory / 'before-restore.tar.gz').exists():
        raise RecoveryError('This recovery has a safety backup. Keep it for server recovery.')
    shutil.rmtree(directory)


def copy_database(source, destination):
    """Restore in place; never rename a database under existing SQLite handles."""
    deadline = time.monotonic() + 20
    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise RecoveryError('The database restore timed out.')
    connections.close_all()
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as source_connection:
        with closing(sqlite3.connect(destination.as_uri() + '?mode=rw', uri=True)) as target:
            source_connection.backup(target, pages=256, progress=progress, sleep=0.05)


def install(stage):
    """Called only with the exclusive gate and a durable recovery journal."""
    media = Path(settings.MEDIA_ROOT).resolve()
    scratch = media / ('.jobcrm-restore-' + str(uuid.uuid4()))
    scratch.mkdir(mode=0o700)
    old = scratch / 'previous'
    old.mkdir(mode=0o700)
    shutil.copytree(stage / 'media', scratch / 'incoming')
    # Persist replacement bytes before publishing their names or the database.
    for path in (scratch / 'incoming').rglob('*'):
        if path.is_file():
            with path.open('rb') as stream:
                os.fsync(stream.fileno())
    for path in reversed(list((scratch / 'incoming').rglob('*'))):
        if path.is_dir():
            fsync_directory(path)
    for entry in list(media.iterdir()):
        if entry.name.startswith('.jobcrm-restore-'):
            continue
        os.replace(entry, old / entry.name)
    for entry in list((scratch / 'incoming').iterdir()):
        os.replace(entry, media / entry.name)
    fsync_directory(media)
    prepared = stage / 'ready.sqlite3'
    shutil.copyfile(stage / 'db.sqlite3', prepared)
    prepared.chmod(0o600)
    # Backups must not resurrect authenticated browser sessions.
    with closing(sqlite3.connect(prepared)) as connection:
        connection.execute('DELETE FROM django_session')
        connection.commit()
    copy_database(prepared, database_path())
    for entry in media.glob('.jobcrm-restore-*'):
        shutil.rmtree(entry)
    fsync_directory(media)


def rollback(directory):
    stage = directory / 'rollback-stage'
    if stage.exists():
        shutil.rmtree(stage)
    metadata = unpack(directory / 'before-restore.tar.gz', stage)
    validate_stage(stage, metadata)
    install(stage)
    shutil.rmtree(stage)
    journal_path().unlink()
    fsync_directory(journal_path().parent)


def apply_upload(identifier, *, user, workspace):
    with operation_lock(exclusive=True):
        directory, manifest = load_upload(identifier, user=user, workspace=workspace)
        if digest(directory / 'uploaded.tar.gz') != manifest['sha256']:
            raise RecoveryError('The uploaded archive changed. Please upload it again.')
        # Re-extract so changes to staging after preview cannot bypass validation.
        shutil.rmtree(directory / 'stage')
        metadata = unpack(directory / 'uploaded.tar.gz', directory / 'stage')
        validate_stage(directory / 'stage', metadata)
        safety = directory / 'before-restore.tar.gz'
        created_safety = False
        try:
            with safety.open('xb') as stream:
                created_safety = True
                safety.chmod(0o600)
                build_archive(stream, online=True)
                os.fsync(stream.fileno())
            fsync_directory(directory)
        except Exception:
            # Do not reuse or publish an incomplete pre-recovery snapshot.
            if created_safety and safety.exists() and not journal_path().exists():
                safety.unlink()
            raise
        atomic_json(journal_path(), {'id': directory.name})
        try:
            install(directory / 'stage')
            manifest['status'] = 'completed'
            atomic_json(directory / 'manifest.json', manifest)
            journal_path().unlink()
            fsync_directory(journal_path().parent)
        except Exception:
            try:
                rollback(directory)
            except Exception:
                raise RecoveryUnavailable('Recovery was interrupted. The app remains paused. Run recover_interrupted_restore on the server to recover the safety backup.') from None
            manifest['status'] = 'failed'
            atomic_json(directory / 'manifest.json', manifest)
            raise RecoveryError('Recovery failed. The previous database and files were restored from the safety backup.') from None
        # Cleanup is optional after the pair is installed and the journal cleared.
        try:
            shutil.rmtree(directory / 'stage')
            (directory / 'uploaded.tar.gz').unlink()
        except OSError:
            pass
        return directory.name


def rollback_interrupted():
    with operation_lock(exclusive=True, allow_pending=True):
        if not journal_path().exists():
            raise RecoveryError('There is no interrupted recovery to roll back.')
        identifier = json.loads(journal_path().read_text())['id']
        directory = pending_directory(identifier)
        rollback(directory)
        manifest = json.loads((directory / 'manifest.json').read_text())
        manifest['status'] = 'rolled_back'
        atomic_json(directory / 'manifest.json', manifest)
        return directory.name
