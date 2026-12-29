import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone
from core.relationships import validate_relationships
from core.choices import NetworkingType


class Task(models.Model):
    Type = NetworkingType

    class Priority(models.TextChoices):
        HIGH = 'high', 'High'
        MEDIUM = 'medium', 'Medium'
        LOW = 'low', 'Low'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'
        PAUSED = 'paused', 'Paused'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='tasks')
    title = models.CharField(max_length=255)
    task_type = models.CharField('networking type', max_length=20, choices=Type.choices, default=Type.GENERAL_NETWORKING)
    description = models.TextField(blank=True)
    due_date = models.DateField(null=True, blank=True, db_index=True)
    reminder_mode = models.CharField(max_length=10, default='default', choices=[
        ('default', 'Use assignee defaults'), ('off', 'Off'),
        ('custom', 'Custom days before due date'), ('at', 'Specific date and time')])
    reminder_days = models.PositiveSmallIntegerField(default=1, validators=[MaxValueValidator(365)])
    reminder_at = models.DateTimeField(null=True, blank=True)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    company = models.ForeignKey('companies.Company', null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks')
    job = models.ForeignKey('jobs.JobOpportunity', null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks')
    contacts = models.ManyToManyField('contacts.Contact', blank=True, related_name='tasks')
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='assigned_tasks')
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [models.F('due_date').asc(nulls_last=True), 'id']
        constraints = [models.CheckConstraint(
            condition=models.Q(status__in=['open', 'cancelled', 'paused'], completed_at__isnull=True) | models.Q(status='completed', completed_at__isnull=False),
            name='task_completion_consistent',
        )]

    def clean(self):
        super().clean()
        validate_relationships(self)
        if self.assigned_to_id and self.workspace_id and not self.assigned_to.memberships.filter(workspace_id=self.workspace_id).exists():
            raise ValidationError({'assigned_to': 'Choose a user in your workspace.'})

    def set_status(self, status):
        if status not in self.Status.values:
            raise ValidationError({'status': 'Choose a valid task status.'})
        now = timezone.now()
        with transaction.atomic():
            type(self).objects.filter(pk=self.pk, workspace_id=self.workspace_id).exclude(
                status=status
            ).update(status=status, completed_at=now if status == self.Status.COMPLETED else None,
                     updated_at=now)
        self.refresh_from_db()

    def set_completed(self, completed):
        self.set_status(self.Status.COMPLETED if completed else self.Status.OPEN)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('tasks:detail', args=[self.pk])
