from django import forms
from django.db.models import Q
from core.forms import WorkspaceModelForm
from companies.models import Company
from companies.queries import company_choices
from .saved_models import SavedJob
from .models import JobOpportunity


class SavedJobForm(WorkspaceModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'interest' in self.fields:
            self.fields['interest'].required = False

    def clean_interest(self):
        return self.cleaned_data.get('interest') or self.instance.interest

    class Meta:
        model = SavedJob
        fields = ['url', 'company_name', 'job_title', 'notes', 'interest']
        widgets = {'notes': forms.Textarea(attrs={'rows': 3})}
        labels = {'url': 'Job URL', 'job_title': 'Job title'}


class PromotionForm(SavedJobForm):
    outreach_plan = forms.ChoiceField(choices=JobOpportunity.OutreachPlan.choices, initial=JobOpportunity.OutreachPlan.NOT_SET, required=False)

    class Meta(SavedJobForm.Meta):
        fields = ['url', 'company_name', 'job_title', 'notes']

    company = forms.ModelChoiceField(queryset=Company.objects.none(), required=False, label='Use existing Company')
    create_company = forms.BooleanField(required=False, label='Create a new Company using the name above')
    existing_job = forms.ModelChoiceField(queryset=None, required=False, label='Link an existing matching Job')

    def __init__(self, *args, matches, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['company'].queryset = company_choices(self.instance.workspace)
        name = ' '.join((self.data.get('company_name', '') if self.is_bound else self.instance.company_name)[:255].split())
        query = Q(name__iexact=name)
        for word in name.split():
            query |= Q(name__icontains=word)
        self.suggested_companies = self.fields['company'].queryset.filter(query)[:10] if name else []
        self.fields['existing_job'].queryset = matches
        self.fields['existing_job'].help_text = 'Linking preserves the existing Job and its lifecycle status.'
        self.fields['company_name'].help_text = 'Required only when creating a Company. Existing Companies are listed below for confirmation.'

    def clean(self):
        data = super().clean()
        if data.get('existing_job'):
            return data
        if not data.get('job_title'):
            self.add_error('job_title', 'Enter a job title before creating a Job.')
        if bool(data.get('company')) == bool(data.get('create_company')):
            raise forms.ValidationError('Select an existing Company or confirm creating a new Company.')
        if data.get('create_company') and not ' '.join(data.get('company_name', '').split()):
            self.add_error('company_name', 'Enter a company name.')
        return data
