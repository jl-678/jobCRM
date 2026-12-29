"""Create a database + media snapshot after the operator stops all writers."""
import os
from pathlib import Path
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.backups import BackupError, build_archive


class Command(BaseCommand):
    help = 'Back up SQLite and private media. Stop all writers first; see docs/backups.md.'

    def add_arguments(self, parser):
        parser.add_argument('--writers-stopped', action='store_true', help='Acknowledge all web workers and management-command writers are stopped.')
        parser.add_argument('--output', required=True, type=Path, help='New archive path; existing files are never overwritten.')
        parser.add_argument('--config-file', type=Path, help='Optionally include the protected deployment environment file (contains secrets).')

    def handle(self, *args, **options):
        if not options['writers_stopped']:
            raise CommandError('Stop all application writers, then acknowledge with --writers-stopped.')
        if settings.DATABASES['default']['ENGINE'] != 'django.db.backends.sqlite3':
            raise CommandError('This backup utility supports SQLite only; use native PostgreSQL tools for PostgreSQL.')
        output = options['output'].absolute()
        if output.exists() or output.is_symlink():
            raise CommandError('Output already exists; choose a new archive path.')
        if output.resolve().is_relative_to(Path(settings.MEDIA_ROOT).resolve()):
            raise CommandError('Backup output must be outside MEDIA_ROOT.')
        archive_path = None
        try:
            output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor, archive_path = tempfile.mkstemp(prefix='.jobcrm-backup-', dir=output.parent)
            with os.fdopen(descriptor, 'w+b') as stream:
                build_archive(stream, config_file=options['config_file'])
            # Publish only on success, without overwriting even on a race.
            os.link(archive_path, output)
            self.stdout.write(self.style.SUCCESS(f'Backup created: {output}'))
        except BackupError as error:
            raise CommandError(str(error)) from None
        except Exception as error:
            raise CommandError(f'Backup failed ({type(error).__name__}); no complete archive was published.') from error
        finally:
            if archive_path:
                Path(archive_path).unlink(missing_ok=True)
