from django import forms
from core.forms import WorkspaceModelForm
from .models import Company


class CompanyForm(WorkspaceModelForm):
    class Meta:
        model = Company
        fields = ["name", "website", "industry", "notes"]


class CompanyCreateForm(CompanyForm):
    add_job = forms.BooleanField(required=False, label="Also add a job")


class QuickCompanyForm(CompanyForm):
    class Meta(CompanyForm.Meta):
        fields = ["name", "website"]
