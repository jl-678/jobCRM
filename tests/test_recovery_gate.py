import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.http import FileResponse
from django.test import RequestFactory, SimpleTestCase

from core.recovery_lock import RecoveryGateMiddleware, RecoveryUnavailable, acquire


class RecoveryGateTests(SimpleTestCase):
    def test_oversized_confirmation_never_acquires_exclusive_gate(self):
        request = RequestFactory().post('/account/recovery/confirm/', data=b'x' * 20000,
                                        content_type='application/octet-stream')
        handler = Mock()
        with patch('core.recovery_lock.acquire') as gate:
            response = RecoveryGateMiddleware(handler)(request)
        self.assertEqual(response.status_code, 413)
        gate.assert_not_called()
        handler.assert_not_called()

    def test_streaming_response_keeps_gate_until_closed(self):
        with TemporaryDirectory(prefix='jobcrm-streaming-gate-') as directory:
            database = Path(directory) / 'db.sqlite3'
            database.touch()
            with patch('core.recovery_lock.database_path', return_value=database):
                response = RecoveryGateMiddleware(lambda request: FileResponse(io.BytesIO(b'private bytes')))(
                    RequestFactory().get('/documents/example/download/'))
                with self.assertRaises(RecoveryUnavailable):
                    acquire(exclusive=True, timeout=0)
                response.close()
                lease = acquire(exclusive=True, timeout=0)
                lease.close()
                self.assertTrue(response.closed)
