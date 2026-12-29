"""Reconcile reminders from current task state; never hold a transaction over network I/O."""
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.db.models import F
from django.utils import timezone

from tasks.models import Task
from .channels import DeliveryError, send
from .models import Delivery, NotificationPreferences


def schedule(task, preferences):
    from outreach.services import task_outreach_paused
    if task_outreach_paused(task):
        return None
    if task.reminder_mode == 'off' or task.status != Task.Status.OPEN:
        return None
    if task.reminder_mode == 'at':
        return task.reminder_at
    if not task.due_date:
        return None
    days = task.reminder_days if task.reminder_mode == 'custom' else preferences.reminder_days
    local = datetime.combine(task.due_date - timedelta(days=days), preferences.reminder_time,
                             tzinfo=ZoneInfo(preferences.timezone))
    # UTC round-trip normalizes nonexistent local times during the spring DST transition.
    return local.astimezone(dt_timezone.utc)


def reconcile(now):
    for task in Task.objects.select_related('assigned_to', 'outreach_follow_up__sequence__job').iterator():
        preferences = NotificationPreferences.objects.filter(user=task.assigned_to).first()
        active = task.assigned_to.is_active and task.assigned_to.memberships.filter(workspace=task.workspace_id).exists()
        when = schedule(task, preferences) if preferences and active else None
        channels = []
        if when:
            if preferences.email_enabled:
                channels.append('email')
            if preferences.pushover_enabled:
                channels.append('pushover')
        pending = task.notification_deliveries.filter(status__in=['pending', 'sending'])
        if when and channels:
            pending.exclude(recipient=task.assigned_to, scheduled_at=when, channel__in=channels).update(status='cancelled')
            for channel in channels:
                delivery, created = Delivery.objects.get_or_create(
                    task=task, recipient=task.assigned_to, channel=channel, scheduled_at=when,
                    defaults={'next_attempt_at': when})
                if delivery.status == 'cancelled':
                    Delivery.objects.filter(pk=delivery.pk, status='cancelled').update(status='pending', next_attempt_at=when)
        else:
            pending.update(status='cancelled')


def run_once(now=None):
    now = now or timezone.now()
    reconcile(now)
    # Recover an interrupted attempt after its lease expires. Providers cannot guarantee exactly-once delivery.
    Delivery.objects.filter(status='sending', next_attempt_at__lte=now).update(status='pending')
    deliveries = Delivery.objects.filter(status='pending', next_attempt_at__lte=now).select_related('task', 'recipient')
    for delivery in deliveries.iterator():
        if delivery.scheduled_at < now - timedelta(hours=24):
            Delivery.objects.filter(pk=delivery.pk, status='pending').update(status='missed', error='Outside the 24-hour catch-up window.')
            continue
        claimed = Delivery.objects.filter(pk=delivery.pk, status='pending', next_attempt_at__lte=now).update(
            status='sending', attempts=F('attempts') + 1, next_attempt_at=now + timedelta(minutes=5))
        if not claimed:
            continue
        delivery.refresh_from_db()
        task = Task.objects.select_related('company', 'job', 'outreach_follow_up__sequence__job').filter(pk=delivery.task_id).first()
        preferences = NotificationPreferences.objects.filter(user=delivery.recipient).first()
        # Recheck eligibility immediately before sending, including changes since reconciliation.
        if (not task or not preferences or not delivery.recipient.is_active
                or task.assigned_to_id != delivery.recipient_id
                or not delivery.recipient.memberships.filter(workspace_id=task.workspace_id).exists()
                or schedule(task, preferences) != delivery.scheduled_at):
            Delivery.objects.filter(pk=delivery.pk).update(status='cancelled')
            continue
        title = f'Task reminder: {task.title}'
        message = f'{task.title}\nDue: {task.due_date or "No due date"}'
        if task.company:
            message += f'\nCompany: {task.company.name}'
        if task.job:
            message += f'\nJob: {task.job.title}'
        contacts = task.contacts.order_by('first_name', 'last_name', 'id')
        message += f'\nContacts: {", ".join(str(contact) for contact in contacts) or "None"}'
        try:
            send(delivery.channel, preferences, title, message, task.get_absolute_url())
        except DeliveryError as exc:
            retry = exc.retryable and delivery.attempts < 5
            Delivery.objects.filter(pk=delivery.pk).update(
                status='pending' if retry else 'failed', error=str(exc),
                next_attempt_at=now + timedelta(minutes=2 ** delivery.attempts))
        else:
            Delivery.objects.filter(pk=delivery.pk).update(status='sent', sent_at=timezone.now(), error='')
