import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from outreach.choices import Stage


class OutboundEmail(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        SENDING = 'sending', 'Sending'
        ACCEPTED = 'accepted', 'Accepted'
        FAILED = 'failed', 'Failed'
        UNKNOWN = 'unknown', 'Unknown'

    class Purpose(models.TextChoices):
        OUTREACH = 'outreach', 'Outreach'
        TEST = 'test', 'Test'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='outbound_emails')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_emails')
    attempted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='attempted_emails')
    contact = models.ForeignKey('contacts.Contact', null=True, blank=True, on_delete=models.SET_NULL, related_name='outbound_emails')
    job = models.ForeignKey('jobs.JobOpportunity', null=True, blank=True, on_delete=models.SET_NULL, related_name='outbound_emails')
    company = models.ForeignKey('companies.Company', null=True, blank=True, on_delete=models.SET_NULL, related_name='outbound_emails')
    activity = models.OneToOneField('activities.Activity', null=True, blank=True, on_delete=models.SET_NULL, related_name='outbound_email')
    completed_task = models.ForeignKey('tasks.Task', null=True, blank=True, on_delete=models.SET_NULL, related_name='outbound_emails', verbose_name='completes task')
    purpose = models.CharField(max_length=10, choices=Purpose.choices, default=Purpose.OUTREACH)
    outreach_stage = models.CharField('cold outreach stage', max_length=10, choices=Stage.choices, blank=True, default='')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    revision = models.PositiveIntegerField(default=0)
    from_email = models.CharField(max_length=320, blank=True)
    recipient = models.EmailField(blank=True)
    reply_to = models.EmailField(blank=True)
    subject = models.CharField(max_length=255, blank=True)
    body = models.TextField(blank=True)
    signature = models.TextField(blank=True)
    backend = models.CharField(max_length=255, blank=True)
    message_id = models.CharField(max_length=255, null=True, blank=True, unique=True, editable=False)
    attempted_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=255, blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='resolved_emails')
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', 'id']
        permissions = [('send_email', 'Can send outbound email using the configured sender')]
        indexes = [models.Index(fields=['workspace', 'status'], name='email_workspace_status')]
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=['draft', 'sending', 'accepted', 'failed', 'unknown']), name='email_valid_status'),
            models.CheckConstraint(condition=models.Q(purpose__in=['outreach', 'test']), name='email_valid_purpose'),
            models.CheckConstraint(condition=models.Q(status='accepted', accepted_at__isnull=False) | (~models.Q(status='accepted') & models.Q(accepted_at__isnull=True)), name='email_acceptance_consistent'),
            models.CheckConstraint(condition=models.Q(activity__isnull=True) | models.Q(status='accepted', purpose='outreach'), name='email_activity_only_accepted'),
        ]

    def clean(self):
        super().clean()
        errors = {}
        for field in ('contact', 'job', 'company', 'activity', 'completed_task'):
            related = getattr(self, field)
            if related and related.workspace_id != self.workspace_id:
                errors[field] = 'Select a record in your workspace.'
        if self.purpose == self.Purpose.TEST and self.completed_task_id:
            errors['completed_task'] = 'Test emails cannot complete a task.'
        for field in ('created_by', 'attempted_by', 'resolved_by'):
            user = getattr(self, field) if getattr(self, f'{field}_id') else None
            if user and not user.memberships.filter(workspace_id=self.workspace_id).exists():
                errors[field] = 'Choose a user in your workspace.'
        if errors:
            raise ValidationError(errors)

    @property
    def rendered_body(self):
        signature = self.signature.strip('\r\n')
        if not signature or self.body.rstrip().endswith(signature.rstrip()):
            return self.body
        separator = '' if self.body.endswith('\n\n') else '\n' if self.body.endswith('\n') else '\n\n'
        return self.body + separator + signature

    @property
    def is_simulated(self):
        return bool(self.backend and self.backend != 'django.core.mail.backends.smtp.EmailBackend')

    def __str__(self):
        return self.subject or '(Untitled draft)'

    def get_absolute_url(self):
        return reverse('outbound_email:detail', args=[self.pk])
