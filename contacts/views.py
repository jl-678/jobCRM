from core.history import RelatedActivityHistoryMixin, related_history
from django.db.models import Q, Max, Count, F
from django.db.models.functions import Lower
from django.urls import reverse_lazy
from django.utils.functional import cached_property
from django.views.generic import CreateView, UpdateView, DetailView, DeleteView
from core.crud import RecordListView, WorkspaceQuerysetMixin, WorkspaceFormMixin, InlineRelatedFormMixin
from core.engagements import scoped_object
from companies.forms import QuickCompanyForm
from companies.models import Company
from jobs.models import JobOpportunity
from .models import Contact
from .forms import ContactCreateForm, ContactForm
from outreach.services import sequence_panel_context


class ContactListView(RecordListView):
    model = Contact
    remembered_filters = (*RecordListView.remembered_filters, 'relationship_type')
    sort_fields = {
        '': ['-updated_at'],
        'name': [Lower('first_name'), Lower('last_name')],
        '-name': [Lower('first_name').desc(), Lower('last_name').desc()],
        'company': [Lower('company__name').asc(nulls_last=True), Lower('first_name'), Lower('last_name')],
        '-company': [Lower('company__name').desc(nulls_last=True), Lower('first_name'), Lower('last_name')],
        'title': [Lower('job_title')], '-title': [Lower('job_title').desc()],
        'relationship_type': ['relationship_type'], '-relationship_type': ['-relationship_type'],
        'last_interaction': [F('last_interaction').asc(nulls_last=True)],
        '-last_interaction': [F('last_interaction').desc(nulls_last=True)],
        'open_tasks': ['open_task_count'], '-open_tasks': ['-open_task_count'],
    }

    def get_sort(self):
        sort = self.request.GET.get('sort', '')
        return sort if sort in self.sort_fields else ''

    def get_queryset(self):
        queryset = super().get_queryset().select_related("company").annotate(last_interaction=Max("activities__occurred_at"), open_task_count=Count("tasks", filter=Q(tasks__status="open", tasks__workspace=self.workspace), distinct=True))
        for term in self.request.GET.get("q", "").split():
            queryset = queryset.filter(Q(first_name__icontains=term) | Q(last_name__icontains=term) | Q(email__icontains=term) | Q(company__name__icontains=term) | Q(job_title__icontains=term))
        relationship = self.request.GET.get("relationship_type", "")
        if relationship:
            queryset = queryset.filter(relationship_type=relationship)
        return queryset.order_by(*self.sort_fields[self.get_sort()], 'id')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["relationship_choices"] = Contact.RelationshipType.choices
        context["relationship_type"] = self.request.GET.get("relationship_type", "")
        sort = context['sort'] = self.get_sort()
        context['sort_headers'] = [
            {
                'label': label,
                'next_sort': '-' + field if sort == field else field,
                'direction': 'ascending' if sort == field else 'descending' if sort == '-' + field else 'none',
            }
            for field, label in [
                ('name', 'Name'), ('company', 'Company'), ('title', 'Title'),
                ('relationship_type', 'Relationship Type'), ('last_interaction', 'Last Interaction'),
                ('open_tasks', 'Open Tasks'),
            ]
        ]
        return context


class ContactDetailView(WorkspaceQuerysetMixin, DetailView):
    model = Contact

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['job_links'] = self.object.job_links.filter(job__workspace=self.workspace).select_related('job', 'job__company')
        context.update(related_history(self.object, self.workspace, "contact"))
        context['email_records'] = self.object.outbound_emails.filter(workspace=self.workspace)[:5]
        context.update(sequence_panel_context(
            self.object.outreach_sequences.filter(workspace=self.workspace).select_related('contact', 'job')))
        return context


class ContactCreateView(WorkspaceQuerysetMixin, InlineRelatedFormMixin, WorkspaceFormMixin, CreateView):
    model = Contact
    form_class = ContactCreateForm
    inline_form_class = QuickCompanyForm
    inline_toggle = 'create_company'
    template_name = "contacts/contact_form.html"
    extra_context = {"title": "Add contact", "cancel_url": reverse_lazy("contacts:list")}

    @cached_property
    def source_job(self):
        job_id = self.request.GET.get('job')
        if job_id:
            return scoped_object(JobOpportunity, job_id, self.workspace)
        return None

    @cached_property
    def source_company(self):
        company_id = self.request.GET.get('company')
        if not company_id and self.source_job:
            company_id = self.source_job.company_id
        if company_id:
            return scoped_object(Company, company_id, self.workspace)
        return None

    def get_initial(self):
        initial = super().get_initial()
        if self.source_company:
            initial['company'] = self.source_company.pk
        if self.source_job:
            initial['job'] = self.source_job.pk
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.source_job:
            context['cancel_url'] = self.source_job.get_absolute_url()
            context['cancel_label'] = 'Back to job'
        elif self.source_company:
            context['cancel_url'] = self.source_company.get_absolute_url()
            context['cancel_label'] = 'Back to company'
        return context

    def get_success_url(self):
        if self.source_job and self.object.job_links.filter(job=self.source_job).exists():
            return self.source_job.get_absolute_url()
        return super().get_success_url()

    def save_form(self, form):
        if form.cleaned_data['create_company']:
            form.instance.company = self.get_inline_form().save()
        return super().save_form(form)


class ContactUpdateView(WorkspaceQuerysetMixin, WorkspaceFormMixin, UpdateView):
    model = Contact
    form_class = ContactForm
    template_name = "contacts/contact_form.html"
    extra_context = {"title": "Edit contact", "cancel_url": reverse_lazy("contacts:list")}


class ContactDeleteView(WorkspaceQuerysetMixin, DeleteView):
    model = Contact
    template_name = "core/confirm_delete.html"
    success_url = reverse_lazy("contacts:list")


class ContactActivityHistoryView(RelatedActivityHistoryMixin, WorkspaceQuerysetMixin, DetailView):
    model = Contact
    history_kind = "contact"
