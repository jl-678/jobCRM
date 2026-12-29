import os
import subprocess
import sys
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class SQLitePersistenceTests(SimpleTestCase):
    def test_account_and_workspace_persist_across_process_restarts(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "db.sqlite3"
            environment = {
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "DEBUG": "True",
                "DB_ENGINE": "sqlite",
                "SQLITE_PATH": str(database),
                "MEDIA_ROOT": str(Path(directory) / "media"),
            }

            def run(*arguments):
                result = subprocess.run(
                    [sys.executable, *arguments], cwd=settings.BASE_DIR,
                    env=environment, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip()

            run("manage.py", "migrate", "--noinput")
            identifier = run("-c", """
import django
django.setup()
from django.contrib.auth import get_user_model
user = get_user_model().objects.create_user('persistent-user')
print(user.memberships.get().workspace_id)
""")
            self.assertEqual(str(uuid.UUID(identifier)), identifier)
            self.assertTrue(database.is_file())
            self.assertGreater(database.stat().st_size, 0)
            reloaded_identifier = run("-c", """
import django
django.setup()
from django.contrib.auth import get_user_model
from core.models import Workspace, WorkspaceMembership
user = get_user_model().objects.get(username='persistent-user')
assert Workspace.objects.count() == 1
assert WorkspaceMembership.objects.count() == 1
membership = user.memberships.get()
assert membership.role == 'owner'
print(membership.workspace_id)
""")
            self.assertEqual(reloaded_identifier, identifier)
