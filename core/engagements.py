import uuid
from django import forms
from django.db import transaction, IntegrityError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from .crud import WorkspaceQuerysetMixin, RecordListView
from companies.models import Company
from companies.queries import company_choices
from contacts.models import Contact
from jobs.models import JobOpportunity


def scoped_object(model, value, workspace):
    try:
        identifier = uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise Http404 from None
    return get_object_or_404(model, pk=identifier, workspace=workspace)


class RelationshipFilterForm(forms.Form):
    q = forms.CharField(required=False, label='Search')
    company = forms.ModelChoiceField(queryset=Company.objects.none(), required=False)
    job = forms.ModelChoiceField(queryset=JobOpportunity.objects.none(), required=False)
    contact = forms.ModelChoiceField(queryset=Contact.objects.none(), required=False)
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, workspace, **kwargs):
        super().__init__(*args, **kwargs)
        for field, model in [('company', Company), ('job', JobOpportunity), ('contact', Contact)]:
            self.fields[field].queryset = model.objects.filter(workspace=workspace)
        self.fields['company'].queryset = company_choices(workspace)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'

    def clean(self):
        data = super().clean()
        if data.get('date_from') and data.get('date_to') and data['date_from'] > data['date_to']:
            raise forms.ValidationError('Start date must not be after end date.')
        return data


class RelationshipListView(RecordListView):
    remembered_filters = (*RecordListView.remembered_filters, 'company', 'job', 'contact', 'date_from', 'date_to')

    def get_queryset(self):
        queryset = super().get_queryset().select_related('company', 'job').prefetch_related('contacts')
        self.filter_form = RelationshipFilterForm(self.request.GET, workspace=self.workspace)
        if not self.filter_form.is_valid():
            return queryset.none()
        data = self.filter_form.cleaned_data
        for field in ['company', 'job']:
            if data.get(field):
                queryset = queryset.filter(Q(company=data[field]) | Q(job__company=data[field])) if field == 'company' else queryset.filter(job=data[field])
        if data.get('contact'):
            queryset = queryset.filter(contacts=data['contact'])
        for term in data.get('q', '').split():
            queryset = queryset.filter(Q(**{f'{self.search_fields[0]}__icontains': term}) | Q(**{f'{self.search_fields[1]}__icontains': term}))
        for param, lookup in [('date_from', 'gte'), ('date_to', 'lte')]:
            if data.get(param):
                queryset = queryset.filter(**{f'{self.date_field}__{lookup}': data[param]})
        return queryset.distinct()

    def get_context_data(self, **kwargs):
        return super().get_context_data(filter_form=self.filter_form, **kwargs)


class RelationshipEditMixin:
    template_name = 'core/engagement_form.html'

    def get_initial(self):
        initial = super().get_initial()
        if self.object is not None:
            return initial
        for field, model in [('company', Company), ('job', JobOpportunity), ('contact', Contact)]:
            value = self.request.GET.get(field)
            if value:
                obj = scoped_object(model, value, self.workspace)
                initial['contacts' if field == 'contact' else field] = [obj.pk] if field == 'contact' else obj.pk
                if field == 'job' and obj.company_id and 'company' not in initial:
                    initial['company'] = obj.company_id
        return initial

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workspace': self.workspace, 'user': self.request.user}

    def get_context_data(self, **kwargs):
        from activities.models import Activity
        context = super().get_context_data(**kwargs)
        applications = {}
        current_id = self.object.pk if self.model is Activity and self.object else None
        for activity in Activity.objects.filter(workspace=self.workspace, activity_type=Activity.Type.APPLICATION_SUBMITTED).exclude(pk=current_id):
            applications.setdefault(str(activity.job_id), []).append({'url': activity.get_absolute_url(), 'subject': activity.subject})
        context['job_suggestions'] = [
            {'id': str(job.pk), 'company': str(job.company_id) if job.company_id else '', 'date_applied': job.date_applied.isoformat() if job.date_applied else '', 'applications': applications.get(str(job.pk), [])}
            for job in JobOpportunity.objects.filter(workspace=self.workspace)
        ]
        context['is_activity'] = self.model is Activity
        if context['is_activity']:
            from outreach.choices import TOUCHES
            context['is_sequence_activity'] = context['form']['outreach_stage'].value() in TOUCHES
        return context

    def form_valid(self, form):
        from activities.models import Activity
        creating = self.object is None
        token = form.cleaned_data.get('submission_token')
        try:
            with transaction.atomic():
                existing = self.model.objects.filter(workspace=self.workspace, submission_token=token).first() if creating else None
                if existing:
                    self.object = existing
                else:
                    job = form.cleaned_data.get('job')
                    if self.model is Activity and job and form.cleaned_data.get('activity_type') == Activity.Type.APPLICATION_SUBMITTED:
                        JobOpportunity.objects.select_for_update().get(pk=job.pk, workspace=self.workspace)
                        existing_submission = Activity.objects.filter(workspace=self.workspace, job=job, activity_type=Activity.Type.APPLICATION_SUBMITTED).exclude(pk=form.instance.pk)
                        if existing_submission.exists() and not form.cleaned_data.get('confirm_additional_submission'):
                            form.add_error('confirm_additional_submission', 'An application activity already exists. Confirm a distinct additional submission.')
                            return self.form_invalid(form)
                    self.object = form.save(commit=False)
                    if creating and self.model is Activity and self.object.completed_task_id:
                        from tasks.models import Task
                        # Claim the task conditionally so two activities cannot complete it.
                        claimed = Task.objects.filter(
                            pk=self.object.completed_task_id, workspace=self.workspace,
                            status=Task.Status.OPEN, completion_activity__isnull=True,
                        ).update(status=Task.Status.COMPLETED, completed_at=timezone.now(), updated_at=timezone.now())
                        if not claimed:
                            form.add_error('completed_task', 'This task is no longer open. Reload and choose another task or leave it blank.')
                            return self.form_invalid(form)
                    if creating:
                        self.object.submission_token = token
                        if self.model is Activity:
                            self.object.created_by = self.request.user
                    if not creating and self.model is not Activity:
                        # Only write task status when explicitly changed in the edit form.
                        fields = [name for name in form._meta.fields if name != 'contacts']
                        if 'status' in fields:
                            if form.status_changed:
                                fields.append('completed_at')
                            else:
                                fields.remove('status')
                        self.object.save(update_fields=[*fields, 'updated_at'])
                    else:
                        self.object.save()
                    form.save_m2m()
                    self.save_related_records(form)
                    if self.model is Activity:
                        from outreach.services import ensure_sequences
                        ensure_sequences(self.object)
                    if self.model is Activity and self.object.job_id and self.object.activity_type == Activity.Type.APPLICATION_SUBMITTED and form.cleaned_data.get('populate_date_applied'):
                        JobOpportunity.objects.filter(pk=self.object.job_id, workspace=self.workspace, date_applied__isnull=True).update(date_applied=timezone.localtime(self.object.occurred_at).date())
                    if self.model is Activity and self.object.job_id and self.object.activity_type == Activity.Type.APPLICATION_SUBMITTED and form.cleaned_data.get('mark_job_applied'):
                        JobOpportunity.objects.filter(pk=self.object.job_id, workspace=self.workspace).update(status='applied', updated_at=timezone.now())
        except IntegrityError:
            form.add_error(None, 'This submission has already been saved or conflicts with another record. Please reload before retrying.')
            return self.form_invalid(form)
        if self.model is Activity and self.request.POST.get('action') == 'follow_up':
            from outreach.services import activity_sequences
            sequences = list(activity_sequences(self.object))
            if sequences:
                return redirect(sequences[0] if len(sequences) == 1 else self.object)
            return redirect(reverse('tasks:create') + f'?activity={self.object.pk}')
        return redirect(self.object)

    def save_related_records(self, form):
        """Save optional records inside the activity/task transaction."""
        pass
