import json
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from api.schema import build_schema


class Command(BaseCommand):
    help = 'Write docs/api-openapi.json, or verify it with --check.'

    def add_arguments(self, parser):
        parser.add_argument('--check', action='store_true')

    def handle(self, *args, **options):
        path = Path(settings.BASE_DIR) / 'docs/api-openapi.json'
        content = json.dumps(build_schema(), indent=2) + '\n'
        if options['check']:
            if not path.exists() or path.read_text() != content:
                raise CommandError('API schema drift; run export_api_schema and review the diff.')
            self.stdout.write('API schema matches declarations.')
        else:
            path.write_text(content)
            self.stdout.write('Wrote docs/api-openapi.json.')
