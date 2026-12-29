from django.core.exceptions import PermissionDenied

from .models import WorkspaceMembership


def get_workspace_membership(user):
    """Resolve authorization from the account, never from request parameters."""
    if not user.is_authenticated:
        raise PermissionDenied("Please log in to access your workspace.")
    try:
        return WorkspaceMembership.objects.select_related("workspace").get(user=user)
    except (WorkspaceMembership.DoesNotExist, WorkspaceMembership.MultipleObjectsReturned):
        raise PermissionDenied("Ask an administrator to configure your workspace.") from None
