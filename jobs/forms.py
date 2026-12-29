from django import forms
from django.utils import timezone
from core.forms import WorkspaceModelForm
from companies.queries import company_choices
from contacts.models import Contact
from .models import JobOpportunity, JobContact, JobDocument
from .validators import validate_document


class JobNetworkingForm(WorkspaceModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['networking_status'].required = False
        self.fields['outreach_plan'].required = False

    def clean_outreach_plan(self):
        return self.cleaned_data.get('outreach_plan') or self.instance.outreach_plan

    def clean_networking_status(self):
        # Preserve the value for submissions from forms opened before this field existed.
        return self.cleaned_data.get('networking_status') or self.instance.networking_status


class JobForm(JobNetworkingForm):
    record_application = forms.BooleanField(required=False, label="When Applied, open a form to log Application Submitted")

    class Meta:
        model = JobOpportunity
        fields = ['title', 'company', 'job_url', 'location', 'remote_type', 'status', 'interest', 'outreach_plan', 'networking_status', 'salary_min', 'salary_max', 'currency', 'date_discovered', 'date_applied', 'job_description', 'notes']
        widgets = {name: forms.DateInput(attrs={'type': 'date'}) for name in ['date_discovered', 'date_applied']}
        widgets.update({name: forms.Textarea(attrs={'rows': 4}) for name in ['job_description', 'notes']})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['company'].queryset = company_choices(self.instance.workspace)
        for name in ['status', 'interest', 'currency', 'date_discovered']:
            self.fields[name].required = False

    def clean(self):
        data = super().clean()
        for name, default in [('status', 'identified'), ('interest', 'medium'), ('currency', 'USD'), ('date_discovered', timezone.localdate())]:
            if not data.get(name):
                data[name] = default
        return data


class JobCreateForm(JobForm):
    create_company = forms.BooleanField(required=False, label="Create new company")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound and self['create_company'].value():
            self.fields['company'].disabled = True
            self.initial['company'] = None


class QuickJobForm(WorkspaceModelForm):
    class Meta:
        model = JobOpportunity
        fields = ['title', 'job_url', 'location']


class JobStatusForm(JobNetworkingForm):
    record_application = forms.BooleanField(required=False, label="When Applied, log Application Submitted")

    class Meta:
        model = JobOpportunity
        fields = ['status', 'interest', 'outreach_plan', 'networking_status']


class JobContactForm(forms.ModelForm):
    class Meta:
        model = JobContact
        fields = ['contact', 'role', 'notes']
        labels = {'role': 'Role in this opportunity'}
        help_texts = {'role': 'How this contact is involved in this job opportunity (for example, recruiter or interviewer).'}
        widgets = {'notes': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, job, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.job = job
        self.fields['contact'].queryset = Contact.objects.filter(workspace=job.workspace).order_by('first_name', 'last_name', 'id')
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'


class DocumentForm(forms.ModelForm):
    class Meta:
        model = JobDocument
        fields = ['document_type', 'file']

    def clean_file(self):
        upload = self.cleaned_data['file']
        validate_document(upload)
        return upload


class DocumentCategoryForm(forms.ModelForm):
    class Meta:
        model = JobDocument
        fields = ['document_type']
        labels = {'document_type': 'Category'}
        widgets = {'document_type': forms.Select(attrs={'class': 'form-select'})}


class DocumentUploadRowForm(forms.Form):
    file = forms.FileField(
        label='File', validators=[validate_document],
        widget=forms.FileInput(attrs={'accept': '.pdf,.docx,.txt', 'class': 'form-control'}),
    )
    document_type = forms.ChoiceField(
        label='Category', choices=JobDocument.DocumentType.choices,
        initial=JobDocument.DocumentType.OTHER,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )


DocumentUploadFormSet = forms.formset_factory(
    DocumentUploadRowForm, extra=2, max_num=100, validate_max=True,
)


class MultipleDocumentInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleDocumentField(forms.FileField):
    widget = MultipleDocumentInput(attrs={
        'accept': '.pdf,.docx,.txt', 'class': 'form-control',
        'aria-describedby': 'document-selection-help',
    })

    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else [data]
        if not files:
            files = [None]
        cleaned, errors = [], []
        for item in files:
            try:
                upload = super().clean(item, initial)
                validate_document(upload)
                cleaned.append(upload)
            except forms.ValidationError as error:
                name = getattr(item, 'name', 'File')
                errors.extend(f'{name}: {message}' for message in error.messages)
        if errors:
            raise forms.ValidationError(errors)
        return cleaned


class DocumentBatchForm(forms.Form):
    file = MultipleDocumentField(label='Documents')
    document_type = forms.MultipleChoiceField(choices=JobDocument.DocumentType.choices, required=False)
    default_document_type = forms.ChoiceField(
        choices=JobDocument.DocumentType.choices, required=False,
        initial=JobDocument.DocumentType.OTHER, label='Category for all selected files',
        widget=forms.Select(attrs={'id': 'single-type', 'class': 'form-select'}),
    )

    def clean(self):
        data = super().clean()
        if 'file' in data and 'document_type' in data:
            if not data['document_type'] and data.get('default_document_type'):
                data['document_type'] = [data['default_document_type']] * len(data['file'])
            if len(data['file']) != len(data['document_type']):
                raise forms.ValidationError('Choose a category for each selected file.')
        return data
