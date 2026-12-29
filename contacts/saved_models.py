"""People to consider before starting a CRM relationship workflow."""
import uuid
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.urls import reverse


def linkedin_key(value):
    if not value:
        return ''
    parts = urlsplit(value.strip())
    host = (parts.hostname or '').casefold().removeprefix('www.')
    return host + parts.path.rstrip('/').casefold()


class SavedContact(models.Model):
    class Status(models.TextChoices):
        EXPLORING = 'exploring', 'Exploring'
        CONVERTED = 'converted', 'Converted'
        DISMISSED = 'dismissed', 'Dismissed'

    class Interest(models.TextChoices):
        HIGH = 'high', 'High'
        MEDIUM = 'medium', 'Medium'
        LOW = 'low', 'Low'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='saved_contacts')
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150, blank=True)
    company_name = models.CharField(max_length=255, blank=True)
    job_title = models.CharField(max_length=255, blank=True)
    email = models.EmailField(blank=True)
    linkedin_url = models.URLField(blank=True, validators=[URLValidator(schemes=['http', 'https'])])
    email_key = models.CharField(max_length=254, blank=True, editable=False)
    linkedin_key = models.CharField(max_length=255, blank=True, editable=False)
    interest = models.CharField(max_length=6, choices=Interest.choices, default=Interest.MEDIUM)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.EXPLORING, db_index=True)
    converted_contact = models.ForeignKey('contacts.Contact', null=True, blank=True, on_delete=models.SET_NULL, related_name='saved_sources')
    converted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', 'id']
        constraints = [
            models.UniqueConstraint(fields=['workspace', 'email_key'], condition=~models.Q(email_key=''), name='unique_saved_contact_email'),
            models.UniqueConstraint(fields=['workspace', 'linkedin_key'], condition=~models.Q(linkedin_key=''), name='unique_saved_contact_linkedin'),
            models.CheckConstraint(condition=models.Q(status__in=['exploring', 'converted', 'dismissed']), name='saved_contact_valid_status'),
        ]

    def clean(self):
        super().clean()
        if not self.first_name.strip():
            raise ValidationError({'first_name': 'Enter a first name.'})
        if self.converted_contact_id and self.converted_contact.workspace_id != self.workspace_id:
            raise ValidationError({'converted_contact': 'Select a contact in your workspace.'})

    def prepare_keys(self):
        for name in ('first_name', 'last_name', 'company_name', 'job_title', 'email', 'linkedin_url'):
            setattr(self, name, getattr(self, name).strip())
        self.email_key = self.email.casefold()
        self.linkedin_key = linkedin_key(self.linkedin_url)

    def save(self, *args, **kwargs):
        self.prepare_keys()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.first_name} {self.last_name}'.strip()

    def get_absolute_url(self):
        return reverse('exploring_contacts:detail', args=[self.pk])
