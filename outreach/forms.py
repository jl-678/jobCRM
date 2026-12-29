from django import forms

from tasks.forms import TaskForm


class FollowUpForm(TaskForm):
    def __init__(self, *args, sequence, **kwargs):
        super().__init__(*args, **kwargs)
        # Reuse ordinary task controls, while preserving the sequence association.
        for field, value in [('job', sequence.job_id),
                             ('company', sequence.job.company_id if sequence.job_id else sequence.contact.company_id),
                             ('contacts', [sequence.contact_id])]:
            self.fields[field].disabled = True
            self.initial[field] = value


class SequenceStatusForm(forms.Form):
    status = forms.ChoiceField(label='Reason', choices=[('', 'Choose a reason…'),
        ('responded', 'They responded'), ('declined', 'They declined'),
        ('closed', 'The opportunity closed'), ('stopped', 'I am no longer pursuing this contact'),
        ('completed', 'Outreach is finished')],
                               widget=forms.Select(attrs={'class': 'form-select'}))
    note = forms.CharField(required=False, max_length=4000, widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}))
