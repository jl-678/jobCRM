import logging
import signal
import time
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from notifications.service import run_once
from core.recovery_lock import operation_lock, RecoveryUnavailable

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Send task reminders every minute; --once processes one batch.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')

    def handle(self, *args, **options):
        if options['once']:
            with operation_lock():
                run_once()
            return
        stopping = False

        def stop(*_):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        while not stopping:
            try:
                close_old_connections()
                with operation_lock():
                    run_once()
                Path('/tmp/jobcrm-notification-heartbeat').touch()
            except RecoveryUnavailable:
                logger.info('Reminders paused during recovery')
            except Exception:
                logger.exception('Notification worker batch failed')
            for _ in range(60):
                if stopping:
                    break
                time.sleep(1)
