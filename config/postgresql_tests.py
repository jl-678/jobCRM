"""Optional isolated PostgreSQL test configuration; never a production requirement."""
import os
from django.core.exceptions import ImproperlyConfigured
from .settings import *  # noqa: F403

if os.environ.get('DB_ENGINE') != 'postgresql':
    raise ImproperlyConfigured('Set DB_ENGINE=postgresql explicitly for PostgreSQL tests.')
name = os.environ.get('TEST_DB_NAME', 'test_jobcrm')
if not name.startswith('test_'):
    raise ImproperlyConfigured('TEST_DB_NAME must start with test_.')
DATABASES['default']['TEST'] = {'NAME': name}  # noqa: F405
