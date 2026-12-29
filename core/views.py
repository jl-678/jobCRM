from django.views.generic import TemplateView

from .mixins import WorkspaceRequiredMixin


class FoundationView(WorkspaceRequiredMixin, TemplateView):
    template_name = "core/foundation.html"
