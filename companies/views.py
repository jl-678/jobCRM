from core.history import RelatedActivityHistoryMixin, related_history
from django.db.models import Count, Q
from django.db.models.functions import Lower
from django.urls import reverse_lazy
from django.views.generic import CreateView, UpdateView, DetailView, DeleteView
from core.crud import RecordListView, WorkspaceQuerysetMixin, WorkspaceFormMixin, InlineRelatedFormMixin
from .models import Company
from .forms import CompanyForm, CompanyCreateForm
from jobs.forms import QuickJobForm


class CompanyListView(RecordListView):
    model = Company
    sort_fields = {
        'name': [Lower('name')], '-name': [Lower('name').desc()],
        'industry': [Lower('industry'), Lower('name')],
        '-industry': [Lower('industry').desc(), Lower('name')],
        'contacts': ['contact_count', Lower('name')],
        '-contacts': ['-contact_count', Lower('name')],
        'jobs': ['job_count', Lower('name')],
        '-jobs': ['-job_count', Lower('name')],
        'updated': ['-updated_at'],
    }

    def get_sort(self):
        sort = self.request.GET.get('sort', 'name')
        return sort if sort in self.sort_fields else 'name'

    def get_queryset(self):
        queryset = super().get_queryset().annotate(contact_count=Count("contacts", filter=Q(contacts__workspace=self.workspace), distinct=True), job_count=Count("jobs", filter=Q(jobs__workspace=self.workspace), distinct=True))
        q = self.request.GET.get("q", "").strip()
        if q:
            queryset = queryset.filter(Q(name__icontains=q) | Q(industry__icontains=q))
        return queryset.order_by(*self.sort_fields[self.get_sort()], 'id')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        sort = context['sort'] = self.get_sort()
        context['sort_headers'] = [
            {
                'label': label,
                'next_sort': '-' + field if sort == field else field,
                'direction': 'ascending' if sort == field else 'descending' if sort == '-' + field else 'none',
            }
            for field, label in [('name', 'Company Name'), ('industry', 'Industry'),
                                 ('contacts', 'Contacts'), ('jobs', 'Jobs')]
        ]
        return context


class CompanyDetailView(WorkspaceQuerysetMixin, DetailView):
    model = Company

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["contacts"] = self.object.contacts.filter(workspace=self.workspace).order_by("first_name", "last_name", "id")
        context["jobs"] = self.object.jobs.filter(workspace=self.workspace)
        context.update(related_history(self.object, self.workspace, "company"))
        return context


class CompanyCreateView(WorkspaceQuerysetMixin, InlineRelatedFormMixin, WorkspaceFormMixin, CreateView):
    model = Company
    form_class = CompanyCreateForm
    template_name = "companies/company_form.html"
    inline_form_class = QuickJobForm
    inline_toggle = "add_job"
    extra_context = {"title": "Add company", "cancel_url": reverse_lazy("companies:list")}

    def save_form(self, form):
        response = super().save_form(form)
        if form.cleaned_data['add_job']:
            job = self.get_inline_form().save(commit=False)
            job.company = self.object
            job.save()
        return response


class CompanyUpdateView(WorkspaceQuerysetMixin, WorkspaceFormMixin, UpdateView):
    model = Company
    form_class = CompanyForm
    extra_context = {"title": "Edit company", "cancel_url": reverse_lazy("companies:list")}


class CompanyDeleteView(WorkspaceQuerysetMixin, DeleteView):
    model = Company
    template_name = "core/confirm_delete.html"
    success_url = reverse_lazy("companies:list")


class CompanyActivityHistoryView(RelatedActivityHistoryMixin, WorkspaceQuerysetMixin, DetailView):
    model = Company
    history_kind = "company"
