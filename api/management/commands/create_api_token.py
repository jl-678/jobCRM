from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management.base import BaseCommand, CommandError
from api.models import ApiToken, READ_SCOPE, VALID_SCOPES


class Command(BaseCommand):
    help = "Create a scoped API token (defaults to crm:read). Output contains a secret; store it securely."

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True, help="Existing username")
        parser.add_argument("--name", required=True)
        parser.add_argument("--days", type=int, default=90)
        parser.add_argument(
            "--scope",
            action="append",
            dest="scopes",
            help=f"Grant scope (repeatable or comma-separated; default {READ_SCOPE}). Valid: {', '.join(VALID_SCOPES)}.",
        )

    def handle(self, *args, **options):
        scopes = options["scopes"] or [READ_SCOPE]
        try:
            user = get_user_model().objects.get(username=options["user"])
            token, value = ApiToken.issue(user=user, name=options["name"], days=options["days"], scopes=scopes)
        except get_user_model().DoesNotExist:
            raise CommandError("User not found.") from None
        except (ValidationError, PermissionDenied) as error:
            raise CommandError(str(error)) from None
        self.stderr.write(
            f"Token {token.pk}; scope '{token.scope}'; expires {token.expires_at.isoformat()}. "
            "Save the secret now; it cannot be recovered."
        )
        self.stdout.write(value)
