from django import forms

from core.forms import WorkspaceModelForm
from companies.queries import company_choices
from jobs.models import JobContact, JobOpportunity
from .models import Contact


class ContactForm(WorkspaceModelForm):
    class Meta:
        model = Contact
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}
        fields = ["first_name", "last_name", "company", "job_title", "email", "phone", "linkedin_url", "relationship_type", "notes"]

    def __init__(self, *args, workspace, **kwargs):
        super().__init__(*args, workspace=workspace, **kwargs)
        self.fields["company"].queryset = company_choices(workspace)


class QuickContactForm(WorkspaceModelForm):
    class Meta:
        model = Contact
        fields = ['first_name', 'last_name', 'email', 'job_title']


class JobSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, **kwargs):
        option = super().create_option(name, value, label, selected, index, **kwargs)
        if hasattr(value, 'instance'):
            option['attrs']['data-company'] = str(value.instance.company_id or '')
        return option


class ContactCreateForm(ContactForm):
    create_company = forms.BooleanField(required=False, label='Create new company')
    job = forms.ModelChoiceField(
        queryset=JobOpportunity.objects.none(), required=False, widget=JobSelect,
        help_text='Optional. Leave blank for networking. Choosing a company limits the jobs shown.',
    )

    class Meta(ContactForm.Meta):
        fields = [*ContactForm.Meta.fields[:3], 'job', *ContactForm.Meta.fields[3:]]

    def __init__(self, *args, workspace, **kwargs):
        super().__init__(*args, workspace=workspace, **kwargs)
        self.fields['job'].queryset = JobOpportunity.objects.filter(
            workspace=workspace,
        ).order_by('title', 'id')
        if self.is_bound and self['create_company'].value():
            for name in ('company', 'job'):
                self.fields[name].disabled = True
                self.initial[name] = None

    def clean(self):
        data = super().clean()
        company, job = data.get('company'), data.get('job')
        if company and job and job.company_id != company.pk:
            self.add_error('job', 'Select a job at the chosen company, or leave job blank.')
        return data

    def _save_m2m(self):
        super()._save_m2m()
        if self.cleaned_data.get('job'):
            JobContact.objects.get_or_create(job=self.cleaned_data['job'], contact=self.instance)
