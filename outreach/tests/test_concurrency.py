import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class OutreachConcurrencyTests(SimpleTestCase):
    def test_simultaneous_followups_create_one_persistent_task(self):
        with TemporaryDirectory() as directory:
            environment = {**os.environ, 'DEBUG': 'True', 'DB_ENGINE': 'sqlite',
                'DJANGO_SETTINGS_MODULE': 'config.settings', 'SECRET_KEY': 'isolated-outreach-test',
                'SQLITE_PATH': str(Path(directory) / 'outreach.sqlite3'),
                'MEDIA_ROOT': str(Path(directory) / 'media'), 'CRM_EMAIL_ENABLED': 'False',
                'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}
            result = subprocess.run([sys.executable, '-m', 'outreach.tests.concurrency_probe'],
                cwd=settings.BASE_DIR, env=environment, capture_output=True, text=True, timeout=40)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            reload_code = (
                'import django; django.setup()\n'
                'from outreach.models import OutreachSequence, OutreachFollowUp\n'
                'from tasks.models import Task\n'
                "assert OutreachSequence.objects.get().next_stage == 'touch_2'\n"
                'assert OutreachFollowUp.objects.get().task_id == Task.objects.get().pk\n'
            )
            result = subprocess.run([sys.executable, '-c', reload_code], cwd=settings.BASE_DIR,
                env=environment, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
