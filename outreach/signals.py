from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from django.utils import timezone

from jobs.models import JobOpportunity
from tasks.models import Task
from .choices import TERMINAL_JOBS
from .models import OutreachSequence


@receiver(pre_delete, sender=OutreachSequence)
def retain_tasks_without_restarting_reminders(sender, instance, using, **kwargs):
    # Contact/job deletion removes tracking links, but must not revive reminders
    # for cold outreach that was already paused. The retained tasks stay editable.
    Task.objects.using(using).filter(outreach_follow_up__sequence=instance).update(reminder_mode='off')


@receiver(post_save, sender=JobOpportunity)
def end_outreach_for_closed_opportunity(sender, instance, using, raw=False, **kwargs):
    if raw:
        return
    linked_tasks = Task.objects.using(using).filter(
        workspace_id=instance.workspace_id, outreach_follow_up__sequence__job=instance,
        status__in=[Task.Status.OPEN, Task.Status.PAUSED],
    )
    if instance.status in TERMINAL_JOBS:
        linked_tasks.update(status=Task.Status.CANCELLED, completed_at=None, updated_at=timezone.now())
        OutreachSequence.objects.using(using).filter(job=instance, workspace_id=instance.workspace_id, status='active').update(
            status='closed', status_note='Outreach ended when the opportunity was closed.', updated_at=timezone.now())
    elif instance.status == JobOpportunity.Status.ON_HOLD:
        linked_tasks.filter(status=Task.Status.OPEN).update(
            status=Task.Status.PAUSED, completed_at=None, updated_at=timezone.now())
