import uuid
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.urls import reverse


class Contact(models.Model):
    class RelationshipType(models.TextChoices):
        FORMER_COLLEAGUE = "former_colleague", "Former Colleague"
        RECRUITER = "recruiter", "Recruiter"
        HIRING_MANAGER = "hiring_manager", "Hiring Manager"
        PROFESSIONAL_CONTACT = "professional_contact", "Professional Contact"
        PERSONAL_CONTACT = "personal_contact", "Personal Contact"
        REFERRAL = "referral", "Referral"
        COLD_OUTREACH = "cold_outreach", "Cold outreach"
        OTHER = "other", "Other"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE, related_name="contacts")
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150, blank=True)
    company = models.ForeignKey("companies.Company", on_delete=models.SET_NULL, null=True, blank=True, related_name="contacts")
    job_title = models.CharField(max_length=255, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    linkedin_url = models.URLField(blank=True, validators=[URLValidator(schemes=["http", "https"])])
    relationship_type = models.CharField(max_length=30, choices=RelationshipType.choices, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "id"]

    def clean(self):
        super().clean()
        if self.company_id and self.workspace_id and self.company.workspace_id != self.workspace_id:
            raise ValidationError({"company": "Select a company in your workspace."})

    def __str__(self):
        return f"{self.first_name} {self.last_name}".strip()

    def get_absolute_url(self):
        return reverse("contacts:detail", args=[self.pk])


# Register the holding-area model with Django without mixing its workflow into Contact.
from .saved_models import SavedContact  # noqa: E402,F401
