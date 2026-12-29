import uuid
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from api.models import ApiToken


class Command(BaseCommand):
    help = "Revoke an API token by its public UUID (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("id")

    def handle(self, *args, **options):
        try:
            identifier = uuid.UUID(options["id"])
        except ValueError:
            raise CommandError("Supply a valid token UUID.") from None
        if not ApiToken.objects.filter(pk=identifier).exists():
            raise CommandError("Token not found.")
        ApiToken.objects.filter(pk=identifier, revoked_at__isnull=True).update(revoked_at=timezone.now())
        self.stdout.write("Token revoked.")
