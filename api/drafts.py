"""Draft-only write handlers for /api/v1/email-drafts/. Never imports or invokes sending."""
import hashlib
import json
import re
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from contacts.models import Contact
from jobs.models import JobOpportunity
from outbound_email.models import OutboundEmail
from outbound_email.services import DraftConflictError, create_draft, update_draft
from outreach.choices import Stage
from tasks.models import Task
from .authentication import ApiError
from .models import ApiIdempotencyKey, ApiWriteAudit
from .queries import invalid, not_found
from .serialization import api_url, serialize

MAX_JSON_BODY_BYTES = 65536
MAX_SUBJECT_CHARS = 255
MAX_RECIPIENT_CHARS = 254
MAX_BODY_CHARS = 50000
IDEMPOTENCY_ENDPOINT = 'email-drafts:create'
IDEMPOTENCY_KEY_RE = re.compile(r'^[!-~]{1,128}$')
VALID_STAGES = frozenset(['', *Stage.values])
CREATE_FIELDS = frozenset({'contact_id', 'subject', 'body', 'recipient', 'job_id', 'completed_task_id', 'outreach_stage'})
EDITABLE_FIELDS = frozenset({'subject', 'body', 'recipient', 'job_id', 'completed_task_id', 'outreach_stage'})
PATCH_FIELDS = frozenset({'revision', *EDITABLE_FIELDS})


def parse_json_body(request):
    if (request.content_type or '').lower() != 'application/json':
        raise ApiError(415, 'unsupported_media_type', 'Content-Type must be application/json.')
    raw_length = request.META.get('CONTENT_LENGTH')
    if raw_length not in (None, ''):
        try:
            length = int(raw_length)
            if length < 0:
                raise ValueError
        except ValueError:
            raise ApiError(400, 'invalid_json', 'Invalid Content-Length header.') from None
        if length > MAX_JSON_BODY_BYTES:
            raise ApiError(413, 'payload_too_large', f'Request body must not exceed {MAX_JSON_BODY_BYTES} bytes.')
    raw = request.body
    if len(raw) > MAX_JSON_BODY_BYTES:
        raise ApiError(413, 'payload_too_large', f'Request body must not exceed {MAX_JSON_BODY_BYTES} bytes.')
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError(400, 'invalid_json', 'Supply a valid UTF-8 JSON object.') from None
    if not isinstance(payload, dict):
        raise ApiError(400, 'invalid_json', 'Request body must be a JSON object.')
    return payload


def parse_idempotency_key(request):
    key = request.headers.get('Idempotency-Key')
    if key is None:
        return None
    if not IDEMPOTENCY_KEY_RE.match(key):
        raise invalid({'Idempotency-Key': ['Supply 1–128 printable ASCII characters without spaces.']})
    return key


def reject_query_params(request):
    if request.GET:
        raise invalid({name: ['Unknown parameter.'] for name in request.GET})


def write_source(request):
    source = request.headers.get('X-CRM-Source', 'api')
    if source not in ('api', 'mcp'):
        raise invalid({'X-CRM-Source': ['Allowed values: api, mcp.']})
    return source


def parse_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except (ValueError, TypeError):
        return None


def validate_editable_field(name, value, errors):
    if name == 'subject':
        if not isinstance(value, str) or not value.strip():
            errors[name] = ['Supply a non-empty subject string.']
        elif len(value) > MAX_SUBJECT_CHARS:
            errors[name] = [f'Subject must be at most {MAX_SUBJECT_CHARS} characters.']
        elif '\n' in value or '\r' in value:
            errors[name] = ['Email subjects must be a single line.']
    elif name == 'body':
        if not isinstance(value, str) or not value.strip():
            errors[name] = ['Supply a non-empty message body string.']
        elif len(value) > MAX_BODY_CHARS:
            errors[name] = [f'Message body must be at most {MAX_BODY_CHARS} characters.']
    elif name == 'recipient':
        if not isinstance(value, str):
            errors[name] = ['Recipient must be a string.']
        elif len(value) > MAX_RECIPIENT_CHARS:
            errors[name] = [f'Recipient must be at most {MAX_RECIPIENT_CHARS} characters.']
        elif value:
            try:
                validate_email(value)
            except ValidationError:
                errors[name] = ['Enter a valid email address.']
    elif name in ('job_id', 'completed_task_id'):
        if value is not None and parse_uuid(value) is None:
            errors[name] = ['Enter a valid UUID or null.']
    elif name == 'outreach_stage':
        if not isinstance(value, str) or value not in VALID_STAGES:
            errors[name] = ['Select a valid outreach stage.']


def validation_fields(error):
    if hasattr(error, 'message_dict'):
        mapped = {}
        aliases = {'job': 'job_id', 'contact': 'contact_id', 'completed_task': 'completed_task_id'}
        for field, messages in error.message_dict.items():
            mapped[aliases.get(field, field)] = list(messages)
        return mapped
    return {'non_field_errors': list(error.messages)}


def request_digest(canonical):
    encoded = json.dumps(canonical, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def validate_create_payload(payload, workspace):
    errors = {}
    for key in payload:
        if key not in CREATE_FIELDS:
            errors[key] = ['Unknown field.']
    contact_uuid = None
    if 'contact_id' not in payload:
        errors['contact_id'] = ['This field is required.']
    else:
        contact_uuid = parse_uuid(payload['contact_id'])
        if contact_uuid is None:
            errors['contact_id'] = ['Enter a valid UUID.']
    for required_field in ('subject', 'body'):
        if required_field not in payload:
            errors[required_field] = ['This field is required.']
        else:
            validate_editable_field(required_field, payload[required_field], errors)
    for optional_field in ('recipient', 'job_id', 'completed_task_id', 'outreach_stage'):
        if optional_field in payload:
            validate_editable_field(optional_field, payload[optional_field], errors)
    if errors:
        raise invalid(errors)

    contact = Contact.objects.select_related('company').filter(pk=contact_uuid, workspace=workspace).first()
    if contact is None:
        raise not_found()
    job = None
    if payload.get('job_id') is not None:
        job_uuid = parse_uuid(payload['job_id'])
        job = JobOpportunity.objects.select_related('company').filter(pk=job_uuid, workspace=workspace).first()
        if job is None:
            raise not_found()
        if not job.contacts.filter(pk=contact.pk).exists():
            raise invalid({'job_id': ['Choose an opportunity linked to this contact in your workspace.']})
    completed_task = None
    if payload.get('completed_task_id') is not None:
        task_uuid = parse_uuid(payload['completed_task_id'])
        completed_task = Task.objects.filter(pk=task_uuid, workspace=workspace).first()
        if completed_task is None:
            raise not_found()

    normalized_body = payload['body'].replace('\r\n', '\n').replace('\r', '\n')
    data = {
        'subject': payload['subject'],
        'body': normalized_body,
        'job': job,
        'completed_task': completed_task,
        'outreach_stage': payload.get('outreach_stage', ''),
    }
    if 'recipient' in payload:
        data['recipient'] = payload['recipient']
    canonical = {
        'contact_id': str(contact.pk),
        'job_id': str(job.pk) if job else None,
        'completed_task_id': str(completed_task.pk) if completed_task else None,
        'recipient': payload['recipient'] if 'recipient' in payload else None,
        'subject': payload['subject'],
        'body': normalized_body,
        'outreach_stage': data['outreach_stage'],
    }
    return contact, data, request_digest(canonical)


def validate_patch_payload(payload, workspace):
    errors = {}
    for key in payload:
        if key not in PATCH_FIELDS:
            errors[key] = ['Unknown or immutable field.']
    if 'revision' not in payload:
        errors['revision'] = ['This field is required.']
    elif isinstance(payload['revision'], bool) or not isinstance(payload['revision'], int) or payload['revision'] < 1:
        errors['revision'] = ['Supply the current positive integer draft revision.']
    provided = [field for field in EDITABLE_FIELDS if field in payload]
    if not provided:
        errors['non_field_errors'] = ['Supply at least one editable field to update.']
    for field in provided:
        validate_editable_field(field, payload[field], errors)
    if errors:
        raise invalid(errors)

    updates = {}
    for field in ('subject', 'body', 'recipient', 'outreach_stage'):
        if field in payload:
            updates[field] = payload[field]
    if 'job_id' in payload:
        if payload['job_id'] is None:
            updates['job'] = None
        else:
            job_uuid = parse_uuid(payload['job_id'])
            job = JobOpportunity.objects.select_related('company').filter(pk=job_uuid, workspace=workspace).first()
            if job is None:
                raise not_found()
            updates['job'] = job
    if 'completed_task_id' in payload:
        if payload['completed_task_id'] is None:
            updates['completed_task'] = None
        else:
            task_uuid = parse_uuid(payload['completed_task_id'])
            completed_task = Task.objects.filter(pk=task_uuid, workspace=workspace).first()
            if completed_task is None:
                raise not_found()
            updates['completed_task'] = completed_task
    return payload['revision'], updates


def replay_idempotent_draft(workspace, idem_key, digest):
    existing = ApiIdempotencyKey.objects.filter(
        workspace=workspace, endpoint=IDEMPOTENCY_ENDPOINT, key=idem_key,
    ).first()
    if existing is None:
        return None
    if existing.request_digest != digest:
        raise ApiError(409, 'idempotency_conflict', 'This Idempotency-Key was already used with a different request payload.')
    record = OutboundEmail.objects.select_related('contact', 'job', 'company').filter(
        pk=existing.resource_id, workspace=workspace,
        status=OutboundEmail.Status.DRAFT, purpose=OutboundEmail.Purpose.OUTREACH,
    ).first()
    if record is None:
        raise ApiError(409, 'idempotency_conflict', 'This Idempotency-Key was already used for a draft that is no longer available as a draft.')
    headers = {'Location': api_url('email-drafts', record), 'Idempotent-Replay': 'true'}
    return 200, serialize('email-drafts', record, detail=True), headers, record.pk


def create_email_draft(request, request_id):
    reject_query_params(request)
    idem_key = parse_idempotency_key(request)
    payload = parse_json_body(request)
    workspace = request.api_workspace
    token = request.api_token
    contact, data, digest = validate_create_payload(payload, workspace)

    if idem_key is not None:
        replayed = replay_idempotent_draft(workspace, idem_key, digest)
        if replayed is not None:
            return replayed

    try:
        with transaction.atomic():
            record = create_draft(user=token.user, workspace=workspace, contact=contact, data=data)
            if idem_key is not None:
                ApiIdempotencyKey.objects.create(
                    workspace=workspace, token=token, endpoint=IDEMPOTENCY_ENDPOINT,
                    key=idem_key, request_digest=digest, resource_id=record.pk,
                )
            ApiWriteAudit.objects.create(
                workspace=workspace, user=token.user, token=token, token_name=token.name,
                source=write_source(request),
                action='email_draft.create', resource_id=record.pk, request_id=UUID(request_id),
            )
    except IntegrityError:
        if idem_key is not None:
            replayed = replay_idempotent_draft(workspace, idem_key, digest)
            if replayed is not None:
                return replayed
        raise
    except ValidationError as error:
        raise invalid(validation_fields(error)) from None

    return 201, serialize('email-drafts', record, detail=True), {'Location': api_url('email-drafts', record)}, record.pk


def update_email_draft(request, pk, request_id):
    reject_query_params(request)
    identifier = parse_uuid(pk)
    if identifier is None:
        raise not_found()
    payload = parse_json_body(request)
    workspace = request.api_workspace
    token = request.api_token
    expected_revision, updates = validate_patch_payload(payload, workspace)

    try:
        with transaction.atomic():
            record = update_draft(
                user=token.user, workspace=workspace, identifier=identifier,
                expected_revision=expected_revision, updates=updates,
            )
            if record is None:
                raise not_found()
            ApiWriteAudit.objects.create(
                workspace=workspace, user=token.user, token=token, token_name=token.name,
                source=write_source(request),
                action='email_draft.update', resource_id=record.pk, request_id=UUID(request_id),
            )
    except DraftConflictError as error:
        raise ApiError(409, 'draft_conflict', str(error)) from None
    except ValidationError as error:
        raise invalid(validation_fields(error)) from None

    return 200, serialize('email-drafts', record, detail=True), {}, record.pk
