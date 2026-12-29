from datetime import datetime, time, timedelta
from uuid import UUID

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Case, F, IntegerField, Prefetch, Q, Value, When
from django.utils import timezone

from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity
from jobs.queries import with_inactivity
from outbound_email.models import OutboundEmail
from tasks.models import Task
from .authentication import ApiError
from .resources import RESOURCES

RELATIONS = {'company': Company, 'contact': Contact, 'job': JobOpportunity, 'task': Task, 'user': get_user_model()}


def not_found():
    return ApiError(404, 'not_found', 'The requested resource or page is unavailable.')


def invalid(fields):
    return ApiError(400, 'invalid_parameters', 'One or more parameters are invalid.', fields)


def scoped_query(resource, workspace):
    config = RESOURCES[resource]
    qs = config['model'].objects.all()
    if resource == 'job-contacts':
        return qs.filter(job__workspace=workspace, contact__workspace=workspace).select_related('job', 'contact')
    qs = qs.filter(workspace=workspace)
    # Fail closed even for inconsistent records written outside validated UI flows.
    for relation in ('company', 'job'):
        if hasattr(config['model'], relation):
            qs = qs.filter(Q(**{f'{relation}__isnull': True}) | Q(**{f'{relation}__workspace': workspace}))
            qs = qs.select_related(relation)
    if resource == 'documents':
        qs = qs.select_related('job')
    if resource == 'saved-jobs':
        qs = qs.filter(Q(promoted_job__isnull=True) | Q(promoted_job__workspace=workspace))
    if resource == 'saved-contacts':
        qs = qs.filter(Q(converted_contact__isnull=True) | Q(converted_contact__workspace=workspace))
    if resource == 'jobs':
        qs = with_inactivity(qs, workspace)
    if resource in ('activities', 'tasks'):
        qs = qs.prefetch_related(Prefetch('contacts', queryset=Contact.objects.filter(workspace=workspace).order_by('id'), to_attr='api_contacts'))
    if resource == 'tasks':
        qs = qs.filter(assigned_to__memberships__workspace=workspace)
    if resource == 'activities':
        qs = qs.filter(Q(completed_task__isnull=True) | Q(completed_task__workspace=workspace))
    if resource == 'email-drafts':
        qs = qs.filter(
            status=OutboundEmail.Status.DRAFT,
            purpose=OutboundEmail.Purpose.OUTREACH,
        ).filter(
            Q(contact__isnull=True) | Q(contact__workspace=workspace),
        ).filter(
            Q(completed_task__isnull=True) | Q(completed_task__workspace=workspace),
        ).select_related('contact', 'completed_task')
    return qs


def scoped_identifier(kind, raw, workspace):
    try:
        identifier = UUID(raw)
    except (ValueError, TypeError, AttributeError):
        raise not_found() from None
    model = RELATIONS[kind]
    lookup = {'memberships__workspace': workspace} if kind == 'user' else {'workspace': workspace}
    if not model.objects.filter(pk=identifier, **lookup).exists():
        raise not_found()
    return identifier


def parse_params(request, resource, workspace, *, detail=False, summary=False):
    config = RESOURCES.get(resource, {})
    definitions = {} if detail or summary else {'page': forms.IntegerField(min_value=1), 'page_size': forms.IntegerField(min_value=1, max_value=100)}
    if not detail and not summary:
        if config['search']:
            definitions['q'] = forms.CharField(max_length=200, required=False)
        if config['ordering']:
            choices = [(name, name) for field in config['ordering'] for name in (field, '-' + field)]
            definitions['ordering'] = forms.ChoiceField(choices=choices)
        for name, kind in config['filters'].items():
            if kind is bool:
                definitions[name] = forms.ChoiceField(choices=[('true', 'true'), ('false', 'false')])
            elif kind == 'date':
                definitions[name] = forms.RegexField(r'^\d{4}-\d{2}-\d{2}$')
            elif isinstance(kind, str) and kind in RELATIONS:
                definitions[name] = forms.UUIDField()
            else:
                choices = kind.choices if hasattr(kind, 'choices') else [(v, v) if isinstance(v, str) else v for v in kind]
                # Blank codes are real stored values for optional enum fields.
                permits_blank = name in {field.name for field in config['model']._meta.fields} and config['model']._meta.get_field(name).blank
                if permits_blank:
                    choices = [('', '')] + list(choices)
                definitions[name] = forms.ChoiceField(choices=choices, required=not permits_blank)
    values, errors = {}, {}
    for name in request.GET:
        if name not in definitions:
            errors[name] = ['priority was renamed to interest.'] if resource in ('jobs', 'saved-jobs') and name == 'priority' else ['Unknown parameter.']
            continue
        if len(request.GET.getlist(name)) != 1:
            errors[name] = ['Supply this parameter once.']
            continue
        if resource in ('jobs', 'saved-jobs') and name == 'ordering' and request.GET[name].lstrip('-') == 'priority':
            errors[name] = ['priority ordering was renamed to interest.']
            continue
        if resource == 'jobs' and name == 'status' and request.GET[name] in ('networking', 'applied_working', 'rejected', 'withdrawn'):
            old = request.GET[name]
            replacements = {
                'applied_working': "'applied' with outreach_plan 'full_sequence'",
                'networking': "'identified' with networking_status to track network progress",
                'rejected': "'closed'",
                'withdrawn': "'closed'",
            }
            errors[name] = [f"status '{old}' was retired; use {replacements[old]}."]
            continue
        try:
            value = definitions[name].clean(request.GET[name])
            if config.get('filters', {}).get(name) == 'date':
                value = forms.DateField(input_formats=['%Y-%m-%d']).clean(value)
                # Leave space for the inclusive range's next midnight.
                if value.year < 2 or value.year > 9998:
                    raise forms.ValidationError('Choose a date between years 0002 and 9998.')
            values[name] = value
        except forms.ValidationError as error:
            errors[name] = error.messages
    for start, end in (('date_from', 'date_to'), ('due_from', 'due_to')):
        if start in values and end in values and values[start] > values[end]:
            errors[end] = ['End date must not precede start date.']
    if errors:
        raise invalid(errors)
    for name, kind in config.get('filters', {}).items():
        if name in values and isinstance(kind, str) and kind in RELATIONS:
            values[name] = scoped_identifier(kind, str(values[name]), workspace)
    return values


def filtered_query(resource, workspace, params):
    qs = scoped_query(resource, workspace)
    config = RESOURCES[resource]
    for term in params.get('q', '').split():
        lookup = Q()
        for field in config['search']:
            lookup |= Q(**{f'{field}__icontains': term})
        qs = qs.filter(lookup)
    for name, value in params.items():
        if name in ('q', 'page', 'page_size', 'ordering', 'view'):
            continue
        if name in ('active', 'inactive'):
            if name == 'active':
                active = Q(status__in=JobOpportunity.ACTIVE_STATUSES)
                qs = qs.filter(active if value == 'true' else ~active)
            else:
                qs = qs.filter(is_inactive=value == 'true')
        elif name == 'contact_id':
            qs = qs.filter(**{'contact_id' if resource in ('job-contacts', 'email-drafts') else 'contacts__id': value})
        elif name == 'job_id' and resource == 'contacts':
            qs = qs.filter(jobs__id=value, jobs__workspace=workspace)
        elif name == 'company_id' and resource in ('activities', 'tasks'):
            qs = qs.filter(Q(company_id=value) | Q(job__company_id=value))
        elif name.startswith('date_'):
            end = name == 'date_to'
            day = value + timedelta(days=1) if end else value
            boundary = timezone.make_aware(datetime.combine(day, time.min))
            qs = qs.filter(**{'occurred_at__lt' if end else 'occurred_at__gte': boundary})
        elif name.startswith('due_') and name in ('due_from', 'due_to'):
            qs = qs.filter(**{'due_date__gte' if name == 'due_from' else 'due_date__lte': value})
        else:
            qs = qs.filter(**{name: value})
    if resource == 'tasks':
        view = params.get('view', 'all')
        today = timezone.localdate()
        if view == 'completed':
            qs = qs.filter(status='completed')
        elif view != 'all':
            qs = qs.filter(status='open')
            if view == 'overdue':
                qs = qs.filter(due_date__lt=today)
            elif view == 'today':
                qs = qs.filter(due_date=today)
            elif view == 'upcoming':
                qs = qs.filter(due_date__gt=today, due_date__lte=today + timedelta(days=7))
            elif view == 'unscheduled':
                qs = qs.filter(due_date__isnull=True)
    ordering = params.get('ordering', config['default'])
    descending, field = ordering.startswith('-'), ordering.lstrip('-')
    if field in ('priority', 'interest'):
        qs = qs.annotate(api_rank=Case(When(**{field: 'low', 'then': Value(0)}), When(**{field: 'medium', 'then': Value(1)}), default=Value(2), output_field=IntegerField()))
        field = 'api_rank'
    expression = F(field).desc(nulls_last=True) if descending else F(field).asc(nulls_last=True)
    return qs.distinct().order_by(expression, 'id')
