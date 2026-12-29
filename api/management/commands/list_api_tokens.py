import json
from django.core.management.base import BaseCommand
from api.models import ApiToken


class Command(BaseCommand):
    help = "List API credential metadata, never secrets or digests."

    def add_arguments(self, parser):
        parser.add_argument("--user", help="Filter by username")

    def handle(self, *args, **options):
        tokens = ApiToken.objects.select_related("user").order_by("created_at", "id")
        if options["user"]:
            tokens = tokens.filter(user__username=options["user"])
        for token in tokens:
            self.stdout.write(json.dumps({"id": str(token.pk), "name": token.name,
                "user": token.user.username, "workspace_id": str(token.workspace_id),
                "scope": token.scope, "created_at": token.created_at.isoformat(),
                "expires_at": token.expires_at.isoformat(),
                "revoked_at": token.revoked_at.isoformat() if token.revoked_at else None}))
