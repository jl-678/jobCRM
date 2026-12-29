"""Verify/extract a backup to NEW staging storage; never replace live data."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import sys
import tarfile
from contextlib import closing


def restore(archive_path, destination, *, max_bytes=None, max_members=None):
    destination = Path(destination).absolute()
    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    try:
        with tarfile.open(archive_path, 'r:gz') as archive:
            members = []
            total_bytes = 0
            seen = set()
            for member in archive:
                members.append(member)
                if member.size < 0:
                    raise ValueError('Archive contains a negative file size.')
                total_bytes += member.size
                if (max_members is not None and len(members) > max_members) or (max_bytes is not None and total_bytes > max_bytes):
                    raise ValueError('Archive exceeds recovery limits.')
                if max_bytes is not None and member.name == 'metadata.json' and member.size > 16 * 1024 * 1024:
                    raise ValueError('Backup metadata exceeds recovery limits.')
                path = PurePosixPath(member.name)
                if path.is_absolute() or '..' in path.parts or member.name in seen or not (member.isfile() or member.isdir()):
                    raise ValueError('Archive contains unsafe or duplicate entries.')
                normalized = path.as_posix()
                if normalized in seen or normalized in ('', '.'):
                    raise ValueError('Archive contains aliased or empty entries.')
                seen.add(normalized)
            # Reject symlinks, hardlinks, traversal and devices before extraction.
            archive.extractall(destination, members=members, filter='data')
        metadata = json.loads((destination / 'metadata.json').read_text())
        if metadata['format_version'] != 1:
            raise ValueError('Unsupported backup format.')
        actual_files = {path.relative_to(destination).as_posix() for path in destination.rglob('*') if path.is_file()} - {'metadata.json'}
        if actual_files != set(metadata['sha256']):
            raise ValueError('Backup file inventory does not match metadata.')
        for name, expected in metadata['sha256'].items():
            with (destination / name).open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                    raise ValueError('Backup checksum verification failed.')
        database = destination / 'db.sqlite3'
        wal = destination / 'db.sqlite3-wal'
        if wal.exists() and wal.stat().st_size:
            raise ValueError('Backup contains WAL data outside the database snapshot.')
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
            if connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('Restored database integrity check failed.')
            if connection.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('Restored database foreign-key validation failed.')
        if not (destination / 'media').is_dir():
            raise ValueError('Media directory is missing.')
        # Preserve privacy irrespective of the original filesystem umask.
        for path in destination.rglob('*'):
            path.chmod(0o700 if path.is_dir() else 0o600)
        return metadata
    except Exception:
        shutil.rmtree(destination)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('destination', type=Path, help='New, nonexistent staging directory; parent must exist.')
    args = parser.parse_args()
    try:
        metadata = restore(args.archive, args.destination)
    except Exception as error:
        print(f'Restore verification failed ({type(error).__name__}). Live data was not modified.', file=sys.stderr)
        return 1
    print(f'Backup verified and staged at {args.destination}; version {metadata["application_version"]}. No live files were replaced.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
