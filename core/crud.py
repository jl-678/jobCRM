from django.db import IntegrityError, transaction
from django.http import Http404, QueryDict
from django.shortcuts import redirect
from django.views.generic import ListView
from .mixins import WorkspaceRequiredMixin


class WorkspaceQuerysetMixin(WorkspaceRequiredMixin):
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return super().get_queryset().filter(workspace=self.workspace)


class WorkspaceFormMixin:
    template_name = "core/record_form.html"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "workspace": self.workspace}

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return self.save_form(form)
        except IntegrityError:
            form.add_error(None, "This record conflicts with an existing record. Please check and try again.")
            return self.form_invalid(form)

    def save_form(self, form):
        """Save the primary record and any related records in one transaction."""
        return super().form_valid(form)


class InlineRelatedFormMixin:
    """Validate an optional second form before saving both records."""

    def get_inline_form(self):
        if not hasattr(self, '_inline_form'):
            self._inline_form = self.inline_form_class(
                self.request.POST if self.request.method == 'POST' else None,
                prefix='related', workspace=self.workspace,
            )
        return self._inline_form

    def get_context_data(self, **kwargs):
        return super().get_context_data(inline_form=self.get_inline_form(), **kwargs)

    def form_invalid(self, form):
        if form[self.inline_toggle].value():
            self.get_inline_form().is_valid()
        return super().form_invalid(form)

    def form_valid(self, form):
        if form.cleaned_data[self.inline_toggle] and not self.get_inline_form().is_valid():
            return self.form_invalid(form)
        return super().form_valid(form)


class RecordListView(WorkspaceQuerysetMixin, ListView):
    paginate_by = 25
    remembered_filters = ('q', 'sort')

    def get(self, request, *args, **kwargs):
        session_key = f'list_filters:{request.user.pk}:{self.workspace.pk}:{request.resolver_match.view_name}'
        if request.GET.get('reset') == '1':
            request.session.pop(session_key, None)
            return redirect(request.path)

        # Explicit filters replace remembered choices, including cleared fields and
        # unchecked checkboxes. Pagination alone continues the remembered search.
        original_query = request.GET
        restoring = False
        if not any(name in request.GET for name in self.remembered_filters):
            remembered = request.session.get(session_key, '')
            if remembered:
                restoring = True
                query = QueryDict(remembered, mutable=True)
                query.update(request.GET)
                request.GET = query

        try:
            response = super().get(request, *args, **kwargs)
        except Http404:
            if not restoring or original_query:
                raise
            # A remembered related record may have been deleted since the last visit.
            request.session.pop(session_key, None)
            request.GET = original_query
            return super().get(request, *args, **kwargs)
        filter_form = getattr(self, 'filter_form', None)
        if restoring and filter_form is not None and not filter_form.is_valid():
            request.session.pop(session_key, None)
            request.GET = original_query
            return super().get(request, *args, **kwargs)
        if response.status_code == 200 and (filter_form is None or filter_form.is_valid()):
            query = QueryDict(mutable=True)
            for name in self.remembered_filters:
                if name in request.GET:
                    query[name] = request.GET[name]
            remembered = query.urlencode()
            if request.session.get(session_key, '') != remembered:
                request.session[session_key] = remembered
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["q"] = self.request.GET.get("q", "").strip()
        context["sort"] = self.request.GET.get("sort", "")
        return context
