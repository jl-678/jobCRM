"""Saved opportunities stay outside the CRM workflow until explicitly promoted."""
import uuid
from urllib.parse import urlsplit, urlunsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.urls import reverse


def normalized_url(url):
    """Conservative identity: preserve path case and all query parameters."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or '').lower()
    if ':' in host:
        host = f'[{host}]'
    port = parts.port
    if port and (parts.scheme.lower(), port) not in {('http', 80), ('https', 443)}:
        host += f':{port}'
    # Preserve userinfo rather than conflating authenticated and public URLs.
    if '@' in parts.netloc:
        host = parts.netloc.rsplit('@', 1)[0] + '@' + host
    return urlunsplit((parts.scheme.lower(), host, parts.path or '/', parts.query, ''))


class SavedJob(models.Model):
    class Status(models.TextChoices):
        EXPLORING = 'exploring', 'Exploring'
        PROMOTED = 'promoted', 'Promoted'
        DISMISSED = 'dismissed', 'Dismissed'

    class Interest(models.TextChoices):
        HIGH = 'high', 'High'
        MEDIUM = 'medium', 'Medium'
        LOW = 'low', 'Low'

    interest = models.CharField(max_length=6, choices=Interest.choices, default=Interest.MEDIUM)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='saved_jobs')
    url = models.URLField(validators=[URLValidator(schemes=['http', 'https'])])
    url_key = models.CharField(max_length=512, editable=False)
    company_name = models.CharField(max_length=255, blank=True)
    job_title = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.EXPLORING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    promoted_job = models.ForeignKey('jobs.JobOpportunity', null=True, blank=True, on_delete=models.SET_NULL, related_name='saved_sources')
    promoted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', 'id']
        constraints = [models.UniqueConstraint(fields=['workspace', 'url_key'], name='unique_saved_url_in_workspace')]

    def clean(self):
        super().clean()
        if self.promoted_job_id and self.workspace_id and self.promoted_job.workspace_id != self.workspace_id:
            raise ValidationError({'promoted_job': 'Select a Job in your workspace.'})

    def save(self, *args, **kwargs):
        self.url_key = normalized_url(self.url)
        return super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('exploring:detail', args=[self.pk])
