from django import forms
from django.utils import timezone
from core.relationship_forms import RelationshipForm
from .models import Task


class TaskForm(RelationshipForm):
    original_status = forms.ChoiceField(choices=Task.Status.choices, required=False, widget=forms.HiddenInput)
    reminder_mode = forms.ChoiceField(choices=Task._meta.get_field('reminder_mode').choices, required=False)
    reminder_days = forms.IntegerField(min_value=0, max_value=365, required=False, initial=1)
    reminder_at = forms.DateTimeField(required=False, widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
                                      help_text='Uses the app timezone shown below, not your notification timezone.')

    class Meta:
        model = Task
        fields = ['title', 'task_type', 'status', 'due_date', 'priority', 'company', 'job', 'contacts', 'assigned_to', 'reminder_mode', 'reminder_days', 'reminder_at', 'description']
        widgets = {'due_date': forms.DateInput(attrs={'type': 'date'}), 'description': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        follow_up = getattr(self.instance, 'outreach_follow_up', None) if self.instance.pk and not self.instance._state.adding else None
        if follow_up:
            sequence = follow_up.sequence
            for name, value in [('job', sequence.job_id),
                                ('company', sequence.job.company_id if sequence.job_id else sequence.contact.company_id),
                                ('contacts', [sequence.contact_id])]:
                self.fields[name].disabled = True
                self.initial[name] = value
                self.fields[name].help_text = 'Linked to the outreach sequence. Dates, assignee, and notes remain editable.'
        self.initial['original_status'] = self.instance.status
        self.fields['status'].required = False
        self.fields['task_type'].required = False
        self.fields["priority"].required = False
        self.fields['reminder_at'].help_text = f"Uses app timezone: {timezone.get_current_timezone_name()}."
        self.fields['reminder_days'].help_text = 'Used only for custom days; 0 means the due date.'

    def clean(self):
        data = super().clean()
        data['task_type'] = data.get('task_type') or self.initial.get('task_type') or self.instance.task_type
        self.status_changed = bool(data.get('status') and data['status'] != (data.get('original_status') or self.instance.status))
        data['status'] = data.get('status') if self.status_changed else self.instance.status
        self.instance.completed_at = (self.instance.completed_at or timezone.now()) if data['status'] == Task.Status.COMPLETED else None
        data['reminder_mode'] = data.get('reminder_mode') or 'default'
        data['reminder_days'] = data.get('reminder_days') if data.get('reminder_days') is not None else 1
        if data['reminder_mode'] == 'custom' and not data.get('due_date'):
            self.add_error('due_date', 'Choose a due date for a relative reminder.')
        if data['reminder_mode'] == 'at' and not data.get('reminder_at'):
            self.add_error('reminder_at', 'Choose a reminder date and time.')
        data['priority'] = data.get('priority') or Task.Priority.MEDIUM
        data['assigned_to'] = data.get('assigned_to') or self.user
        return data
