import hashlib
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from core.permissions import get_workspace_membership

READ_SCOPE = "crm:read"
DOCUMENTS_READ_SCOPE = "documents:read"
EMAIL_DRAFTS_WRITE_SCOPE = "email_drafts:write"
CRM_WRITE_SCOPE = "crm:write"
VALID_SCOPES = (READ_SCOPE, DOCUMENTS_READ_SCOPE, EMAIL_DRAFTS_WRITE_SCOPE, CRM_WRITE_SCOPE)


def normalize_scopes(scopes):
    """Validate and canonically order space-separated API scopes."""
    if isinstance(scopes, str):
        raw = scopes.replace(",", " ").split()
    else:
        raw = [part for item in scopes for part in str(item).replace(",", " ").split()]
    if not raw:
        raise ValidationError("Supply at least one valid scope.")
    unknown = sorted(set(raw) - set(VALID_SCOPES))
    if unknown:
        raise ValidationError(f"Unsupported scope(s): {', '.join(unknown)}. Valid scopes: {', '.join(VALID_SCOPES)}.")
    chosen = set(raw)
    return " ".join(scope for scope in VALID_SCOPES if scope in chosen)


class ApiToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    scope = models.CharField(max_length=120, default=READ_SCOPE, editable=False)
    secret_digest = models.CharField(max_length=64, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    @property
    def scopes(self):
        parts = self.scope.split()
        if not parts or any(part not in VALID_SCOPES for part in parts):
            return frozenset()
        return frozenset(parts)

    def has_scope(self, required):
        return required in self.scopes

    @classmethod
    def issue(cls, *, user, name, days=90, scopes=(READ_SCOPE,)):
        if not user.is_active:
            raise ValidationError("Choose an active user.")
        if not 1 <= days <= 365:
            raise ValidationError("Lifetime must be between 1 and 365 days.")
        name = name.strip()
        if not name or len(name) > 100:
            raise ValidationError("Supply a name of 1–100 characters.")
        normalized_scope = normalize_scopes(scopes)
        workspace = get_workspace_membership(user).workspace
        secret = secrets.token_urlsafe(32)
        token = cls.objects.create(user=user, workspace=workspace, name=name,
            scope=normalized_scope,
            secret_digest=hashlib.sha256(secret.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=days))
        return token, f"jcrm_{token.pk.hex}.{secret}"


class ApiIdempotencyKey(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    token = models.ForeignKey(ApiToken, null=True, blank=True, on_delete=models.SET_NULL)
    endpoint = models.CharField(max_length=64)
    key = models.CharField(max_length=128)
    request_digest = models.CharField(max_length=64)
    resource_id = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "endpoint", "key"],
                name="unique_api_idempotency_key",
            ),
        ]


class ApiWriteAudit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    token = models.ForeignKey(ApiToken, null=True, blank=True, on_delete=models.SET_NULL)
    token_name = models.CharField(max_length=100)
    action = models.CharField(max_length=40)
    resource_id = models.UUIDField()
    request_id = models.UUIDField()
    source = models.CharField(max_length=10, default='api', choices=[('api', 'API'), ('mcp', 'MCP')])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        indexes = [models.Index(fields=["workspace", "action", "resource_id"], name="api_audit_ws_action_res")]
