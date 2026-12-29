from django.contrib.auth.mixins import LoginRequiredMixin
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache

from .permissions import get_workspace_membership


class WorkspaceRequiredMixin(LoginRequiredMixin):
    """Require one authorized workspace, also for superusers in normal views."""

    @method_decorator(never_cache)
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.membership = get_workspace_membership(request.user)
        self.workspace = self.membership.workspace
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            workspace=self.workspace, membership=self.membership, **kwargs
        )
