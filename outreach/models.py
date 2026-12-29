from functools import cached_property
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse

from .choices import Stage, TOUCHES, TERMINAL_JOBS


class OutreachSequence(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        RESPONDED = 'responded', 'Responded — cold outreach paused'
        DECLINED = 'declined', 'Declined'
        CLOSED = 'closed', 'Opportunity closed'
        STOPPED = 'stopped', 'No longer pursuing'
        COMPLETED = 'completed', 'Outreach completed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='outreach_sequences')
    contact = models.ForeignKey('contacts.Contact', on_delete=models.CASCADE, related_name='outreach_sequences')
    job = models.ForeignKey('jobs.JobOpportunity', null=True, blank=True, on_delete=models.CASCADE, related_name='outreach_sequences')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    status_note = models.TextField(blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', 'id']
        constraints = [
            models.UniqueConstraint(fields=['workspace', 'contact', 'job'], condition=models.Q(job__isnull=False), name='unique_job_outreach'),
            models.UniqueConstraint(fields=['workspace', 'contact'], condition=models.Q(job__isnull=True), name='unique_contact_outreach'),
            models.CheckConstraint(condition=models.Q(status__in=['active', 'responded', 'declined', 'closed', 'stopped', 'completed']), name='outreach_valid_status'),
        ]

    def clean(self):
        super().clean()
        for field in ('contact', 'job'):
            related = getattr(self, field)
            if related and related.workspace_id != self.workspace_id:
                raise ValidationError({field: 'Choose a record in your workspace.'})

    @cached_property
    def touches(self):
        from activities.models import Activity
        return list(Activity.objects.filter(workspace_id=self.workspace_id, contacts=self.contact_id,
                                            job_id=self.job_id, outreach_stage__in=TOUCHES).exclude(direction='inbound').order_by('-occurred_at', 'id'))

    @property
    def stages(self):
        return {activity.outreach_stage for activity in self.touches}

    @property
    def effective_status(self):
        if self.status != self.Status.ACTIVE:
            return self.status
        if self.job_id and self.job.status in TERMINAL_JOBS:
            return self.Status.CLOSED
        if len(self.touches) >= 3 or Stage.TOUCH_3 in self.stages:
            return self.Status.COMPLETED
        if self.job_id and self.job.status == 'on_hold':
            return 'paused'
        return self.Status.ACTIVE

    @property
    def status_label(self):
        if self.effective_status == 'paused':
            return 'Paused — opportunity on hold'
        return self.Status(self.effective_status).label

    @property
    def is_ended(self):
        return self.effective_status in (
            self.Status.DECLINED, self.Status.CLOSED, self.Status.STOPPED, self.Status.COMPLETED,
        )

    @property
    def next_stage(self):
        if self.effective_status != self.Status.ACTIVE:
            return None
        if Stage.TOUCH_2 in self.stages:
            return Stage.TOUCH_3
        if Stage.TOUCH_1 in self.stages:
            return Stage.TOUCH_2
        return None

    def get_absolute_url(self):
        return reverse('outreach:detail', args=[self.pk])

    def __str__(self):
        return f'{self.contact} · {self.job or "Contact-only outreach"}'


class OutreachFollowUp(models.Model):
    sequence = models.ForeignKey(OutreachSequence, on_delete=models.CASCADE, related_name='follow_ups')
    stage = models.CharField(max_length=10, choices=[(Stage.TOUCH_2, Stage.TOUCH_2.label), (Stage.TOUCH_3, Stage.TOUCH_3.label)])
    task = models.OneToOneField('tasks.Task', on_delete=models.CASCADE, related_name='outreach_follow_up')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['sequence', 'stage'], name='unique_outreach_followup'),
            models.CheckConstraint(condition=models.Q(stage__in=['touch_2', 'touch_3']), name='outreach_followup_stage'),
        ]

    @property
    def is_paused(self):
        predecessor = Stage.TOUCH_1 if self.stage == Stage.TOUCH_2 else Stage.TOUCH_2
        return (self.sequence.effective_status != OutreachSequence.Status.ACTIVE
                or self.stage in self.sequence.stages or predecessor not in self.sequence.stages)

    def clean(self):
        super().clean()
        if self.task.workspace_id != self.sequence.workspace_id:
            raise ValidationError('Task and sequence must belong to the same workspace.')
