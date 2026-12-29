from django import forms
from django.db.models import Q
from core.forms import WorkspaceModelForm
from jobs.models import JobOpportunity
from tasks.models import Task
from .models import OutboundEmail


class DraftForm(WorkspaceModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    creation_token = forms.CharField(required=False, widget=forms.HiddenInput)
    body = forms.CharField(required=False, strip=False, widget=forms.Textarea(attrs={'rows': 16}), label='Message body')

    class Meta:
        model = OutboundEmail
        fields = ['recipient', 'subject', 'job', 'outreach_stage', 'completed_task', 'body']
        labels = {'recipient': 'To', 'job': 'Associated opportunity', 'completed_task': 'Completes task'}

    def __init__(self, *args, contact, complete=False, **kwargs):
        self.complete = complete
        super().__init__(*args, **kwargs)
        self.fields['job'].queryset = JobOpportunity.objects.filter(workspace=self.instance.workspace, contacts=contact).distinct()
        self.fields['job'].help_text = 'Optional. Only opportunities explicitly linked to this contact are shown.'
        available_tasks = Q(status__in=[Task.Status.OPEN, Task.Status.PAUSED], completion_activity__isnull=True)
        if self.instance.completed_task_id:
            available_tasks |= Q(pk=self.instance.completed_task_id)
        self.fields['completed_task'].queryset = Task.objects.filter(workspace=self.instance.workspace).filter(available_tasks).select_related('job')
        self.fields['completed_task'].help_text = 'Optional. When this email is sent, the selected task is marked completed and linked to the logged activity.'
        self.fields['recipient'].help_text = 'Changing To does not change the contact record.'

    def clean(self):
        data = super().clean()
        data['body'] = data.get('body', '').replace('\r\n', '\n').replace('\r', '\n')
        if '\n' in data.get('subject', '') or '\r' in data.get('subject', ''):
            self.add_error('subject', 'Email subjects must be a single line.')
        if self.complete:
            for field in ('recipient', 'subject', 'body'):
                if not data.get(field, '').strip() and field not in self.errors:
                    self.add_error(field, 'Complete this field before previewing or sending.')
        return data


class TestEmailForm(forms.Form):
    recipient = forms.EmailField(label='Test recipient', widget=forms.EmailInput(attrs={'class': 'form-control'}))
    creation_token = forms.CharField(widget=forms.HiddenInput)


class ResolutionForm(forms.Form):
    outcome = forms.ChoiceField(choices=[('accepted', 'Provider confirmed acceptance'), ('failed', 'Provider confirmed no acceptance')], widget=forms.Select(attrs={'class': 'form-select'}))
    note = forms.CharField(label='Investigation evidence', max_length=4000, widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}), help_text='Record how you verified the outcome. Do not guess or paste credentials.')
