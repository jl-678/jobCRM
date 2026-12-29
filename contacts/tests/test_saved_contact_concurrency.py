import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase


class SavedContactConcurrencyTests(SimpleTestCase):
    def test_simultaneous_conversions_create_one_contact_and_company(self):
        with TemporaryDirectory() as directory:
            environment = {**os.environ, 'DEBUG': 'True', 'DB_ENGINE': 'sqlite',
                'DJANGO_SETTINGS_MODULE': 'config.settings', 'SECRET_KEY': 'isolated-contact-test',
                'SQLITE_PATH': str(Path(directory) / 'contacts.sqlite3'),
                'MEDIA_ROOT': str(Path(directory) / 'media'), 'CRM_EMAIL_ENABLED': 'False'}
            result = subprocess.run([sys.executable, '-m', 'contacts.tests.saved_contact_concurrency_probe'],
                cwd=settings.BASE_DIR, env=environment, capture_output=True, text=True, timeout=40)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            reload_code = (
                'import django; django.setup()\n'
                'from contacts.models import Contact\n'
                'from contacts.saved_models import SavedContact\n'
                'assert SavedContact.objects.get().converted_contact_id == Contact.objects.get().pk\n'
            )
            result = subprocess.run([sys.executable, '-c', reload_code], cwd=settings.BASE_DIR,
                env=environment, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
