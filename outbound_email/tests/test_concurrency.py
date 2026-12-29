import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class EmailConcurrencyTests(SimpleTestCase):
    def test_file_backed_sqlite_concurrency_and_process_restart(self):
        with TemporaryDirectory() as directory:
            environment = {
                **os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings', 'DEBUG': 'True',
                'SECRET_KEY': 'isolated-email-concurrency-test', 'DB_ENGINE': 'sqlite',
                'SQLITE_PATH': str(Path(directory) / 'email.sqlite3'),
                'MEDIA_ROOT': str(Path(directory) / 'media'),
                'CRM_EMAIL_ENABLED': 'True', 'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend',
                'DEFAULT_FROM_EMAIL': 'Casey Example <casey@example.com>', 'CRM_EMAIL_REPLY_TO': 'casey@example.com',
                'CRM_EMAIL_SIGNATURE': 'Casey Example\ncasey@example.com\n555-0100', 'EMAIL_TIMEOUT': '15',
            }
            probe = subprocess.run([sys.executable, '-m', 'outbound_email.tests.concurrency_probe'],
                cwd=settings.BASE_DIR, env=environment, capture_output=True, text=True, timeout=50)
            self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
            reload_code = (
                "import django; django.setup()\n"
                "from outbound_email.models import OutboundEmail\n"
                "from activities.models import Activity\n"
                "record = OutboundEmail.objects.get(status='accepted')\n"
                "assert record.message_id and record.activity_id\n"
                "assert record.rendered_body.count('555-0100') == 1\n"
                "assert record.rendered_body in record.activity.notes\n"
                "draft = OutboundEmail.objects.get(status='draft')\n"
                "assert draft.body == 'Hello,\\n\\n    Keep  spacing.\\n'\n"
                "assert draft.subject in ('Draft edit A', 'Draft edit B')\n"
                "assert Activity.objects.count() == 1\n"
            )
            reloaded = subprocess.run([sys.executable, '-c', reload_code], cwd=settings.BASE_DIR,
                env=environment, capture_output=True, text=True, timeout=20)
            self.assertEqual(reloaded.returncode, 0, reloaded.stdout + reloaded.stderr)
