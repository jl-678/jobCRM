from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.permissions import get_workspace_membership
from .choices import Stage, TOUCHES, TERMINAL_JOBS
from .models import OutreachSequence, OutreachFollowUp

THIRD_TOUCH_REMINDER = (
    'Touch 3 is optional. Send only when there is a useful reason to reconnect.\n'
    '1. Research recent company and industry news.\n'
    '2. Identify a relevant independent article or market development.\n'
    '3. Develop a personalized observation.\n'
    '4. Review and explicitly approve any message before sending.'
)


def authorize(user, workspace):
    if not user.is_active or get_workspace_membership(user).workspace_id != workspace.pk:
        raise PermissionDenied


def ensure_sequences(activity):
    """Called after contacts are saved, including inline creation and SMTP reconciliation."""
    if activity.direction == 'inbound' or activity.outreach_stage not in TOUCHES:
        return
    for contact in activity.contacts.filter(workspace=activity.workspace):
        OutreachSequence.objects.get_or_create(workspace=activity.workspace, contact=contact, job=activity.job,
            defaults={'status': 'closed' if activity.job_id and activity.job.status in TERMINAL_JOBS else 'active'})
    if activity.outreach_stage in (Stage.TOUCH_2, Stage.TOUCH_3):
        from tasks.models import Task

        now = timezone.now()
        Task.objects.filter(
            workspace=activity.workspace, status__in=[Task.Status.OPEN, Task.Status.PAUSED],
            outreach_follow_up__stage=activity.outreach_stage,
            outreach_follow_up__sequence__workspace=activity.workspace,
            outreach_follow_up__sequence__job=activity.job,
            outreach_follow_up__sequence__contact__in=activity.contacts.filter(workspace=activity.workspace),
        ).update(status=Task.Status.COMPLETED, completed_at=now, updated_at=now)


def activity_sequences(activity):
    if activity.direction == 'inbound' or activity.outreach_stage not in TOUCHES:
        return OutreachSequence.objects.none()
    return OutreachSequence.objects.filter(workspace=activity.workspace, job=activity.job,
        contact__in=activity.contacts.filter(workspace=activity.workspace)).select_related('contact', 'job')


def sequence_panel_context(sequences):
    ongoing, ended = [], []
    for sequence in sequences:
        (ended if sequence.is_ended else ongoing).append(sequence)
    return {'outreach_sequences': ongoing, 'ended_outreach_sequences': ended}


def add_business_days(day, days):
    while days:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days -= 1
    return day


def suggestion(sequence):
    stage = sequence.next_stage
    if stage is None:
        return None
    source_stage = Stage.TOUCH_1 if stage == Stage.TOUCH_2 else Stage.TOUCH_2
    source = next(activity for activity in sequence.touches if activity.outreach_stage == source_stage)
    start = timezone.localtime(source.occurred_at).date()
    low, high = (5, 7) if stage == Stage.TOUCH_2 else (7, 10)
    return dict(stage=stage, label=Stage(stage).label, earliest=add_business_days(start, low),
                due_date=add_business_days(start, 6 if stage == Stage.TOUCH_2 else 8),
                latest=add_business_days(start, high),
                description=THIRD_TOUCH_REMINDER if stage == Stage.TOUCH_3 else 'Review the introduction and prepare a warm, conversational email follow-up.')


def check_staged_send(record):
    if record.purpose != 'outreach' or record.outreach_stage not in TOUCHES:
        return
    sequence = OutreachSequence.objects.filter(workspace=record.workspace, contact=record.contact, job=record.job).select_related('job').first()
    if (record.job_id and record.job.status in TERMINAL_JOBS) or (sequence and sequence.effective_status != 'active'):
        raise ValidationError('This outreach sequence has ended or is paused. Use Other or Unspecified for normal correspondence.')


def create_follow_up(*, sequence_id, workspace, user, stage, form):
    authorize(user, workspace)
    with transaction.atomic():
        # Claim with a write first, also on SQLite; duplicates return the same task.
        OutreachSequence.objects.filter(pk=sequence_id, workspace=workspace).update(status=F('status'))
        sequence = OutreachSequence.objects.select_related('contact', 'job').get(pk=sequence_id, workspace=workspace)
        existing = OutreachFollowUp.objects.filter(sequence=sequence, stage=stage).select_related('task').first()
        if existing:
            return existing.task
        proposed = suggestion(sequence)
        if proposed is None or proposed['stage'] != stage:
            raise ValidationError('This follow-up is no longer appropriate. Review the outreach sequence.')
        task = form.save(commit=False)
        task.workspace = workspace
        task.job = sequence.job
        task.company = sequence.job.company if sequence.job_id else sequence.contact.company
        task.assigned_to = form.cleaned_data.get('assigned_to') or user
        task.full_clean()
        task.save()
        # Associations are fixed to the selected sequence, not POSTed identifiers.
        task.contacts.add(sequence.contact)
        OutreachFollowUp.objects.create(sequence=sequence, stage=stage, task=task)
    return task


def set_status(*, identifier, workspace, user, status, note):
    authorize(user, workspace)
    if status not in ('responded', 'declined', 'closed', 'stopped', 'completed'):
        raise ValidationError('Choose an outcome for this sequence.')
    from tasks.models import Task

    with transaction.atomic():
        now = timezone.now()
        updated = OutreachSequence.objects.filter(pk=identifier, workspace=workspace).update(
            status=status, status_note=note, updated_by=user, updated_at=now)
        if updated:
            Task.objects.filter(workspace=workspace, outreach_follow_up__sequence_id=identifier,
                                status__in=[Task.Status.OPEN, Task.Status.PAUSED]).update(
                status=Task.Status.PAUSED if status == 'responded' else Task.Status.CANCELLED,
                completed_at=None, updated_at=now)


def task_outreach_paused(task):
    follow_up = getattr(task, 'outreach_follow_up', None)
    return bool(follow_up and follow_up.is_paused)
