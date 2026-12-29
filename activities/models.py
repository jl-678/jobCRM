import uuid
from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone
from core.relationships import validate_relationships
from core.choices import NetworkingType
from django.core.exceptions import ValidationError
from outreach.choices import Stage


class Activity(models.Model):
    class Direction(models.TextChoices):
        OUTBOUND = 'outbound', 'Outbound'
        INBOUND = 'inbound', 'Inbound'
        UNKNOWN = 'unknown', 'Unknown'

    class Type(models.TextChoices):
        EMAIL = 'email', 'Email'
        LINKEDIN_MESSAGE = 'linkedin_message', 'LinkedIn Message'
        PHONE_CALL = 'phone_call', 'Phone Call'
        TEXT = 'text', 'Text'
        MEETING = 'meeting', 'Meeting'
        INTRODUCTION = 'introduction', 'Introduction'
        APPLICATION_SUBMITTED = 'application_submitted', 'Application Submitted'
        PRE_SCREEN = 'pre_screen', 'Pre-screen'
        INTERVIEW = 'interview', 'Interview'
        NOTE = 'note', 'Note'
        OTHER = 'other', 'Other'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='activities')
    activity_type = models.CharField(max_length=30, choices=Type.choices, default=Type.NOTE)
    direction = models.CharField(max_length=8, choices=Direction.choices, default=Direction.OUTBOUND, db_index=True)
    networking_type = models.CharField(max_length=20, choices=NetworkingType.choices, default=NetworkingType.GENERAL_NETWORKING)
    completed_task = models.OneToOneField('tasks.Task', null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name='completion_activity', verbose_name='completes task')
    outreach_stage = models.CharField('cold outreach stage', max_length=10, choices=Stage.choices, blank=True, default='')
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    subject = models.CharField(max_length=255)
    notes = models.TextField(blank=True)
    company = models.ForeignKey('companies.Company', null=True, blank=True, on_delete=models.SET_NULL, related_name='activities')
    job = models.ForeignKey('jobs.JobOpportunity', null=True, blank=True, on_delete=models.SET_NULL, related_name='activities')
    contacts = models.ManyToManyField('contacts.Contact', blank=True, related_name='activities')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_activities')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-occurred_at', 'id']

    def clean(self):
        super().clean()
        validate_relationships(self)
        if self.completed_task_id and self.completed_task.workspace_id != self.workspace_id:
            raise ValidationError({'completed_task': 'Choose a task in your workspace.'})

    def __str__(self):
        return self.subject

    def get_absolute_url(self):
        return reverse('activities:detail', args=[self.pk])
