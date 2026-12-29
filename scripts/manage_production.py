"""Run a management command with a protected production environment file."""
import argparse
import os
from pathlib import Path
import sys
from dotenv import load_dotenv

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--env-file', required=True, type=Path)
options, command = parser.parse_known_args()
if not options.env_file.is_file():
    parser.error('Environment file does not exist.')
load_dotenv(options.env_file, override=False)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
from django.core.management import execute_from_command_line
execute_from_command_line([sys.argv[0], *command])
