from core.history import RelatedActivityHistoryMixin, related_history
import logging

from django.db import transaction
from django.db.models import Case, When, Value, IntegerField, Q, F, Count
from django.db.models.functions import Lower
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.views.generic import CreateView, UpdateView, DeleteView, DetailView, FormView, View

from core.crud import WorkspaceQuerysetMixin, WorkspaceFormMixin, RecordListView, InlineRelatedFormMixin
from core.mixins import WorkspaceRequiredMixin
from .models import JobOpportunity, JobContact, JobDocument
from .queries import with_inactivity
from companies.forms import QuickCompanyForm
from .forms import JobCreateForm, JobForm, JobStatusForm, JobContactForm, DocumentBatchForm, DocumentCategoryForm, DocumentUploadFormSet
from .services import save_documents
from outreach.services import sequence_panel_context

logger = logging.getLogger(__name__)


class JobListView(RecordListView):
    model = JobOpportunity
    remembered_filters = (*RecordListView.remembered_filters, 'status', 'interest', 'remote_type', 'inactive', 'networking_status', 'outreach_plan')
    sort_fields = {
        'updated': ['updated_at'], '-updated': ['-updated_at'],
        'applied': [F('date_applied').asc(nulls_last=True)],
        '-applied': [F('date_applied').desc(nulls_last=True)],
        'interest': ['interest_rank'], '-interest': ['-interest_rank'],
        'title': [Lower('title').asc()], '-title': [Lower('title').desc()],
        'company': [Lower('company__name').asc(nulls_last=True)],
        '-company': [Lower('company__name').desc(nulls_last=True)],
        'networking': ['networking_rank'], '-networking': ['-networking_rank'],
        'outreach_plan': ['outreach_plan'], '-outreach_plan': ['-outreach_plan'],
        'status': ['status'], '-status': ['-status'],
        'contacts': ['company_contact_count'], '-contacts': ['-company_contact_count'],
    }

    def get_sort(self):
        sort = self.request.GET.get('sort', '-updated')
        return sort if sort in self.sort_fields else '-updated'

    def get_queryset(self):
        queryset = with_inactivity(super().get_queryset().select_related('company'), self.workspace)
        queryset = queryset.annotate(company_contact_count=Count(
            'company__contacts', filter=Q(company__contacts__workspace=self.workspace), distinct=True,
        ))
        for term in self.request.GET.get('q', '').split():
            queryset = queryset.filter(Q(title__icontains=term) | Q(company__name__icontains=term) | Q(job_description__icontains=term) | Q(notes__icontains=term))
        status = self.request.GET.get('status', 'active')
        if status == 'active':
            queryset = queryset.filter(status__in=JobOpportunity.ACTIVE_STATUSES)
        elif status != 'all':
            queryset = queryset.filter(status=status)
        if self.request.GET.get('inactive') == '1':
            queryset = queryset.filter(is_inactive=True)
        for field in ['interest', 'remote_type', 'networking_status', 'outreach_plan']:
            if self.request.GET.get(field):
                queryset = queryset.filter(**{field: self.request.GET[field]})
        queryset = queryset.annotate(interest_rank=Case(When(interest='high', then=Value(3)), When(interest='medium', then=Value(2)), default=Value(1), output_field=IntegerField()))
        queryset = queryset.annotate(networking_rank=Case(
            *[When(networking_status=value, then=Value(rank))
              for rank, value in enumerate(JobOpportunity.NetworkingStatus.values)],
            output_field=IntegerField(),
        ))
        return queryset.order_by(*self.sort_fields[self.get_sort()], 'id')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(status=self.request.GET.get('status', 'active'), interest=self.request.GET.get('interest', ''), remote_type=self.request.GET.get('remote_type', ''), statuses=JobOpportunity.Status.choices, interests=JobOpportunity.Interest.choices, remote_types=JobOpportunity.RemoteType.choices)
        context['outreach_plan'] = self.request.GET.get('outreach_plan', '')
        context['outreach_plans'] = JobOpportunity.OutreachPlan.choices
        context['networking_status'] = self.request.GET.get('networking_status', '')
        context['networking_statuses'] = JobOpportunity.NetworkingStatus.choices
        sort = context['sort'] = self.get_sort()
        context['sort_headers'] = [
            {
                'label': label,
                'next_sort': '-' + field if sort == field else field,
                'direction': 'ascending' if sort == field else 'descending' if sort == '-' + field else 'none',
            }
            for field, label in [
                ('company', 'Company'), ('title', 'Job title'), ('contacts', 'Company contacts'), ('status', 'Status'),
                ('interest', 'Interest'), ('outreach_plan', 'Outreach plan'), ('networking', 'Networking status'), ('applied', 'Date applied'),
            ]
        ]
        return context


class JobDetailView(WorkspaceQuerysetMixin, DetailView):
    model = JobOpportunity

    def get_queryset(self):
        return with_inactivity(super().get_queryset().select_related('company'), self.workspace)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['status_form'] = JobStatusForm(instance=self.object, workspace=self.workspace)
        context['documents'] = self.object.documents.filter(workspace=self.workspace)
        context['contact_links'] = self.object.contact_links.filter(contact__workspace=self.workspace).select_related('contact')
        context.update(related_history(self.object, self.workspace, "job"))
        context['email_records'] = self.object.outbound_emails.filter(workspace=self.workspace)[:5]
        context.update(sequence_panel_context(
            self.object.outreach_sequences.filter(workspace=self.workspace).select_related('contact', 'job')))
        return context


class JobActivityHistoryView(RelatedActivityHistoryMixin, WorkspaceQuerysetMixin, DetailView):
    model = JobOpportunity
    history_kind = 'job'

    def get_queryset(self):
        return super().get_queryset().select_related('company')


class JobApplicationPromptMixin:
    def form_valid(self, form):
        self.record_application = form.cleaned_data.get('record_application', False)
        return super().form_valid(form)

    def get_success_url(self):
        if self.record_application and self.object.status == JobOpportunity.Status.APPLIED:
            from django.urls import reverse
            return reverse('activities:create') + f'?job={self.object.pk}&application=1'
        return self.object.get_absolute_url()


class JobCreateView(JobApplicationPromptMixin, WorkspaceQuerysetMixin, InlineRelatedFormMixin, WorkspaceFormMixin, CreateView):
    model = JobOpportunity
    form_class = JobCreateForm
    inline_form_class = QuickCompanyForm
    inline_toggle = 'create_company'
    template_name = 'jobs/job_form.html'
    extra_context = {'title': 'Add job', 'cancel_url': reverse_lazy('jobs:list')}

    def save_form(self, form):
        if form.cleaned_data['create_company']:
            form.instance.company = self.get_inline_form().save()
        return super().save_form(form)


class JobUpdateView(JobApplicationPromptMixin, WorkspaceQuerysetMixin, WorkspaceFormMixin, UpdateView):
    model = JobOpportunity
    form_class = JobForm
    template_name = 'jobs/job_form.html'
    extra_context = {'title': 'Edit job', 'cancel_url': reverse_lazy('jobs:list')}


class JobStatusView(JobApplicationPromptMixin, WorkspaceQuerysetMixin, WorkspaceFormMixin, UpdateView):
    model = JobOpportunity
    form_class = JobStatusForm
    http_method_names = ['post']
    extra_context = {'title': 'Update job status, interest, outreach plan and networking', 'cancel_url': reverse_lazy('jobs:list')}


class JobDeleteView(WorkspaceQuerysetMixin, DeleteView):
    model = JobOpportunity
    template_name = 'jobs/job_confirm_delete.html'
    success_url = reverse_lazy('jobs:list')


class JobParentMixin(WorkspaceRequiredMixin):
    http_method_names = ['get', 'post', 'head', 'options']

    def get_job(self):
        return get_object_or_404(JobOpportunity, pk=self.kwargs['job_pk'], workspace=self.workspace)


class JobContactFormMixin:

    model = JobContact
    form_class = JobContactForm
    template_name = 'core/record_form.html'
    extra_context = {'title': 'Associate contact', 'cancel_url': reverse_lazy('jobs:list')}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'job': self.get_job()}

    def get_success_url(self):
        return self.object.job.get_absolute_url()

    def form_valid(self, form):
        from django.db import IntegrityError
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(None, 'This contact is already associated with the job.')
            return self.form_invalid(form)


class JobContactCreateView(JobParentMixin, JobContactFormMixin, CreateView):
    template_name = 'jobs/contact_associate_form.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['job'] = self.get_job()
        context['cancel_url'] = context['job'].get_absolute_url()
        return context


class JobContactUpdateView(JobParentMixin, JobContactFormMixin, UpdateView):
    extra_context = {'title': 'Edit contact’s role in this opportunity and notes', 'cancel_url': reverse_lazy('jobs:list')}

    def get_queryset(self):
        return JobContact.objects.filter(job=self.get_job(), contact__workspace=self.workspace)


class JobContactDeleteView(JobParentMixin, DeleteView):
    model = JobContact
    template_name = 'jobs/contact_confirm_delete.html'

    def get_queryset(self):
        return JobContact.objects.filter(job=self.get_job(), contact__workspace=self.workspace)

    def get_success_url(self):
        return self.get_job().get_absolute_url()


class DocumentUploadView(JobParentMixin, FormView):
    form_class = DocumentUploadFormSet
    template_name = 'jobs/document_form.html'

    def get_form_class(self):
        # Accept submissions from an already-open older upload screen.
        if self.request.method == 'POST' and 'documents-TOTAL_FORMS' not in self.request.POST:
            return DocumentBatchForm
        return super().get_form_class()

    def get_form_kwargs(self):
        self.get_job()  # Authorize before validating or reading uploads.
        kwargs = super().get_form_kwargs()
        if self.get_form_class() is DocumentUploadFormSet:
            kwargs['prefix'] = 'documents'
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(job=self.get_job(), **kwargs)
        form = context['form']
        context['upload_rows'] = form if isinstance(form, DocumentUploadFormSet) else DocumentUploadFormSet(prefix='documents')
        return context

    def form_valid(self, form):
        job = self.get_job()
        if isinstance(form, DocumentUploadFormSet):
            rows = [row for row in form.cleaned_data if row.get('file')]
            if not rows:
                return self.render_to_response(self.get_context_data(form=form, upload_error='Choose at least one file to upload.'))
            files = [row['file'] for row in rows]
            categories = [row['document_type'] for row in rows]
        else:
            files, categories = form.cleaned_data['file'], form.cleaned_data['document_type']
        try:
            save_documents(job=job, user=self.request.user,
                           files=files, document_types=categories)
        except Exception:
            logger.exception('Document upload failed for job %s', job.pk)
            return self.render_to_response(self.get_context_data(
                form=form, upload_error='The document upload could not be saved. Please try again.',
            ))
        return redirect(job)


class DocumentDownloadView(WorkspaceRequiredMixin, View):
    http_method_names = ['get', 'head']
    inline = False

    def get(self, request, pk):
        document = get_object_or_404(JobDocument, pk=pk, workspace=self.workspace, job__workspace=self.workspace)
        if self.inline and not document.is_pdf:
            raise Http404('Only PDFs can be viewed inline.')
        try:
            stream = document.file.open('rb')
        except FileNotFoundError:
            raise Http404('Document file is unavailable.') from None
        response = FileResponse(stream, as_attachment=not self.inline, filename=document.original_filename, content_type='application/pdf' if self.inline else 'application/octet-stream')
        response['Cache-Control'] = 'private, no-store'
        return response


class DocumentPreviewView(DocumentDownloadView):
    inline = True


class DocumentUpdateView(WorkspaceQuerysetMixin, UpdateView):
    model = JobDocument
    form_class = DocumentCategoryForm
    template_name = 'jobs/document_category_form.html'

    def get_queryset(self):
        return super().get_queryset().filter(job__workspace=self.workspace).select_related('job')


class DocumentDeleteView(WorkspaceQuerysetMixin, DeleteView):
    model = JobDocument
    template_name = 'jobs/document_confirm_delete.html'

    def get_queryset(self):
        return super().get_queryset().filter(job__workspace=self.workspace).select_related('job')

    def get_success_url(self):
        return self.object.job.get_absolute_url()
