import uuid
from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Prefetch
from .forms import WorkspaceModelForm
from companies.queries import company_choices
from contacts.models import Contact
from jobs.models import JobOpportunity


class ContactCheckboxSelectMultiple(forms.CheckboxSelectMultiple):
    def create_option(self, name, value, label, selected, index, **kwargs):
        option = super().create_option(name, value, label, selected, index, **kwargs)
        if hasattr(value, 'instance'):
            contact = value.instance
            jobs = contact.relationship_jobs
            companies = {str(job.company_id) for job in jobs if job.company_id}
            if contact.company_id:
                companies.add(str(contact.company_id))
            option['attrs']['data-companies'] = ' '.join(sorted(companies))
            option['attrs']['data-jobs'] = ' '.join(str(job.pk) for job in jobs)
        return option


class RelationshipForm(WorkspaceModelForm):
    contacts = forms.ModelMultipleChoiceField(
        queryset=Contact.objects.none(), required=False,
        widget=ContactCheckboxSelectMultiple,
        help_text='Optional. Check contacts to link them; uncheck to remove them.',
    )
    submission_token = forms.UUIDField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['submission_token'].initial = self.instance.submission_token
        self.fields['company'].queryset = company_choices(self.instance.workspace)
        self.fields['job'].queryset = JobOpportunity.objects.filter(workspace=self.instance.workspace)
        self.fields['job'].help_text = 'Choosing a company limits the jobs shown. Leave blank for a company-only record.'
        self.fields['contacts'].queryset = Contact.objects.filter(
            workspace=self.instance.workspace,
        ).order_by('first_name', 'last_name', 'id').prefetch_related(Prefetch(
            'jobs', queryset=JobOpportunity.objects.filter(workspace=self.instance.workspace).only('id', 'company_id'),
            to_attr='relationship_jobs',
        ))
        self.fields['contacts'].widget.attrs['class'] = 'form-check-input'
        if 'assigned_to' in self.fields:
            self.fields['assigned_to'].queryset = get_user_model().objects.filter(memberships__workspace=self.instance.workspace, is_active=True)
            self.fields['assigned_to'].required = False
            self.fields['assigned_to'].initial = user.pk

    def clean_submission_token(self):
        return self.cleaned_data.get('submission_token') or uuid.uuid4()
