from datetime import time

from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models


def default_timezone():
    return settings.TIME_ZONE


class NotificationPreferences(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    email_enabled = models.BooleanField(default=False)
    email_address = models.EmailField(blank=True)
    pushover_enabled = models.BooleanField(default=False)
    pushover_user_key = models.CharField(max_length=64, blank=True)
    timezone = models.CharField(max_length=64, default=default_timezone)
    reminder_days = models.PositiveSmallIntegerField(default=1, validators=[MaxValueValidator(365)])
    reminder_time = models.TimeField(default=time(9))


class Delivery(models.Model):
    task = models.ForeignKey('tasks.Task', on_delete=models.CASCADE, related_name='notification_deliveries')
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    channel = models.CharField(max_length=10)
    scheduled_at = models.DateTimeField()
    status = models.CharField(max_length=12, default='pending')
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['task', 'recipient', 'channel', 'scheduled_at'], name='unique_task_delivery')]
        indexes = [models.Index(fields=['status', 'next_attempt_at'])]
