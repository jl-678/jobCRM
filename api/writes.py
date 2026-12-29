"""Workspace-scoped CRM writes, including explicit saved-contact conversion."""
import re
from datetime import date, datetime
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from contacts.saved_models import SavedContact
from contacts import saved_services as contact_exploring
from core.models import Workspace
from jobs.models import JobContact, JobOpportunity
from jobs.saved_models import SavedJob, normalized_url
from jobs.saved_services import matching_jobs
from tasks.models import Task
from .authentication import ApiError
from .drafts import parse_json_body, reject_query_params, validation_fields, write_source
from .models import ApiWriteAudit
from .queries import invalid, not_found, scoped_query
from .serialization import api_url, serialize

# ISO 4217 alphabetic codes, including fund/precious-metal codes.
CURRENCIES = frozenset('AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XAG XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XTS XUA XXX YER ZAR ZMW ZWG'.split())

# Request declarations also generate the OpenAPI write contracts.
JOB_FIELDS = 'status interest outreach_plan networking_status notes job_description salary_min salary_max currency location remote_type date_applied job_url'.split()
EXPLORING_FIELDS = 'title company_name job_url job_description salary_min salary_max currency location remote_type interest notes'.split()
WRITE_OPERATIONS = {
    ('saved-contacts', 'POST'): (list(contact_exploring.SAVED_FIELDS), ['first_name']),
    ('saved-contacts', 'PATCH'): (list(contact_exploring.SAVED_FIELDS) + ['status', 'existing_contact_id', 'company_id', 'new_company_name', 'relationship_type', 'phone'], []),
    ('jobs', 'PATCH'): (JOB_FIELDS + ['notes_mode'], []),
    ('activities', 'POST'): ('activity_type subject direction occurred_at notes networking_type outreach_stage company_id job_id contact_ids completed_task_id'.split(), ['activity_type', 'subject']),
    ('activities', 'PATCH'): ('activity_type subject direction occurred_at notes networking_type outreach_stage company_id job_id contact_ids'.split(), []),
    ('tasks', 'POST'): ('title task_type due_date priority description company_id job_id contact_ids assigned_to_id'.split(), ['title', 'task_type']),
    ('tasks', 'PATCH'): ('status due_date priority title description contact_ids'.split(), []),
    ('contacts', 'POST'): ('first_name last_name company_id job_title relationship_type email phone linkedin_url notes job_id job_role'.split(), ['first_name', 'last_name', 'company_id']),
    ('job-contacts', 'POST'): ('job_id contact_id role notes'.split(), ['job_id', 'contact_id', 'role']),
    ('saved-jobs', 'POST'): (EXPLORING_FIELDS, ['title', 'company_name', 'job_url']),
}


def today():
    return timezone.localdate()


def input_field(resource, name):
    """Resolve request-only aliases to existing model fields."""
    if resource == 'saved-contacts':
        if name == 'existing_contact_id':
            return SavedContact._meta.get_field('converted_contact')
        if name == 'new_company_name':
            return SavedContact._meta.get_field('company_name')
        if name in ('company_id', 'relationship_type', 'phone'):
            return Contact._meta.get_field('company' if name == 'company_id' else name)
    if name == 'job_role':
        return JobContact._meta.get_field('role')
    if resource == 'saved-jobs':
        if name in ('title', 'job_url'):
            return SavedJob._meta.get_field({'title': 'job_title', 'job_url': 'url'}[name])
        if name in ('job_description', 'salary_min', 'salary_max', 'currency', 'location', 'remote_type'):
            return JobOpportunity._meta.get_field(name)
    if name == 'job_id':
        return Activity._meta.get_field('job')
    from .resources import RESOURCES
    return RESOURCES[resource]['model']._meta.get_field(name[:-3] if name.endswith('_id') else name)


def validate_payload(resource, method, payload):
    allowed, required = WRITE_OPERATIONS[resource, method]
    errors = {name: ['Unknown or immutable field.'] for name in payload if name not in allowed}
    if resource in ('jobs', 'saved-jobs') and 'priority' in payload:
        errors['priority'] = ['priority was renamed to interest.']
    if resource == 'jobs' and payload.get('status') in ('networking', 'applied_working', 'rejected', 'withdrawn'):
        old = payload['status']
        replacements = {
            'applied_working': "'applied' with outreach_plan 'full_sequence'",
            'networking': "'identified' with networking_status to track network progress",
            'rejected': "'closed'",
            'withdrawn': "'closed'",
        }
        errors['status'] = [f"status '{old}' was retired; use {replacements[old]}."]
    for name in required:
        if name not in payload:
            errors[name] = ['This field is required.']
    if method == 'PATCH' and not (set(payload) & (set(allowed) - {'notes_mode'})):
        errors['non_field_errors'] = ['Supply at least one editable field.']
    data = {}
    for name, value in payload.items():
        if name not in allowed:
            continue
        try:
            if name == 'notes_mode':
                if value not in ('append', 'replace'):
                    raise ValidationError('Allowed values: append, replace.')
            elif name == 'contact_ids':
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    raise ValidationError('Supply a list of contact UUIDs.')
                value = list(dict.fromkeys(UUID(item) for item in value))
            else:
                field = input_field(resource, name)
                if value is None:
                    if not field.null or name in required:
                        raise ValidationError('This field may not be null.')
                elif name.endswith('_id'):
                    if not isinstance(value, str):
                        raise ValidationError('Supply a UUID.')
                    value = UUID(value)
                elif name in ('salary_min', 'salary_max'):
                    if type(value) is not int or not 0 <= value <= 999999999999:
                        raise ValidationError('Supply a non-negative integer up to 999999999999, or null.')
                elif name in ('due_date', 'date_applied'):
                    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                        raise ValidationError('Use YYYY-MM-DD.')
                    value = date.fromisoformat(value)
                elif name == 'occurred_at':
                    if not isinstance(value, str) or 'T' not in value:
                        raise ValidationError('Use an ISO 8601 timestamp with an offset.')
                    value = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    if timezone.is_naive(value):
                        raise ValidationError('Use an ISO 8601 timestamp with an offset.')
                else:
                    if not isinstance(value, str):
                        raise ValidationError('Supply a string.')
                    if field.choices:
                        choices = [key for key, _ in field.choices]
                        if field.blank:
                            choices = ['', *choices]
                        if value not in choices:
                            raise ValidationError('Allowed values: ' + ', '.join(repr(v) for v in choices) + '.')
                    value = field.clean(value, None)
                    if name in ('first_name', 'last_name', 'company_name', 'title'):
                        value = value.strip()
                    if name in required and not value.strip():
                        raise ValidationError('Supply a non-empty string.')
                    if name == 'currency' and value not in CURRENCIES:
                        raise ValidationError('Allowed ISO 4217 values: ' + ', '.join(sorted(CURRENCIES)) + '.')
            data[name] = value
        except (ValidationError, ValueError, TypeError, AttributeError) as error:
            errors.setdefault(name, error.messages if isinstance(error, ValidationError) else ['Supply a valid UUID, date, or timestamp for this field.'])
    if errors:
        raise invalid(errors)
    return data


def related(resource, identifier, workspace, field):
    if identifier is None:
        return None
    record = scoped_query(resource, workspace).filter(pk=identifier).first()
    if record is None:
        # Name the bad field without revealing IDs in another workspace.
        raise invalid({field: ['No accessible record with this ID in the token workspace.']})
    return record


def contacts_for(data, workspace):
    return [related('contacts', identifier, workspace, 'contact_ids') for identifier in data.get('contact_ids', [])]


def links_for(data, workspace):
    job = related('jobs', data.get('job_id'), workspace, 'job_id')
    company = related('companies', data.get('company_id'), workspace, 'company_id')
    if 'company_id' not in data and job:
        company = job.company
    return job, company, contacts_for(data, workspace)


def duplicate(field, record):
    raise ApiError(409, 'duplicate_record', 'A matching record already exists.', {field: [f'Existing record ID: {record.pk}']})


def saved(resource, record, workspace):
    return serialize(resource, scoped_query(resource, workspace).get(pk=record.pk), detail=True)


def audit(request, request_id, action, record):
    source = write_source(request)
    ApiWriteAudit.objects.create(workspace=request.api_workspace, user=request.api_token.user,
        token=request.api_token, token_name=request.api_token.name, source=source,
        action=action, resource_id=record.pk, request_id=UUID(request_id))


def update_job(record, data):
    mode = data.pop('notes_mode', 'append')
    if 'notes' in data and mode == 'append' and data['notes']:
        data['notes'] = '\n'.join(filter(None, [record.notes, f"[{today().isoformat()}] {data['notes']}"]))
    elif 'notes' in data and mode == 'append':
        data.pop('notes')
    for name, value in data.items():
        setattr(record, name, value)
    if data.get('status') == 'applied' and 'date_applied' not in data and not record.date_applied:
        record.date_applied = today()
    record.full_clean()
    record.save()
    return record


def create_activity(request, data, request_id):
    workspace = request.api_workspace
    job, company, contacts = links_for(data, workspace)
    if not (job or company or contacts):
        raise invalid({'company_id': ['Supply at least one of company_id, job_id, or contact_ids.']})
    if data.get('outreach_stage') and data.get('networking_type') != 'hiring_team_outreach':
        raise invalid({'outreach_stage': ['Requires networking_type = hiring_team_outreach.']})
    task = related('tasks', data.get('completed_task_id'), workspace, 'completed_task_id')
    occurred_at = data.get('occurred_at', timezone.now())
    data['occurred_at'] = occurred_at
    if task:
        if task.status in ('completed', 'cancelled') or Activity.objects.filter(completed_task=task).exists():
            raise ApiError(409, 'task_conflict', 'The task is already completed, cancelled, or linked to an activity.')
        claimed = Task.objects.filter(pk=task.pk, status=task.status).update(
            status='completed', completed_at=occurred_at, updated_at=timezone.now())
        if not claimed:
            raise ApiError(409, 'task_conflict', 'The task changed; reload it before trying again.')
        task.refresh_from_db()
        audit(request, request_id, 'task.complete', task)
    record = Activity(workspace=workspace, job=job, company=company, completed_task=task,
        created_by=request.api_token.user, **{k: v for k, v in data.items()
        if k not in ('job_id', 'company_id', 'contact_ids', 'completed_task_id')})
    record.full_clean()
    record.save()
    record.contacts.set(contacts)
    # Job activity dates are query annotations, refreshed on each job read.
    return record, task


def create_task(request, data):
    job, company, contacts = links_for(data, request.api_workspace)
    user = request.api_token.user
    if 'assigned_to_id' in data:
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.filter(pk=data['assigned_to_id'], is_active=True,
            memberships__workspace=request.api_workspace).first()
        if user is None:
            raise invalid({'assigned_to_id': ['Choose an active user in the token workspace.']})
    record = Task(workspace=request.api_workspace, job=job, company=company, assigned_to=user,
        **{k: v for k, v in data.items() if k not in ('job_id', 'company_id', 'contact_ids', 'assigned_to_id')})
    record.full_clean()
    record.save()
    record.contacts.set(contacts)
    return record


def update_activity(record, data, workspace):
    """Correct the activity without replaying task completion or changing jobs."""
    contacts = contacts_for(data, workspace) if 'contact_ids' in data else None
    if 'job_id' in data:
        record.job = related('jobs', data['job_id'], workspace, 'job_id')
        if 'company_id' not in data and record.job:
            record.company = record.job.company
    if 'company_id' in data:
        record.company = related('companies', data['company_id'], workspace, 'company_id')
    for name, value in data.items():
        if name not in ('job_id', 'company_id', 'contact_ids'):
            setattr(record, name, value)
    final_contacts = contacts if contacts is not None else list(record.contacts.all())
    if not (record.job_id or record.company_id or final_contacts):
        raise invalid({'job_id': ['Supply at least one of company_id, job_id, or contact_ids.']})
    if record.outreach_stage and record.networking_type != 'hiring_team_outreach':
        raise invalid({'outreach_stage': ['Requires networking_type = hiring_team_outreach.']})
    record.full_clean()
    record.save()
    if contacts is not None:
        record.contacts.set(contacts)
    return record


def update_task(record, data, workspace):
    contacts = contacts_for(data, workspace) if 'contact_ids' in data else None
    status = data.get('status', record.status)
    if status != record.status:
        record.completed_at = timezone.now() if status == 'completed' else None
    for name, value in data.items():
        if name != 'contact_ids':
            setattr(record, name, value)
    record.full_clean()
    record.save()
    if contacts is not None:
        record.contacts.set(contacts)
    return record


def create_contact(request, data, request_id):
    workspace = request.api_workspace
    company = related('companies', data['company_id'], workspace, 'company_id')
    job = related('jobs', data.get('job_id'), workspace, 'job_id')
    if job and 'job_role' not in data:
        raise invalid({'job_role': ['Required when job_id is supplied. Allowed values: ' + ', '.join(JobContact.Role.values)]})
    if not job and 'job_role' in data:
        raise invalid({'job_id': ['Required when job_role is supplied.']})
    query = Q(first_name__iexact=data['first_name'], last_name__iexact=data['last_name'], company=company)
    for name in ('email', 'linkedin_url'):
        if data.get(name):
            query |= Q(**{f'{name}__iexact': data[name].rstrip('/') if name == 'linkedin_url' else data[name]})
            if name == 'linkedin_url':
                query |= Q(linkedin_url__iexact=data[name].rstrip('/') + '/')
    existing = scoped_query('contacts', workspace).filter(query).first()
    if existing:
        duplicate('contact_id', existing)
    record = Contact(workspace=workspace, company=company,
        **{k: v for k, v in data.items() if k not in ('company_id', 'job_id', 'job_role')})
    record.full_clean()
    record.save()
    if job:
        link = JobContact.objects.create(job=job, contact=record, role=data['job_role'])
        audit(request, request_id, 'job_contact.link', link)
    return record


def link_job_contact(workspace, data):
    job = related('jobs', data['job_id'], workspace, 'job_id')
    contact = related('contacts', data['contact_id'], workspace, 'contact_id')
    record, created = JobContact.objects.get_or_create(job=job, contact=contact, defaults={'role': data['role'], 'notes': data.get('notes', '')})
    if not created:
        record.role = data['role']
        if 'notes' in data:
            record.notes = data['notes']
        record.save()
    return record, created


def create_exploring(workspace, data):
    if data.get('salary_min') is not None and data.get('salary_max') is not None and data['salary_min'] > data['salary_max']:
        raise invalid({'salary_max': ['Must be at least salary_min.']})
    existing = SavedJob.objects.filter(workspace=workspace).filter(
        Q(url_key=normalized_url(data['job_url'])) |
        Q(job_title__iexact=data['title'], company_name__iexact=data['company_name'])).first()
    if existing:
        duplicate('saved_job_id', existing)
    existing = matching_jobs(workspace, data['job_url']).first() or JobOpportunity.objects.filter(
        workspace=workspace, title__iexact=data['title'], company__name__iexact=data['company_name']).first()
    if existing:
        duplicate('job_id', existing)
    notes = [data['notes']] if data.get('notes') else []
    labels = {'job_description': 'Job description', 'location': 'Location', 'remote_type': 'Remote type'}
    for field, label in labels.items():
        if data.get(field):
            notes.append(f'{label}: {data[field]}')
    if data.get('salary_min') is not None or data.get('salary_max') is not None:
        notes.append(f"Base salary ({data.get('currency', 'USD')}): {data.get('salary_min') if data.get('salary_min') is not None else 'unspecified'} – {data.get('salary_max') if data.get('salary_max') is not None else 'unspecified'}")
    elif 'currency' in data:
        notes.append(f"Currency: {data['currency']}")
    record = SavedJob(workspace=workspace, job_title=data['title'], company_name=data['company_name'],
        url=data['job_url'], interest=data.get('interest', 'medium'), notes='\n\n'.join(notes), status='exploring')
    # save() derives url_key; compute it before full_clean's uniqueness check.
    record.url_key = normalized_url(record.url)
    record.full_clean()
    record.save()
    return record


def update_saved_contact(request, record, data, request_id):
    workspace = request.api_workspace
    if data.get('status') == 'converted':
        reviewed = {**data,
            'existing_contact': related('contacts', data.get('existing_contact_id'), workspace, 'existing_contact_id'),
            'company': related('companies', data.get('company_id'), workspace, 'company_id')}
        entry, created = contact_exploring.convert(workspace=workspace, identifier=record.pk, data=reviewed)
        if created:
            audit(request, request_id, 'contact.create', entry.converted_contact)
        return entry
    conversion_only = {'existing_contact_id', 'company_id', 'new_company_name', 'relationship_type', 'phone'} & data.keys()
    if conversion_only:
        raise invalid({name: ['Only available when status=converted.'] for name in conversion_only})
    if 'status' in data:
        if len(data) != 1:
            raise invalid({'status': ['Change status separately from editing the saved details.']})
        return contact_exploring.change_status(workspace=workspace, identifier=record.pk, status=data['status'])
    if record.status != 'exploring':
        raise ApiError(409, 'state_conflict', 'Only Exploring contacts can be edited.')
    return contact_exploring.save_entry(workspace=workspace, identifier=record.pk, data=data)


def write_record(request, resource, pk, request_id):
    reject_query_params(request)
    write_source(request)
    data = validate_payload(resource, request.method, parse_json_body(request))
    workspace = request.api_workspace
    status, completed = 201 if request.method == 'POST' else 200, None
    try:
        with transaction.atomic():
            # A first WRITE serializes duplicate checks/partial updates on SQLite too.
            Workspace.objects.filter(pk=workspace.pk).update(name=F('name'))
            if pk is not None:
                try:
                    identifier = UUID(pk)
                except (ValueError, TypeError):
                    raise not_found() from None
                record = scoped_query(resource, workspace).filter(pk=identifier).first()
                if record is None:
                    raise not_found()
                if resource == 'saved-contacts':
                    record = update_saved_contact(request, record, data, request_id)
                elif resource == 'jobs':
                    record = update_job(record, data)
                elif resource == 'activities':
                    record = update_activity(record, data, workspace)
                else:
                    record = update_task(record, data, workspace)
            elif resource == 'saved-contacts':
                record = contact_exploring.save_entry(workspace=workspace, data=data)
            elif resource == 'activities':
                record, completed = create_activity(request, data, request_id)
            elif resource == 'tasks':
                record = create_task(request, data)
            elif resource == 'contacts':
                record = create_contact(request, data, request_id)
            elif resource == 'job-contacts':
                record, created = link_job_contact(workspace, data)
                status = 201 if created else 200
            else:
                record = create_exploring(workspace, data)
            entity = {'activities': 'activity', 'saved-jobs': 'saved_job', 'saved-contacts': 'saved_contact', 'job-contacts': 'job_contact'}.get(resource, resource.rstrip('s'))
            action = entity + ('.update' if pk else '.create')
            audit(request, request_id, action, record)
            result = saved(resource, record, workspace)
            if resource == 'activities' and request.method == 'POST':
                result = {'activity': result, 'completed_task': saved('tasks', completed, workspace) if completed else None}
    except contact_exploring.DuplicateSavedContact as error:
        duplicate('saved_contact_id', error.record)
    except ValidationError as error:
        fields = validation_fields(error)
        if resource == 'saved-contacts':
            for source, target in (('existing_contact', 'existing_contact_id'), ('company', 'company_id')):
                if source in fields:
                    fields[target] = fields.pop(source)
        raise invalid(fields) from None
    except IntegrityError:
        raise ApiError(409, 'write_conflict', 'A related record changed or a duplicate was created; reload before retrying.') from None
    return status, result, {'Location': api_url(resource, record)} if status == 201 else {}, record.pk
