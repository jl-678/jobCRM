"""Explicit, single-attempt sending. SMTP calls never run inside our DB transactions."""
from datetime import timedelta
from email.utils import make_msgid, parseaddr
import logging
import smtplib
import uuid

from django.conf import settings
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import BadHeaderError, EmailMessage, get_connection
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from activities.models import Activity
from core.permissions import get_workspace_membership
from .models import OutboundEmail

logger = logging.getLogger(__name__)
SMTP_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
LOCAL_BACKENDS = {
    'django.core.mail.backends.console.EmailBackend',
    'django.core.mail.backends.locmem.EmailBackend',
    'django.core.mail.backends.filebased.EmailBackend',
}
TOKEN_SALT = 'outbound-email-v1'


class DraftConflictError(Exception):
    """Raised when a draft edit conflicts with current record status or revision."""


def normalize_draft_fields(data):
    """Shared newline and header normalization for both browser and API drafts."""
    subject = data.get('subject', '')
    if '\n' in subject or '\r' in subject:
        raise ValidationError({'subject': ['Email subjects must be a single line.']})
    body = data.get('body', '').replace('\r\n', '\n').replace('\r', '\n')
    return {
        'recipient': data.get('recipient', ''),
        'subject': subject,
        'body': body,
        'outreach_stage': data.get('outreach_stage', ''),
    }


def authorize(user, workspace, sending=False):
    if not user.is_active or get_workspace_membership(user).workspace_id != workspace.pk:
        raise PermissionDenied
    if sending and not user.has_perm('outbound_email.send_email'):
        raise PermissionDenied('Your account needs the outbound email sending permission.')


def configuration_errors():
    errors = []
    if not settings.CRM_EMAIL_ENABLED:
        errors.append('Integrated sending is disabled. Drafts and manual activity logging remain available.')
    try:
        if any(c in settings.DEFAULT_FROM_EMAIL for c in '\r\n'):
            raise ValidationError('Invalid sender')
        _, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
        validate_email(address)
        if len(settings.DEFAULT_FROM_EMAIL) > 320:
            raise ValidationError('Invalid sender')
        validate_email(settings.CRM_EMAIL_REPLY_TO)
    except (ValidationError, ValueError):
        errors.append('Configure a valid sender and Reply-To address.')
    if settings.EMAIL_TIMEOUT is None or settings.EMAIL_TIMEOUT <= 0:
        errors.append('EMAIL_TIMEOUT must be a positive number of seconds.')
    if settings.EMAIL_BACKEND == SMTP_BACKEND:
        if not settings.EMAIL_HOST or not 1 <= settings.EMAIL_PORT <= 65535:
            errors.append('Configure the SMTP host and port.')
        if settings.EMAIL_USE_TLS and settings.EMAIL_USE_SSL:
            errors.append('Enable TLS or SSL, not both.')
    elif not settings.DEBUG or settings.EMAIL_BACKEND not in LOCAL_BACKENDS:
        errors.append('Production outreach requires the standard Django SMTP backend.')
    if not settings.CRM_EMAIL_SIGNATURE.strip():
        errors.append('Configure the standard email signature.')
    return errors


def configuration_context():
    return {
        'email_enabled': settings.CRM_EMAIL_ENABLED,
        'email_sender': settings.DEFAULT_FROM_EMAIL,
        'email_reply_to': settings.CRM_EMAIL_REPLY_TO,
        'email_signature': settings.CRM_EMAIL_SIGNATURE,
        'email_host': settings.EMAIL_HOST,
        'email_mode': 'SSL' if settings.EMAIL_USE_SSL else 'STARTTLS' if settings.EMAIL_USE_TLS else 'Plain SMTP',
        'email_simulated': settings.EMAIL_BACKEND != SMTP_BACKEND,
        'email_configuration_errors': configuration_errors(),
    }


def creation_token(*, user, workspace, contact=None, purpose='outreach', identifier=None):
    return signing.dumps({'id': str(identifier or uuid.uuid4()), 'user': str(user.pk),
                          'workspace': str(workspace.pk), 'contact': str(contact.pk) if contact else '',
                          'purpose': purpose}, salt=TOKEN_SALT)


def creation_id(token, *, user, workspace, contact=None, purpose='outreach'):
    try:
        data = signing.loads(token, salt=TOKEN_SALT, max_age=86400 * 7)
        expected = {'user': str(user.pk), 'workspace': str(workspace.pk),
                    'contact': str(contact.pk) if contact else '', 'purpose': purpose}
        if any(data.get(key) != value for key, value in expected.items()):
            raise ValueError
        return uuid.UUID(data['id'])
    except (signing.BadSignature, ValueError, KeyError, TypeError):
        raise ValidationError('This form has expired or changed. Open a new compose form.') from None


def sender_snapshot():
    return dict(from_email=settings.DEFAULT_FROM_EMAIL, reply_to=settings.CRM_EMAIL_REPLY_TO,
                signature=settings.CRM_EMAIL_SIGNATURE.replace('\r\n', '\n'), backend=settings.EMAIL_BACKEND)


def task_is_completable(task):
    from tasks.models import Task
    return (
        task is not None
        and task.status in (Task.Status.OPEN, Task.Status.PAUSED)
        and not Activity.objects.filter(completed_task=task).exists()
    )


def validate_draft_task(task, *, workspace, job, purpose='outreach', existing_task_id=None):
    if task is None:
        return
    if purpose == OutboundEmail.Purpose.TEST:
        raise ValidationError({'completed_task': ['Test emails cannot complete a task.']})
    if task.workspace_id != workspace.pk:
        raise PermissionDenied
    if job is not None and task.job_id is not None and task.job_id != job.pk:
        raise ValidationError({'completed_task': ['This task is linked to a different opportunity.']})
    if task.pk != existing_task_id and not task_is_completable(task):
        raise ValidationError({'completed_task': ['Choose an open or paused task that is not already linked to an activity.']})


def save_draft(*, user, workspace, contact, data, identifier=None, purpose='outreach'):
    authorize(user, workspace)
    if contact and contact.workspace_id != workspace.pk:
        raise PermissionDenied
    job = data.get('job')
    if job and (job.workspace_id != workspace.pk or not contact or not job.contacts.filter(pk=contact.pk).exists()):
        raise ValidationError('Choose an opportunity linked to this contact in your workspace.')
    completed_task = data.get('completed_task')
    existing_task_id = None
    if identifier is not None:
        existing_task_id = OutboundEmail.objects.filter(pk=identifier, workspace=workspace).values_list('completed_task_id', flat=True).first()
    validate_draft_task(completed_task, workspace=workspace, job=job, purpose=purpose, existing_task_id=existing_task_id)
    values = normalize_draft_fields(data)
    values.update(sender_snapshot(), job=job, completed_task=completed_task, company=job.company if job else contact.company if contact else None)
    expected_revision = data.get('revision', 0)
    with transaction.atomic():
        if identifier is None:
            identifier = creation_id(data.get('creation_token'), user=user, workspace=workspace, contact=contact, purpose=purpose)
            # The signed UUID is also the create submission token. A duplicate POST
            # never writes a second record, including test-email creation.
            record, created = OutboundEmail.objects.get_or_create(
                pk=identifier, defaults=dict(workspace=workspace, contact=contact, created_by=user,
                                             purpose=purpose, revision=1, **values))
            if not created:
                if record.workspace_id != workspace.pk or record.created_by_id != user.pk:
                    raise PermissionDenied
                raise ValidationError('This form was already saved. Open the saved email from Email records.')
        else:
            claimed = OutboundEmail.objects.filter(pk=identifier, workspace=workspace, contact=contact,
                                                   status='draft', revision=expected_revision).update(
                **values, revision=F('revision') + 1, updated_at=timezone.now())
            if not claimed:
                raise ValidationError('This draft changed or was already attempted. Reload it before continuing.')
            record = OutboundEmail.objects.get(pk=identifier, workspace=workspace)
        # Validate before committing even when a caller bypasses a ModelForm.
        record.full_clean()
    return record


def create_draft(*, user, workspace, contact, data):
    """Create an outreach draft without browser form tokens (used by API writes)."""
    authorize(user, workspace)
    if contact is None or contact.workspace_id != workspace.pk:
        raise PermissionDenied
    job = data.get('job')
    if job and (job.workspace_id != workspace.pk or not job.contacts.filter(pk=contact.pk).exists()):
        raise ValidationError({'job_id': ['Choose an opportunity linked to this contact in your workspace.']})
    completed_task = data.get('completed_task')
    validate_draft_task(completed_task, workspace=workspace, job=job)
    payload = dict(data)
    if payload.get('recipient') is None:
        payload['recipient'] = contact.email
    values = normalize_draft_fields(payload)
    values.update(sender_snapshot(), job=job, completed_task=completed_task, company=job.company if job else contact.company)
    with transaction.atomic():
        record = OutboundEmail(
            workspace=workspace,
            contact=contact,
            created_by=user,
            purpose=OutboundEmail.Purpose.OUTREACH,
            status=OutboundEmail.Status.DRAFT,
            revision=1,
            **values,
        )
        record.full_clean()
        record.save()
    return record


def update_draft(*, user, workspace, identifier, expected_revision, updates):
    """Edit an existing outreach draft using optimistic concurrency on revision."""
    authorize(user, workspace)
    with transaction.atomic():
        record = OutboundEmail.objects.select_related('contact', 'job', 'completed_task').filter(
            pk=identifier, workspace=workspace, purpose=OutboundEmail.Purpose.OUTREACH,
        ).first()
        if record is None:
            return None
        if record.status != OutboundEmail.Status.DRAFT:
            raise DraftConflictError('Only draft emails can be edited.')
        if record.contact_id is None or record.contact.workspace_id != workspace.pk:
            raise DraftConflictError('The contact was deleted. Create a new draft for an existing contact.')
        if record.revision != expected_revision:
            raise DraftConflictError('This draft changed or is no longer editable. Reload it and retry with the current revision.')

        job = updates['job'] if 'job' in updates else record.job
        if job is not None and (job.workspace_id != workspace.pk or not job.contacts.filter(pk=record.contact_id).exists()):
            raise ValidationError({'job_id': ['Choose an opportunity linked to this contact in your workspace.']})
        completed_task = updates['completed_task'] if 'completed_task' in updates else record.completed_task
        validate_draft_task(completed_task, workspace=workspace, job=job, existing_task_id=record.completed_task_id)

        merged = {
            'recipient': updates['recipient'] if 'recipient' in updates else record.recipient,
            'subject': updates['subject'] if 'subject' in updates else record.subject,
            'body': updates['body'] if 'body' in updates else record.body,
            'outreach_stage': updates['outreach_stage'] if 'outreach_stage' in updates else record.outreach_stage,
        }
        values = normalize_draft_fields(merged)
        values.update(sender_snapshot(), job=job, completed_task=completed_task, company=job.company if job else record.contact.company)

        for field, value in values.items():
            setattr(record, field, value)
        record.full_clean()

        claimed = OutboundEmail.objects.filter(
            pk=identifier,
            workspace=workspace,
            purpose=OutboundEmail.Purpose.OUTREACH,
            status=OutboundEmail.Status.DRAFT,
            revision=expected_revision,
        ).update(**values, revision=F('revision') + 1, updated_at=timezone.now())
        if not claimed:
            raise DraftConflictError('This draft changed or is no longer editable. Reload it and retry with the current revision.')
        return OutboundEmail.objects.select_related('contact', 'job', 'company', 'completed_task').get(pk=identifier, workspace=workspace)


def confirm_token(record):
    return signing.dumps({'id': str(record.pk), 'workspace': str(record.workspace_id),
                          'revision': record.revision}, salt=TOKEN_SALT + '-confirm')


def confirm_revision(record, token):
    try:
        payload = signing.loads(token, salt=TOKEN_SALT + '-confirm', max_age=3600)
        if payload != {'id': str(record.pk), 'workspace': str(record.workspace_id), 'revision': record.revision}:
            raise ValueError
    except (signing.BadSignature, ValueError, TypeError):
        raise ValidationError('The preview expired or this draft changed. Preview it again before sending.') from None


def validate_ready(record):
    from outreach.services import check_staged_send
    errors = configuration_errors()
    if errors:
        raise ValidationError(errors)
    record.full_clean()
    check_staged_send(record)
    validate_email(record.recipient)
    if not record.subject.strip() or not record.body.strip():
        raise ValidationError('A recipient, subject, and message are required.')
    if any(getattr(record, key) != value for key, value in sender_snapshot().items()):
        raise ValidationError('Email settings changed. Edit and preview this draft again.')
    if record.purpose == 'outreach':
        if not record.contact_id:
            raise ValidationError('The contact was deleted. Create a new draft for an existing contact.')
        if record.job_id and not record.job.contacts.filter(pk=record.contact_id, workspace=record.workspace).exists():
            raise ValidationError('The opportunity is no longer linked to this contact. Edit the draft.')
        company_id = record.job.company_id if record.job_id else record.contact.company_id
        if record.company_id != company_id:
            raise ValidationError('The associated company changed. Edit and preview the draft again.')
    # Django performs header-injection validation before any network call.
    try:
        message_for(record).message()
    except (BadHeaderError, ValueError):
        raise ValidationError('Email headers are invalid. Edit the draft before sending.') from None


def message_for(record):
    return EmailMessage(subject=record.subject, body=record.rendered_body,
                        from_email=record.from_email, to=[record.recipient], reply_to=[record.reply_to],
                        headers={'Message-ID': record.message_id} if record.message_id else None)


def send_email(*, identifier, workspace, user, token):
    authorize(user, workspace, sending=True)
    # A durable transaction prohibits callers from enclosing SMTP and its result
    # in an outer transaction that could later roll back the persistent claim.
    with transaction.atomic(durable=True):
        # First query is a write: SQLite does not implement row-level FOR UPDATE.
        claimed = OutboundEmail.objects.filter(pk=identifier, workspace=workspace, status='draft').update(revision=F('revision'))
        record = OutboundEmail.objects.select_related('contact', 'job', 'company').get(pk=identifier, workspace=workspace)
        if not claimed:
            return record
        confirm_revision(record, token)
        validate_ready(record)
        record.message_id = make_msgid(idstring=str(record.pk), domain=parseaddr(record.from_email)[1].split('@')[1])
        record.status = 'sending'
        record.attempted_at = timezone.now()
        record.attempted_by = user
        record.revision += 1
        record.save(update_fields=['message_id', 'status', 'attempted_at', 'attempted_by', 'revision', 'updated_at'])

    # Network failure before open completes cannot have submitted the message.
    connection = None
    status, error = 'failed', 'Could not connect or authenticate with the email provider.'
    try:
        connection = get_connection(backend=record.backend, fail_silently=False)
        connection.open()
    except Exception:
        pass
    else:
        try:
            count = connection.send_messages([message_for(record)])
        except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused):
            error = 'The SMTP provider explicitly rejected the message. Check recipient and SMTP settings.'
        except Exception:
            status, error = 'unknown', 'The connection ended without a confirmed outcome. Investigate using the Message-ID before resending.'
        else:
            status = 'accepted' if count == 1 else 'failed'
            error = '' if count == 1 else 'The configured backend did not accept the message.'
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                # Acceptance is established by send_messages, not SMTP QUIT.
                logger.warning('Email connection cleanup failed for record %s', record.pk)

    OutboundEmail.objects.filter(pk=record.pk, workspace=workspace, status='sending').update(
        status=status, error=error, accepted_at=timezone.now() if status == 'accepted' else None, updated_at=timezone.now())
    if status == 'accepted':
        reconcile_safely(record.pk, workspace)
    return OutboundEmail.objects.get(pk=record.pk, workspace=workspace)


def reconcile_activity(identifier, workspace):
    from core.choices import NetworkingType
    from tasks.models import Task

    with transaction.atomic():
        # Serialize activity creation on both SQLite and PostgreSQL.
        OutboundEmail.objects.filter(pk=identifier, workspace=workspace, status='accepted').update(revision=F('revision'))
        record = OutboundEmail.objects.select_related('contact', 'job', 'company', 'completed_task').get(pk=identifier, workspace=workspace)
        if record.status != 'accepted' or record.purpose != 'outreach' or record.activity_id:
            return record
        label = 'Outbound email (development simulation)' if record.is_simulated else 'Outbound email — SMTP accepted'
        notes = f'{label}\nFrom: {record.from_email}\nTo: {record.recipient}\nReply-To: {record.reply_to}\nMessage-ID: {record.message_id}\n\n{record.rendered_body}'
        if record.outreach_stage:
            networking_type = NetworkingType.HIRING_TEAM_OUTREACH
        elif record.completed_task_id and record.completed_task.workspace_id == workspace.pk:
            networking_type = record.completed_task.task_type
        else:
            networking_type = NetworkingType.GENERAL_NETWORKING
        activity, created = Activity.objects.get_or_create(
            submission_token=record.pk,
            defaults=dict(workspace=workspace, activity_type=Activity.Type.EMAIL, direction=Activity.Direction.OUTBOUND,
                          networking_type=networking_type, occurred_at=record.accepted_at,
                          outreach_stage=record.outreach_stage,
                          subject=record.subject, notes=notes, company=record.company, job=record.job,
                          created_by=record.attempted_by or record.created_by))
        if activity.workspace_id != workspace.pk:
            raise ValidationError('Conflicting activity identity; administrator investigation required.')
        if not created and (activity.activity_type != Activity.Type.EMAIL or activity.subject != record.subject
                            or activity.notes != notes or activity.occurred_at != record.accepted_at):
            raise ValidationError('The activity token belongs to different content; administrator investigation required.')
        if created:
            if record.contact_id:
                activity.contacts.add(record.contact)
            if record.completed_task_id and record.completed_task.workspace_id == workspace.pk:
                claimed = Task.objects.filter(
                    pk=record.completed_task_id,
                    workspace=workspace,
                    status__in=[Task.Status.OPEN, Task.Status.PAUSED],
                    completion_activity__isnull=True,
                ).update(
                    status=Task.Status.COMPLETED,
                    completed_at=record.accepted_at,
                    updated_at=timezone.now(),
                )
                if claimed:
                    activity.completed_task = record.completed_task
                    activity.save(update_fields=['completed_task', 'updated_at'])
        record.activity = activity
        record.save(update_fields=['activity', 'updated_at'])
        from outreach.services import ensure_sequences
        ensure_sequences(activity)
    return record


def reconcile_safely(identifier, workspace):
    try:
        reconcile_activity(identifier, workspace)
    except Exception:
        # SMTP has already accepted; keep that durable fact and never resend.
        logger.error('Activity reconciliation needs attention for email record %s', identifier)


def stale_cutoff():
    return timezone.now() - timedelta(seconds=max(600, (settings.EMAIL_TIMEOUT or 15) * 10))


def recover_interrupted(queryset):
    return queryset.filter(status='sending', attempted_at__lt=stale_cutoff()).update(
        status='unknown', error='An interrupted attempt has an unknown outcome. Check provider records using the Message-ID.', updated_at=timezone.now())


def resolve_unknown(*, identifier, workspace, user, outcome, note):
    authorize(user, workspace, sending=True)
    if outcome not in ('accepted', 'failed') or not note.strip():
        raise ValidationError('Record a verified outcome and investigation evidence.')
    changed = OutboundEmail.objects.filter(pk=identifier, workspace=workspace, status='unknown').update(
        status=outcome, accepted_at=timezone.now() if outcome == 'accepted' else None,
        resolved_by=user, resolved_at=timezone.now(), resolution_note=note, error='', updated_at=timezone.now())
    if changed and outcome == 'accepted':
        reconcile_safely(identifier, workspace)
    return OutboundEmail.objects.get(pk=identifier, workspace=workspace)
