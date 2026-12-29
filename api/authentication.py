import hashlib
import secrets
import uuid

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from core.permissions import get_workspace_membership
from .models import ApiToken


class ApiError(Exception):
    def __init__(self, status, code, message, fields=None):
        self.status, self.code, self.message = status, code, message
        self.fields = fields or {}


def authenticate(request):
    invalid = ApiError(401, "invalid_credentials", "A valid API bearer token is required.")
    parts = request.headers.get("Authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or len(parts[1]) > 256:
        raise invalid
    try:
        identifier, secret = parts[1].split(".", 1)
        if not identifier.startswith("jcrm_") or not secret:
            raise ValueError
        identifier = uuid.UUID(identifier[5:])
    except (ValueError, TypeError):
        raise invalid from None
    token = ApiToken.objects.select_related("user", "workspace").filter(pk=identifier).first()
    digest = hashlib.sha256(secret.encode()).hexdigest()
    if token is None or not secrets.compare_digest(token.secret_digest, digest):
        raise invalid
    if token.revoked_at is not None or token.expires_at <= timezone.now():
        raise invalid
    denied = ApiError(403, "access_denied", "This credential is not authorized for this workspace.")
    if not token.user.is_active or not token.scopes:
        raise denied
    try:
        membership = get_workspace_membership(token.user)
    except PermissionDenied:
        raise denied from None
    if membership.workspace_id != token.workspace_id:
        raise denied
    request.api_token = token
    request.api_workspace = membership.workspace
    return token


def require_scope(request, scope):
    if not request.api_token.has_scope(scope):
        raise ApiError(403, "insufficient_scope", f"This credential requires the {scope} scope for this action.")
