"""Only a successful worker batch refreshes this container-local heartbeat."""
import sys
import time
from pathlib import Path

path = Path('/tmp/jobcrm-notification-heartbeat')
sys.exit(0 if path.exists() and time.time() - path.stat().st_mtime < 180 else 1)
