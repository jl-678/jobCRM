from django import forms
from core.relationship_forms import RelationshipForm
from .models import Activity
from outreach.choices import TOUCHES
from django.db.models import Q
from tasks.models import Task


class CompletedTaskSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, **kwargs):
        option = super().create_option(name, value, label, selected, index, **kwargs)
        if hasattr(value, 'instance'):
            task = value.instance
            company_id = task.company_id or (task.job.company_id if task.job_id else None)
            option['attrs']['data-company'] = str(company_id or '')
        return option


class ActivityForm(RelationshipForm):
    subject = forms.CharField(
        max_length=255, required=False,
        help_text='Optional. Leave blank to use the selected type as the subject.',
    )
    mark_job_applied = forms.BooleanField(required=False, label='For Application Submitted: also mark the job Applied')
    populate_date_applied = forms.BooleanField(required=False, label='For Application Submitted: fill the job’s application date if empty')
    confirm_additional_submission = forms.BooleanField(required=False, label='Record a distinct additional application submission for this job')

    class Meta:
        model = Activity
        fields = ['activity_type', 'direction', 'networking_type', 'outreach_stage', 'occurred_at', 'subject', 'company', 'job', 'completed_task', 'contacts', 'notes']
        widgets = {'completed_task': CompletedTaskSelect, 'occurred_at': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}), 'notes': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        available = Q(status=Task.Status.OPEN, completion_activity__isnull=True)
        if not self.instance._state.adding:
            available |= Q(pk=self.instance.completed_task_id)
            self.fields['completed_task'].disabled = True
        elif self.is_bound:
            # Permit a replay of the same successful submission, without completing twice.
            try:
                token = self.fields['submission_token'].clean(self.data.get('submission_token'))
            except forms.ValidationError:
                token = None
            if token:
                available |= Q(completion_activity__submission_token=token, completion_activity__created_by=self.user)
        self.fields['completed_task'].queryset = Task.objects.filter(workspace=self.instance.workspace).filter(available).select_related('job')
        self.fields['completed_task'].help_text = 'Optional. Choosing a company limits the tasks shown. Saving this activity completes the selected open task. The link is kept when editing.'
        self.fields['networking_type'].required = False
        self.fields['direction'].required = False
        self.fields['direction'].help_text = 'Use Inbound for a message sent to you. Direction does not change job status.'

    def clean_direction(self):
        return self.cleaned_data.get('direction') or self.instance.direction

    def clean_subject(self):
        return self.cleaned_data['subject'] or dict(Activity.Type.choices).get(self.cleaned_data.get('activity_type'), '')

    def clean(self):
        data = super().clean()
        task = data.get('completed_task')
        data['networking_type'] = data.get('networking_type') or (task.task_type if task else self.instance.networking_type)
        if self.instance._state.adding and task and hasattr(task, 'completion_activity'):
            # The view returns the original activity for this submission token.
            # Do not run a new one-to-one uniqueness check for that replay.
            data['completed_task'] = None
        if data.get('outreach_stage') in TOUCHES and not data.get('contacts') and not data.get('create_contact'):
            self.add_error('contacts', 'Choose at least one contact to track an outreach touch.')
        job = data.get('job')
        if job and data.get('activity_type') == Activity.Type.APPLICATION_SUBMITTED:
            # A resubmitted create token returns the already saved record.
            existing = Activity.objects.filter(workspace=self.instance.workspace, job=job, activity_type=Activity.Type.APPLICATION_SUBMITTED).exclude(pk=self.instance.pk)
            token = data.get('submission_token')
            if token:
                existing = existing.exclude(submission_token=token, created_by=self.user)
            if existing.exists() and not data.get('confirm_additional_submission'):
                self.add_error('confirm_additional_submission', 'An application activity already exists. Confirm only if this is a distinct submission.')
        return data


class ActivityCreateForm(ActivityForm):
    create_contact = forms.BooleanField(required=False, label='Create new contact')
