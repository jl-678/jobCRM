from django import forms

from companies.queries import company_choices
from core.forms import WorkspaceModelForm
from .models import Contact
from .saved_models import SavedContact
from .saved_services import matching_contacts, scoped_contacts


class SavedContactForm(WorkspaceModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'interest' in self.fields:
            self.fields['interest'].required = False

    def clean_interest(self):
        return self.cleaned_data.get('interest') or self.instance.interest

    class Meta:
        model = SavedContact
        fields = ['first_name', 'last_name', 'company_name', 'job_title', 'email', 'linkedin_url', 'interest', 'notes']
        labels = {'company_name': 'Company (optional)', 'notes': 'Why reconnect / notes'}
        widgets = {'notes': forms.Textarea(attrs={'rows': 4})}


class ConversionForm(SavedContactForm):
    existing_contact = forms.ModelChoiceField(queryset=Contact.objects.none(), required=False,
        label='Use an existing contact', help_text='Links this saved entry while preserving the existing contact and history.')
    company = forms.ModelChoiceField(queryset=None, required=False, label='Use an existing company')
    create_company = forms.BooleanField(required=False, label='Create a company using the company name above')
    relationship_type = forms.ChoiceField(required=False, choices=[('', 'Unspecified'), *Contact.RelationshipType.choices])
    phone = forms.CharField(required=False, max_length=50)

    class Meta(SavedContactForm.Meta):
        fields = ['first_name', 'last_name', 'company_name', 'job_title', 'email', 'linkedin_url', 'notes']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        workspace = self.instance.workspace
        self.fields['first_name'].required = False
        self.fields['existing_contact'].queryset = scoped_contacts(workspace).order_by('first_name', 'last_name', 'id')
        self.fields['company'].queryset = company_choices(workspace)
        data = self.data if self.is_bound else {name: getattr(self.instance, name) for name in SavedContactForm.Meta.fields}
        self.suggested_contacts = matching_contacts(workspace, data)
        name = data.get('company_name', '').strip()
        self.suggested_companies = company_choices(workspace).filter(name__iexact=name) if name else []

    def clean(self):
        data = super().clean()
        if data.get('existing_contact'):
            # Model validation still needs a name; the reviewed fields are unused when linking.
            data['first_name'] = data.get('first_name') or self.instance.first_name
            return data
        if not data.get('first_name', '').strip():
            self.add_error('first_name', 'Enter a first name before creating a contact.')
        if data.get('company') and data.get('create_company'):
            raise forms.ValidationError('Choose an existing company or create a new one.')
        if data.get('create_company') and not data.get('company_name', '').strip():
            self.add_error('company_name', 'Enter a company name.')
        return data
