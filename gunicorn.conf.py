"""One process, two threads by default: modest SQLite concurrency."""
import os

bind = os.environ.get('GUNICORN_BIND', '127.0.0.1:8000')
workers = int(os.environ.get('GUNICORN_WORKERS', '1'))
threads = int(os.environ.get('GUNICORN_THREADS', '2'))
timeout = int(os.environ.get('GUNICORN_TIMEOUT', '60'))
graceful_timeout = 30
accesslog = '-'
# Keep private API search values out of request-line/query-string logs.
access_log_format = '%(h)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s'
errorlog = '-'
capture_output = True
# Compose/systemd manage the process; no home directory or control socket is needed.
control_socket_disable = True
# Django handles scheme forwarding only when TRUST_PROXY_HEADERS is explicitly on.
secure_scheme_headers = {}
forwarded_allow_ips = ''


def on_starting(server):
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    from django.conf import settings
    if settings.DEBUG:
        raise RuntimeError('Gunicorn production startup requires DEBUG=False.')

    # Unlike runserver, Gunicorn does not run Django's system checks by itself.
    # Fail before accepting traffic if private storage points at public static.
    import django
    django.setup()
    from django.core.management import call_command
    from django.db import connections
    try:
        call_command('check', verbosity=0)
    finally:
        connections.close_all()
