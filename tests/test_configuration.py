import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase


class ConfigurationTests(SimpleTestCase):
    def load_settings(self, **environment):
        with TemporaryDirectory() as directory:
            environment.setdefault("SQLITE_PATH", str(Path(directory) / "data/db.sqlite3"))
            environment.setdefault("MEDIA_ROOT", str(Path(directory) / "media"))
            with patch.dict(os.environ, environment, clear=True), patch("dotenv.load_dotenv"):
                return runpy.run_path(str(settings.BASE_DIR / "config/settings.py"))

    def test_default_native_configuration(self):
        configured = self.load_settings()
        self.assertTrue(configured["DEBUG"])
        self.assertEqual(
            configured["DATABASES"]["default"]["ENGINE"], "django.db.backends.sqlite3"
        )
        self.assertTrue(configured["USE_TZ"])
        self.assertFalse(configured["SESSION_COOKIE_SECURE"])
        self.assertFalse(configured["SECURE_SSL_REDIRECT"])

    def test_relative_paths_are_resolved_against_project(self):
        configured = self.load_settings(
            SQLITE_PATH="./data/db.sqlite3", MEDIA_ROOT="./media"
        )
        self.assertEqual(
            configured["DATABASES"]["default"]["NAME"], settings.BASE_DIR / "data/db.sqlite3"
        )
        self.assertEqual(configured["MEDIA_ROOT"], settings.BASE_DIR / "media")

    def test_nested_database_and_media_directories_are_created(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "nested/database/db.sqlite3"
            media = Path(directory) / "nested/documents"
            self.load_settings(SQLITE_PATH=str(database), MEDIA_ROOT=str(media))
            self.assertTrue(database.parent.is_dir())
            self.assertTrue(media.is_dir())

    def test_postgresql_backend_selection(self):
        configured = self.load_settings(
            DB_ENGINE="postgresql", DB_NAME="testcrm", DB_HOST="db.example",
            DB_PORT="5433", DB_USER="crmuser", DB_PASSWORD="test-only-password",
        )
        database = configured["DATABASES"]["default"]
        self.assertEqual(database["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(database["NAME"], "testcrm")
        self.assertEqual(database["HOST"], "db.example")
        self.assertEqual(database["PORT"], "5433")
        self.assertEqual(database["USER"], "crmuser")
        self.assertEqual(database["PASSWORD"], "test-only-password")

    def test_unknown_backend_is_rejected(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "DB_ENGINE must be"):
            self.load_settings(DB_ENGINE="unknown")

    def test_debug_false_requires_secret_and_hosts(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "SECRET_KEY is required"):
            self.load_settings(DEBUG="False")
        with self.assertRaisesMessage(ImproperlyConfigured, "ALLOWED_HOSTS is required"):
            self.load_settings(DEBUG="False", SECRET_KEY="test-only-key")

    def test_debug_false_enables_secure_defaults(self):
        configured = self.load_settings(
            DEBUG="False", SECRET_KEY="test-only-key", ALLOWED_HOSTS="crm.example",
            CSRF_TRUSTED_ORIGINS="https://crm.example, https://other.example",
        )
        self.assertTrue(configured["SESSION_COOKIE_SECURE"])
        self.assertTrue(configured["CSRF_COOKIE_SECURE"])
        self.assertTrue(configured["SECURE_SSL_REDIRECT"])
        self.assertEqual(configured["ALLOWED_HOSTS"], ["crm.example"])
        self.assertEqual(configured["CSRF_TRUSTED_ORIGINS"], [
            "https://crm.example", "https://other.example"
        ])
        self.assertNotIn("SECURE_PROXY_SSL_HEADER", configured)

    def test_proxy_trust_is_explicit(self):
        configured = self.load_settings(TRUST_PROXY_HEADERS="True")
        self.assertEqual(
            configured["SECURE_PROXY_SSL_HEADER"], ("HTTP_X_FORWARDED_PROTO", "https")
        )

    def test_boolean_parser_rejects_invalid_values(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "DEBUG must be"):
            self.load_settings(DEBUG="maybe")

    def test_dotenv_preserves_process_environment(self):
        with patch("dotenv.load_dotenv") as load:
            with TemporaryDirectory() as directory, patch.dict(os.environ, {
                "DEBUG": "True", "SECRET_KEY": "process-test-key",
                "SQLITE_PATH": str(Path(directory) / "db.sqlite3"),
                "MEDIA_ROOT": str(Path(directory) / "media"),
            }, clear=True):
                configured = runpy.run_path(str(settings.BASE_DIR / "config/settings.py"))
            load.assert_called_once_with(settings.BASE_DIR / ".env", override=False)
        self.assertEqual(configured["SECRET_KEY"], "process-test-key")

    def test_inactivity_window_configuration(self):
        self.assertEqual(self.load_settings()['JOB_INACTIVITY_DAYS'], 14)
        self.assertEqual(self.load_settings(JOB_INACTIVITY_DAYS='7')['JOB_INACTIVITY_DAYS'], 7)
        for value in ['0', '-1', 'bad']:
            with self.assertRaisesMessage(ImproperlyConfigured, 'JOB_INACTIVITY_DAYS must be a positive integer'):
                self.load_settings(JOB_INACTIVITY_DAYS=value)

    def test_production_rejects_wildcard_hosts(self):
        with self.assertRaisesMessage(ImproperlyConfigured, 'Wildcard ALLOWED_HOSTS'):
            self.load_settings(DEBUG='False', SECRET_KEY='test-key', ALLOWED_HOSTS='*')

    def test_outbound_email_safe_defaults_and_signature_environment(self):
        configured = self.load_settings()
        self.assertFalse(configured['CRM_EMAIL_ENABLED'])
        self.assertEqual(configured['EMAIL_BACKEND'], 'django.core.mail.backends.console.EmailBackend')
        for name in ('CRM_EMAIL_REPLY_TO', 'CRM_EMAIL_SIGNATURE'):
            self.assertEqual(configured[name], '')
        # Enabling email must never fall back to a built-in sender.
        self.assertEqual(self.load_settings(CRM_EMAIL_ENABLED='True')['DEFAULT_FROM_EMAIL'], '')
        configured = self.load_settings(CRM_EMAIL_ENABLED='True', EMAIL_TIMEOUT='12',
            DEFAULT_FROM_EMAIL='Casey Example <casey@example.com>',
            CRM_EMAIL_SIGNATURE='Casey Example\\ncasey@example.com\\n555-0100')
        self.assertEqual(configured['EMAIL_TIMEOUT'], 12)
        self.assertEqual(configured['DEFAULT_FROM_EMAIL'], 'Casey Example <casey@example.com>')
        self.assertEqual(configured['CRM_EMAIL_SIGNATURE'], 'Casey Example\ncasey@example.com\n555-0100')
