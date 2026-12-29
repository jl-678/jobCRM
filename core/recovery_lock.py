"""Cross-process gate for requests, reminder batches, backups, and recovery."""
import fcntl
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import time
import threading
import uuid

from django.conf import settings
from django.http import HttpResponse, JsonResponse

_current = ContextVar('jobcrm_operation_lock', default=None)
CONFIRM_PATH = '/account/recovery/confirm/'


class RecoveryUnavailable(Exception):
    pass


def database_path():
    name = str(settings.DATABASES['default']['NAME'])
    if settings.DATABASES['default']['ENGINE'] != 'django.db.backends.sqlite3' or name == ':memory:' or name.startswith('file:'):
        return None
    return Path(name).resolve()


def journal_path():
    path = database_path()
    if path is None:
        raise RecoveryUnavailable('Recovery requires a file-backed SQLite database.')
    return path.parent / '.jobcrm-recovery.json'


class Lease:
    def __init__(self, descriptor=None):
        self.descriptor = descriptor
        self.mutex = threading.Lock()

    def close(self):
        with self.mutex:
            descriptor, self.descriptor = self.descriptor, None
            if descriptor is not None:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)


def acquire(*, exclusive=False, allow_pending=False, timeout=2):
    path = database_path()
    if path is None:
        return Lease()
    if not path.is_file():
        if journal_path().exists():
            raise RecoveryUnavailable('An interrupted recovery needs administrator attention. Run recover_interrupted_restore on the server.')
        return Lease()
    descriptor = os.open(path.parent / '.jobcrm-operation.lock', os.O_CREAT | os.O_RDWR, 0o600)
    lease = Lease(descriptor)
    try:
        deadline = time.monotonic() + timeout
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        while True:
            try:
                fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RecoveryUnavailable('Recovery is running or another operation is still active. Please retry shortly.') from None
                time.sleep(0.05)
        if journal_path().exists() and not allow_pending:
            raise RecoveryUnavailable('An interrupted recovery needs administrator attention. Run recover_interrupted_restore on the server.')
        return lease
    except BaseException:
        lease.close()
        raise


@contextmanager
def operation_lock(*, exclusive=False, allow_pending=False, timeout=2):
    path = database_path()
    current = _current.get()
    if current is not None and current[0] == path:
        if exclusive and not current[1]:
            raise RecoveryUnavailable('Recovery cannot run inside an ordinary request.')
        yield
        return
    lease = acquire(exclusive=exclusive, allow_pending=allow_pending, timeout=timeout)
    token = _current.set((path, exclusive))
    try:
        yield
    finally:
        _current.reset(token)
        lease.close()


class RecoveryGateMiddleware:
    """Run before sessions/auth so no request reads a changing database/media pair."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        exclusive = request.path_info == CONFIRM_PATH and request.method == 'POST'
        if exclusive:
            # Buffer this small confirmation form before acquiring the exclusive
            # gate. Slow or oversized anonymous uploads must not pause the app.
            try:
                if int(request.META.get('CONTENT_LENGTH') or 0) > 16384 or len(request.body) > 16384:
                    return HttpResponse('Confirmation request is too large.', status=413)
            except (ValueError, OSError):
                return HttpResponse('Invalid confirmation request.', status=400)
        try:
            lease = acquire(exclusive=exclusive)
        except RecoveryUnavailable as error:
            if request.path_info.startswith('/api/v1/'):
                request_id = str(uuid.uuid4())
                response = JsonResponse({'error': {'code': 'recovery_unavailable', 'message': str(error), 'fields': {}}, 'request_id': request_id}, status=503)
                response['X-Request-ID'] = request_id
            else:
                response = HttpResponse(str(error), status=503, content_type='text/plain')
            response['Retry-After'] = '3'
            response['Cache-Control'] = 'no-store'
            if request.method == 'HEAD':
                response.content = b''
            return response
        token = _current.set((database_path(), exclusive))
        try:
            response = self.get_response(request)
            if response.streaming:
                original = response.streaming_content
                def streaming_content():
                    try:
                        yield from original
                    finally:
                        lease.close()
                response.streaming_content = streaming_content()
                response._resource_closers.append(lease.close)
            else:
                lease.close()
            return response
        except BaseException:
            lease.close()
            raise
        finally:
            # Do not carry a context token into streaming iteration, which can
            # occur in a different thread. Only the OS lease outlives the request.
            _current.reset(token)
