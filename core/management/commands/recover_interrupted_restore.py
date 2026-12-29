from django.core.management.base import BaseCommand, CommandError
from core.recovery import rollback_interrupted


class Command(BaseCommand):
    help = 'Roll back an interrupted browser recovery using its saved safety backup.'

    def handle(self, *args, **options):
        try:
            identifier = rollback_interrupted()
        except Exception as error:
            raise CommandError(f'Recovery remains paused ({type(error).__name__}). Inspect the private recovery directory; do not remove the journal before recovering the data pair.') from None
        self.stdout.write(f'Previous database and files recovered from safety backup {identifier}. Sign in again.')
