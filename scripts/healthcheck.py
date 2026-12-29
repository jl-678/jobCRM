"""Local probe. Host must be present in ALLOWED_HOSTS; never forge HTTPS headers."""
import os
import sys
from urllib.request import Request, urlopen

try:
    request = Request('http://127.0.0.1:8000/health/', headers={'Host': os.environ.get('HEALTHCHECK_HOST', 'localhost')})
    with urlopen(request, timeout=4) as response:
        if response.status != 200 or response.read() != b'ok\n':
            sys.exit(1)
except Exception:
    sys.exit(1)
