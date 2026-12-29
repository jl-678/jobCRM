from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Case, When, Value, IntegerField
from django.db.models.functions import Lower
from django.db import IntegrityError, OperationalError, transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.generic import CreateView, UpdateView, DetailView, View

from core.crud import WorkspaceQuerysetMixin, RecordListView
from .saved_models import SavedJob, normalized_url
from .saved_forms import SavedJobForm, PromotionForm
from .saved_services import matching_jobs, promote


class ExploringList(RecordListView):
    model = SavedJob
    remembered_filters = ('status',)
    template_name = 'jobs/exploring_list.html'

    sort_fields = {'company': 'company_name', 'title': 'job_title', 'url': 'url', 'notes': 'notes', 'interest': 'interest'}

    def get_queryset(self):
        self.status = self.request.GET.get('status', 'exploring')
        if self.status not in SavedJob.Status.values:
            self.status = 'exploring'
        # Preserve the intent of existing saved sort preferences after the rename.
        self.sort = {'priority': 'interest', '-priority': '-interest'}.get(
            self.request.user.exploring_sort, self.request.user.exploring_sort)
        requested = self.request.GET.get('sort')
        allowed = set(self.sort_fields) | {'-' + key for key in self.sort_fields}
        if requested in allowed:
            self.sort = requested
            if requested != self.request.user.exploring_sort:
                get_user_model().objects.filter(pk=self.request.user.pk).update(exploring_sort=requested)
        if self.sort not in allowed:
            self.sort = 'company'
        if self.sort.lstrip('-') == 'interest':
            order = Case(When(interest='high', then=Value(1)),
                         When(interest='medium', then=Value(2)), default=Value(3),
                         output_field=IntegerField())
        else:
            order = Lower(self.sort_fields[self.sort.lstrip('-')])
        order = order.desc() if self.sort.startswith('-') else order.asc()
        return super().get_queryset().filter(status=self.status).order_by(order, 'id')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(statuses=SavedJob.Status.choices, **kwargs)
        context.update(sort=self.sort, status=self.status, sort_headers=[
            {'label': label, 'next': '-' + key if self.sort == key else key,
             'direction': 'descending' if self.sort == '-' + key else 'ascending' if self.sort == key else 'none'}
            for key, label in [('company', 'Company'), ('title', 'Title'), ('url', 'Job listing'), ('notes', 'Notes'), ('interest', 'Interest')]
        ])
        return context


class SavedFormMixin:
    model = SavedJob
    form_class = SavedJobForm
    template_name = 'jobs/saved_form.html'

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workspace': self.workspace}

    def form_valid(self, form):
        duplicate = SavedJob.objects.filter(workspace=self.workspace, url_key=normalized_url(form.cleaned_data['url'])).exclude(pk=form.instance.pk).first()
        if duplicate:
            messages.info(self.request, f'This URL is already saved ({duplicate.get_status_display()}).')
            return redirect(duplicate)
        try:
            with transaction.atomic():
                if isinstance(self, SavedEdit):
                    # A stale edit must never overwrite a concurrent promotion.
                    updated = SavedJob.objects.filter(
                        pk=form.instance.pk, workspace=self.workspace, status='exploring',
                    ).update(url=form.cleaned_data['url'],
                             url_key=normalized_url(form.cleaned_data['url']),
                             company_name=form.cleaned_data['company_name'],
                             job_title=form.cleaned_data['job_title'], notes=form.cleaned_data['notes'],
                             interest=form.cleaned_data['interest'], updated_at=timezone.now())
                    if not updated:
                        messages.info(self.request, 'This entry is no longer Exploring. Your edit was not saved.')
                        return redirect(form.instance)
                    response = redirect(form.instance)
                else:
                    response = super().form_valid(form)
        except IntegrityError:
            duplicate = SavedJob.objects.filter(workspace=self.workspace, url_key=normalized_url(form.cleaned_data['url'])).first()
            if duplicate:
                messages.info(self.request, 'This URL is already saved.')
                return redirect(duplicate)
            raise
        messages.success(self.request, 'Saved to Exploring.' if isinstance(self, SavedCreate) else 'Saved entry updated.')
        return response


class SavedCreate(WorkspaceQuerysetMixin, SavedFormMixin, CreateView):
    extra_context = {'title': 'Quick Save', 'save_label': 'Save to Exploring'}


class SavedEdit(WorkspaceQuerysetMixin, SavedFormMixin, UpdateView):
    extra_context = {'title': 'Edit saved opportunity', 'save_label': 'Save changes'}

    def get_queryset(self):
        return super().get_queryset().filter(status='exploring')


class SavedDetail(WorkspaceQuerysetMixin, DetailView):
    model = SavedJob
    template_name = 'jobs/saved_detail.html'


class SavedDismiss(WorkspaceQuerysetMixin, View):
    def post(self, request, pk):
        get_object_or_404(SavedJob, pk=pk, workspace=self.workspace)
        SavedJob.objects.filter(pk=pk, workspace=self.workspace, status='exploring').update(status='dismissed', updated_at=timezone.now())
        messages.success(request, 'Saved entry dismissed. CRM records were unchanged.')
        return redirect('exploring:list')


class SavedRestore(WorkspaceQuerysetMixin, View):
    def post(self, request, pk):
        get_object_or_404(SavedJob, pk=pk, workspace=self.workspace)
        restored = SavedJob.objects.filter(
            pk=pk, workspace=self.workspace, status=SavedJob.Status.DISMISSED,
        ).update(status=SavedJob.Status.EXPLORING, updated_at=timezone.now())
        if restored:
            messages.success(request, 'Saved opportunity restored to Exploring.')
        else:
            messages.info(request, 'Only dismissed opportunities can be restored.')
        return redirect('exploring:list')


class SavedPursue(WorkspaceQuerysetMixin, UpdateView):
    model = SavedJob
    form_class = PromotionForm
    template_name = 'jobs/saved_form.html'
    extra_context = {'title': 'Pursue saved opportunity', 'save_label': 'Confirm Pursue', 'promotion': True}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        url = self.request.POST.get('url', self.object.url) if self.request.method == 'POST' else self.object.url
        try:
            matches = matching_jobs(self.workspace, url)
        except ValueError:
            matches = matching_jobs(self.workspace, self.object.url).none()
        return {**kwargs, 'workspace': self.workspace, 'matches': matches}

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.status != 'exploring':
            return redirect(self.object)
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.status != 'exploring':
            return redirect(self.object)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            result = promote(saved=self.object, data=form.cleaned_data)
        except (ValidationError, IntegrityError, OperationalError) as exc:
            if isinstance(exc, ValidationError):
                error = ' '.join(exc.messages)
            else:
                error = 'A conflicting update prevented promotion. Review the values and try again.'
            form.add_error(None, error)
            return self.form_invalid(form)
        messages.success(self.request, 'Saved opportunity linked to its CRM Job.')
        return redirect(result.promoted_job if result.promoted_job_id else result)
