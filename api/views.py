import logging
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.paginator import EmptyPage, Paginator
from django.db.models import Count
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from dashboard.queries import job_counts, task_counts
from jobs.models import JobOpportunity
from core.history import merge_history
from .authentication import ApiError, authenticate, require_scope
from .drafts import create_email_draft, update_email_draft
from .documents import document_response
from .models import CRM_WRITE_SCOPE, DOCUMENTS_READ_SCOPE, EMAIL_DRAFTS_WRITE_SCOPE, READ_SCOPE
from .writes import write_record, WRITE_OPERATIONS
from .queries import filtered_query, not_found, parse_params, scoped_identifier, scoped_query
from .serialization import scalar, serialize

logger = logging.getLogger('api.access')


def summary(workspace):
    today = timezone.localdate()
    tasks, jobs = task_counts(workspace, today=today), job_counts(workspace)
    # Scoped API queries also fail closed for inconsistent legacy relationships.
    entries = merge_history(scoped_query('activities', workspace),
        scoped_query('tasks', workspace).filter(status='completed'), limit=11)
    recent = []
    for entry in entries[:10]:
        completed = bool(getattr(entry, 'is_completed_task', False))
        recent.append({'source_type': 'completed_task' if completed else 'activity',
            'id': str(entry.pk), 'subject': entry.subject, 'occurred_at': scalar(entry.occurred_at),
            'company_id': scalar(entry.company_id), 'job_id': scalar(entry.job_id),
            'api_url': f'/api/v1/{"tasks" if completed else "activities"}/{entry.pk}/',
            'web_url': entry.get_absolute_url()})
    breakdowns = {}
    for field in ('status', 'interest', 'outreach_plan', 'networking_status'):
        counts = dict(JobOpportunity.objects.filter(workspace=workspace).values_list(field).annotate(total=Count('pk')))
        breakdowns['jobs_by_' + field] = {value: counts.get(value, 0) for value, _ in JobOpportunity._meta.get_field(field).choices}
    return {'generated_at': scalar(timezone.now()), 'timezone': settings.TIME_ZONE,
        'today': scalar(today), 'upcoming_end': scalar(today + timedelta(days=7)),
        'inactivity_days': settings.JOB_INACTIVITY_DAYS,
        'counts': {**breakdowns, 'active_jobs': jobs['active'], 'inactive_jobs': jobs['inactive'],
            'overdue_tasks': tasks['overdue'], 'due_today_tasks': tasks['due_today'],
            'upcoming_tasks': tasks['upcoming'], 'unscheduled_open_tasks': tasks['unscheduled']},
        'recent_history': recent, 'recent_history_limit': 10, 'recent_history_has_more': len(entries) > 10}


def collection(request, resource, params, *, job_id=None):
    qs = filtered_query(resource, request.api_workspace, params)
    if job_id is not None:
        identifier = scoped_identifier('job', job_id, request.api_workspace)
        qs = qs.filter(job_id=identifier)
    paginator = Paginator(qs, params.get('page_size', 25))
    try:
        page = paginator.page(params.get('page', 1))
    except EmptyPage:
        raise not_found() from None
    def link(number):
        query = request.GET.copy()
        query['page'], query['page_size'] = str(number), str(page.paginator.per_page)
        return f'{request.path}?{query.urlencode()}'
    return {'count': paginator.count, 'page': page.number, 'page_size': paginator.per_page,
        'next': link(page.next_page_number()) if page.has_next() else None,
        'previous': link(page.previous_page_number()) if page.has_previous() else None,
        'results': [serialize(resource, record) for record in page]}


def allowed_methods_for(resource, pk):
    if resource == 'email-drafts':
        return ('GET', 'HEAD', 'PATCH') if pk is not None else ('GET', 'HEAD', 'POST')
    method = 'PATCH' if pk is not None else 'POST'
    if (resource, method) in WRITE_OPERATIONS:
        return ('GET', 'HEAD', method)
    return ('GET', 'HEAD')


@csrf_exempt
def endpoint(request, resource=None, pk=None, job_id=None, unknown=None, document_action=None):
    """Scoped API boundary; never accepts session auth or triggers email sending."""
    started, request_id = time.monotonic(), str(uuid.uuid4())
    route = f'documents-{document_action}' if document_action else resource or 'unknown'
    status = 200
    extra_headers = {}
    resource_id = None
    response = None
    allowed = allowed_methods_for(resource, pk)
    try:
        authenticate(request)
        if request.method not in allowed:
            raise ApiError(405, 'method_not_allowed', f'Only {", ".join(allowed)} are supported.')
        if resource is None:
            require_scope(request, READ_SCOPE)
            raise not_found()
        if request.method in ('POST', 'PATCH') and resource != 'email-drafts':
            require_scope(request, CRM_WRITE_SCOPE)
            status, data, extra_headers, resource_id = write_record(request, resource, pk, request_id)
        elif request.method == 'POST':
            require_scope(request, EMAIL_DRAFTS_WRITE_SCOPE)
            status, data, extra_headers, resource_id = create_email_draft(request, request_id)
        elif request.method == 'PATCH':
            require_scope(request, EMAIL_DRAFTS_WRITE_SCOPE)
            status, data, extra_headers, resource_id = update_email_draft(request, pk, request_id)
        else:
            require_scope(request, DOCUMENTS_READ_SCOPE if document_action else READ_SCOPE)
            params = parse_params(request, resource, request.api_workspace, detail=pk is not None, summary=resource == 'summary')
            if resource == 'summary':
                data = summary(request.api_workspace)
            elif pk is not None:
                try:
                    identifier = uuid.UUID(pk)
                except (ValueError, TypeError):
                    raise not_found() from None
                record = scoped_query(resource, request.api_workspace).filter(pk=identifier).first()
                if record is None:
                    raise not_found()
                if document_action:
                    resource_id = str(record.pk)
                    result = document_response(record, document_action, head=request.method == 'HEAD')
                    if document_action == 'download':
                        response = result
                    else:
                        data = result
                else:
                    data = serialize(resource, record, detail=True)
            else:
                data = collection(request, resource, params, job_id=job_id)
    except ApiError as error:
        status = error.status
        data = {'error': {'code': error.code, 'message': error.message, 'fields': error.fields}, 'request_id': request_id}
    except Exception as error:
        # Log only route/credential metadata, never SQL, private inputs, or bodies.
        status = 500
        logger.error('request_id=%s method=%s route=%s error_type=%s', request_id, request.method, route, type(error).__name__)
        data = {'error': {'code': 'internal_error', 'message': 'An unexpected error occurred.', 'fields': {}}, 'request_id': request_id}
    if response is None:
        response = JsonResponse(data, status=status)
    response['Cache-Control'] = 'no-store'
    response['X-Request-ID'] = request_id
    for header, value in extra_headers.items():
        response[header] = value
    if status == 401:
        response['WWW-Authenticate'] = 'Bearer realm="jobcrm-api"'
    if status == 405:
        response['Allow'] = ', '.join(allowed)
    if request.method == 'HEAD' and not response.streaming:
        response.content = b''
    token = getattr(request, 'api_token', None)
    logger.info('request_id=%s method=%s route=%s status=%s duration_ms=%.2f token_id=%s resource_id=%s',
        request_id, request.method, route, status, (time.monotonic() - started) * 1000,
        token.pk if token else '-', resource_id or '-')
    return response
