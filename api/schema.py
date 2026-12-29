"""Generate the checked-in OpenAPI contract from explicit public declarations."""
from django.db import models
from outreach.choices import Stage
from outreach.models import OutreachSequence
from .drafts import MAX_BODY_CHARS, MAX_RECIPIENT_CHARS, MAX_SUBJECT_CHARS
from .pdf_worker import MAX_PAGES, MAX_TEXT_CHARS
from .resources import RESOURCES, fields_for
from .writes import WRITE_OPERATIONS, input_field


def property_schema(resource, name):
    if name == 'outreach_sequences':
        return {
            'type': 'array',
            'description': 'Outreach sequences for this job or contact. Use effective_status and is_ended for current state; outreach_plan and networking_status are independent job fields. Ended sequences have no next_stage.',
            'items': object_schema({
                'id': {'type': 'string', 'format': 'uuid'},
                'contact_id': {'type': 'string', 'format': 'uuid'},
                'job_id': {'type': 'string', 'format': 'uuid', 'nullable': True},
                'status': {'type': 'string', 'enum': list(OutreachSequence.Status.values)},
                'effective_status': {'type': 'string', 'enum': [*OutreachSequence.Status.values, 'paused']},
                'status_label': {'type': 'string'},
                'is_ended': {'type': 'boolean'},
                'status_note': {'type': 'string'},
                'touch_count': {'type': 'integer', 'minimum': 0},
                'next_stage': {'type': 'string', 'enum': [Stage.TOUCH_2, Stage.TOUCH_3], 'nullable': True},
                'updated_at': {'type': 'string', 'format': 'date-time'},
                'web_url': {'type': 'string'},
            }),
        }
    if resource == 'email-drafts' and name == 'status':
        return {'type': 'string', 'enum': ['draft']}
    special = {
        'api_url': {'type': 'string', 'description': 'Relative API resource path; documents link to their metadata collection.'},
        'web_url': {'type': 'string', 'description': 'Relative path to the authorized CRM browser page.'},
        'edit_url': {'type': 'string', 'nullable': True, 'description': 'Relative path to the authorized CRM draft edit page, or null if the contact was deleted.'},
        'download_url': {'type': 'string', 'description': 'Relative authenticated API download path; requires documents:read.'},
        'text_url': {'type': 'string', 'description': 'Relative authenticated PDF text extraction path; requires documents:read. Non-PDF files return 415.'},
        'contact_ids': {'type': 'array', 'items': {'type': 'string', 'format': 'uuid'}},
        'last_activity_at': {'type': 'string', 'format': 'date-time', 'nullable': True},
        'last_relevant_at': {'type': 'string', 'format': 'date-time'},
        'is_inactive': {'type': 'boolean'},
    }
    if name in special:
        return special[name]
    field = RESOURCES[resource]['model']._meta.get_field(name[:-3] if name.endswith('_id') else name)
    if isinstance(field, (models.UUIDField, models.ForeignKey)):
        result = {'type': 'string', 'format': 'uuid'}
    elif isinstance(field, models.DateTimeField):
        result = {'type': 'string', 'format': 'date-time'}
    elif isinstance(field, models.DateField):
        result = {'type': 'string', 'format': 'date'}
    elif isinstance(field, models.DecimalField):
        result = {'type': 'string', 'pattern': r'^\d+\.\d{2}$', 'description': 'Exact decimal amount.'}
    elif isinstance(field, models.IntegerField):
        result = {'type': 'integer'}
        if isinstance(field, models.PositiveIntegerField):
            result['minimum'] = 0
    else:
        result = {'type': 'string'}
        if field.max_length:
            result['maxLength'] = field.max_length
    if field.choices:
        result['enum'] = list(dict.fromkeys(([""] if field.blank else []) + [value for value, _ in field.choices]))
    if field.null:
        result['nullable'] = True
    return result


def object_schema(properties):
    return {'type': 'object', 'required': list(properties), 'properties': properties, 'additionalProperties': False}


def parameter_schema(config, name, kind):
    if kind is bool:
        return {'type': 'string', 'enum': ['true', 'false']}
    if kind == 'date':
        return {'type': 'string', 'format': 'date', 'description': 'Inclusive local calendar date; years 0002–9998.'}
    if isinstance(kind, str) and kind in ('company', 'job', 'contact', 'task', 'user'):
        return {'type': 'string', 'format': 'uuid', 'description': 'Must resolve in the authorized workspace.'}
    choices = kind.choices if hasattr(kind, 'choices') else [(v, v) if isinstance(v, str) else v for v in kind]
    values = [value for value, _ in choices]
    fields = {field.name: field for field in config['model']._meta.fields}
    if name in fields and fields[name].blank:
        values.insert(0, '')
    return {'type': 'string', 'enum': list(dict.fromkeys(values))}


def build_schema():
    schemas = {}
    error = object_schema({'error': object_schema({'code': {'type': 'string'}, 'message': {'type': 'string'},
        'fields': {'type': 'object', 'additionalProperties': {'type': 'array', 'items': {'type': 'string'}}}}), 'request_id': {'type': 'string', 'format': 'uuid'}})
    schemas['Error'] = error
    paths = {}
    def responses(schema, *, allow='GET and HEAD'):
        result = {'200': {'description': 'Success', 'headers': {'X-Request-ID': {'schema': {'type': 'string', 'format': 'uuid'}},
            'Cache-Control': {'schema': {'type': 'string', 'enum': ['no-store']}}}, 'content': {'application/json': {'schema': schema}}}}
        for code, description in [('400', 'Invalid parameters'), ('401', 'Invalid credentials; Bearer challenge included'), ('403', 'Credential lacks authorization or required scope'), ('404', 'Resource or page unavailable'), ('405', f'Only {allow} allowed'), ('500', 'Unexpected server error'), ('503', 'Recovery in progress or interrupted; retry after the Retry-After interval')]:
            result[code] = {'description': description, 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}}
        return result
    def operation(path, name, schema, params, description, *, allow='GET and HEAD'):
        response = responses(schema, allow=allow)
        paths[path] = {'get': {'operationId': name, 'description': description, 'parameters': params, 'responses': response},
            'head': {'operationId': name + 'Head', 'description': 'GET status and headers without a response body.', 'parameters': params,
                     'responses': {code: {key: value for key, value in item.items() if key != 'content'} for code, item in response.items()}}}
    def parameter(name, schema, location='query'):
        return {'name': name, 'in': location, 'required': location == 'path', 'schema': schema}
    for resource, config in RESOURCES.items():
        key = resource.replace('-', '_')
        for detail in (False, True):
            suffix = 'Detail' if detail else 'ListItem'
            schemas[key + suffix] = object_schema({name: property_schema(resource, name) for name in fields_for(resource, detail)})
        params = [parameter('page', {'type': 'integer', 'minimum': 1, 'default': 1}),
            parameter('page_size', {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 25})]
        if config['search']:
            params.append(parameter('q', {'type': 'string', 'maxLength': 200,
                'description': 'Whitespace terms ANDed; each term ORed across: ' + ', '.join(config['search'])}))
        if config['ordering']:
            params.append(parameter('ordering', {'type': 'string', 'default': config['default'],
                'enum': [name for field in config['ordering'] for name in (field, '-' + field)],
                'description': 'Ascending UUID tie breaker. Null dates last. Priority ascending: low, medium, high.'}))
        for name, kind in config['filters'].items():
            params.append(parameter(name, parameter_schema(config, name, kind)))
        path = f'/{resource}/'
        if resource == 'documents':
            path = '/jobs/{job_id}/documents/'
            params.insert(0, parameter('job_id', {'type': 'string', 'format': 'uuid'}, 'path'))
        envelope = object_schema({'count': {'type': 'integer', 'minimum': 0}, 'page': {'type': 'integer', 'minimum': 1},
            'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 100},
            'next': {'type': 'string', 'nullable': True}, 'previous': {'type': 'string', 'nullable': True},
            'results': {'type': 'array', 'maxItems': 100, 'items': {'$ref': f'#/components/schemas/{key}ListItem'}}})
        list_allow = 'GET, HEAD, and POST' if resource == 'email-drafts' or (resource, 'POST') in WRITE_OPERATIONS else 'GET and HEAD'
        operation(path, key + 'List', envelope, params,
            'All records by default. Filters intersect. Unknown/repeated parameters are rejected. '
            'Company activity/task filters include direct company links and company jobs, without duplicates. '
            'Pagination is a live view; concurrent edits may move records between pages. See docs/api.md for date and view semantics.',
            allow=list_allow)
        if resource != 'documents':
            detail_allow = 'GET, HEAD, and PATCH' if resource == 'email-drafts' or (resource, 'PATCH') in WRITE_OPERATIONS else 'GET and HEAD'
            operation(path + '{id}/', key + 'Detail', {'$ref': f'#/components/schemas/{key}Detail'},
                [parameter('id', {'type': 'string', 'format': 'uuid'}, 'path')],
                'Full details, including stored long text. Query parameters are rejected.',
                allow=detail_allow)

    schemas['DocumentText'] = object_schema({
        **{name: property_schema('documents', name) for name in fields_for('documents')},
        'text': {'type': 'string', 'maxLength': MAX_TEXT_CHARS},
        'page_count': {'type': 'integer', 'minimum': 1, 'maximum': MAX_PAGES},
        'empty_page_numbers': {'type': 'array', 'items': {'type': 'integer', 'minimum': 1}},
        'extraction_method': {'type': 'string', 'enum': ['pypdf']},
        'warnings': {'type': 'array', 'items': {'type': 'string'}},
    })
    document_params = [parameter('id', {'type': 'string', 'format': 'uuid'}, 'path')]
    operation('/documents/{id}/text/', 'documentText', {'$ref': '#/components/schemas/DocumentText'},
        document_params, 'Read PDF text locally with pypdf. Requires documents:read (crm:read alone is insufficient). '
        'No OCR. Rejects encrypted/unreadable PDFs and PDFs without extractable text. '
        'Limits: 20 MiB input, 100 pages, 100000 text characters, 8 MiB decoded content per page, 15 seconds wall time, '
        '10 seconds CPU, and 512 MiB address space on Linux. No silent truncation. Empty pages are reported. '
        'HEAD performs the same validation/extraction, returning status and headers without a body. No query parameters.')
    for code, description in [('413', 'Extraction limit exceeded'), ('415', 'Only PDF text extraction is supported'),
            ('422', 'Encrypted, invalid, or textless PDF')]:
        paths['/documents/{id}/text/']['get']['responses'][code] = {
            'description': description, 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}}
        paths['/documents/{id}/text/']['head']['responses'][code] = {'description': description}
    operation('/documents/{id}/download/', 'documentDownload', {}, document_params,
        'Download the original attachment verbatim. Requires documents:read. GET and HEAD only. No query parameters. '
        'Storage paths are never returned; no public media URLs are created.')
    download = paths['/documents/{id}/download/']['get']['responses']['200']
    download['content'] = {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}}
    download['headers']['Content-Disposition'] = {'schema': {'type': 'string'}, 'description': 'Attachment with original filename.'}
    download['headers']['Content-Length'] = {'schema': {'type': 'integer', 'minimum': 0}}
    paths['/documents/{id}/download/']['head']['responses']['200']['headers'] = download['headers']

    stage_enum = ['', *Stage.values]
    draft_shared_props = {
        'subject': {'type': 'string', 'minLength': 1, 'maxLength': MAX_SUBJECT_CHARS, 'description': 'Single-line subject (no CR/LF).'},
        'body': {'type': 'string', 'minLength': 1, 'maxLength': MAX_BODY_CHARS, 'description': 'Plain-text body without duplicating the configured CRM signature.'},
        'recipient': {'type': 'string', 'maxLength': MAX_RECIPIENT_CHARS, 'description': 'Optional recipient email override; defaults to contact.email on create, empty string permitted.'},
        'job_id': {'type': 'string', 'format': 'uuid', 'nullable': True, 'description': 'Optional opportunity linked to the contact via JobContact in the same workspace.'},
        'completed_task_id': {'type': 'string', 'format': 'uuid', 'nullable': True, 'description': 'Optional open or paused task in the workspace to mark completed and link to the logged activity when the email is sent from the CRM UI.'},
        'outreach_stage': {'type': 'string', 'enum': stage_enum, 'description': 'Optional outreach stage.'},
    }
    schemas['email_draftsCreateRequest'] = {
        'type': 'object',
        'required': ['contact_id', 'subject', 'body'],
        'properties': {'contact_id': {'type': 'string', 'format': 'uuid', 'description': 'Required contact UUID in the authorized workspace.'}, **draft_shared_props},
        'additionalProperties': False,
    }
    schemas['email_draftsUpdateRequest'] = {
        'type': 'object',
        'required': ['revision'],
        'properties': {'revision': {'type': 'integer', 'minimum': 1, 'description': 'Current draft revision for optimistic concurrency.'}, **draft_shared_props},
        'additionalProperties': False,
    }
    draft_detail_ref = {'$ref': '#/components/schemas/email_draftsDetail'}
    write_errors = {
        '400': {'description': 'Invalid JSON or validation errors', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '401': {'description': 'Invalid credentials; Bearer challenge included', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '403': {'description': 'Credential lacks email_drafts:write scope or workspace authorization', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '404': {'description': 'Draft or related contact/job unavailable in workspace', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '409': {'description': 'Draft revision/state conflict or Idempotency-Key conflict', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '413': {'description': 'Request body exceeds 65536 bytes', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '415': {'description': 'Content-Type must be application/json', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '500': {'description': 'Unexpected server error', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        '503': {'description': 'Recovery in progress or interrupted; retry after the Retry-After interval', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
    }
    standard_headers = {
        'X-Request-ID': {'schema': {'type': 'string', 'format': 'uuid'}},
        'Cache-Control': {'schema': {'type': 'string', 'enum': ['no-store']}},
    }
    paths['/email-drafts/']['post'] = {
        'operationId': 'email_draftsCreate',
        'description': 'Create an outreach email draft (never sends). Requires the email_drafts:write scope. Contact is required; job is optional and must be linked to the contact. Company is derived automatically.',
        'parameters': [{
            'name': 'X-CRM-Source', 'in': 'header', 'required': False,
            'schema': {'type': 'string', 'enum': ['api', 'mcp'], 'default': 'api'},
        }, {
            'name': 'Idempotency-Key', 'in': 'header', 'required': False,
            'description': 'Optional 1–128 printable ASCII key to safely deduplicate retries.',
            'schema': {'type': 'string', 'pattern': r'^[!-~]{1,128}$', 'maxLength': 128},
        }],
        'requestBody': {'required': True, 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/email_draftsCreateRequest'}}}},
        'responses': {
            '201': {'description': 'Draft created', 'headers': {**standard_headers, 'Location': {'schema': {'type': 'string'}}}, 'content': {'application/json': {'schema': draft_detail_ref}}},
            '200': {'description': 'Idempotent replay of an existing draft', 'headers': {**standard_headers, 'Location': {'schema': {'type': 'string'}}, 'Idempotent-Replay': {'schema': {'type': 'string', 'enum': ['true']}}}, 'content': {'application/json': {'schema': draft_detail_ref}}},
            **write_errors,
            '405': {'description': 'Only GET, HEAD, and POST allowed', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        },
    }
    paths['/email-drafts/{id}/']['patch'] = {
        'operationId': 'email_draftsUpdate',
        'description': 'Edit an existing outreach email draft (never sends). Requires the email_drafts:write scope and the current draft revision. Contact is immutable.',
        'parameters': [parameter('id', {'type': 'string', 'format': 'uuid'}, 'path'), {
            'name': 'X-CRM-Source', 'in': 'header', 'required': False,
            'schema': {'type': 'string', 'enum': ['api', 'mcp'], 'default': 'api'},
        }],
        'requestBody': {'required': True, 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/email_draftsUpdateRequest'}}}},
        'responses': {
            '200': {'description': 'Draft updated', 'headers': standard_headers, 'content': {'application/json': {'schema': draft_detail_ref}}},
            **write_errors,
            '405': {'description': 'Only GET, HEAD, and PATCH allowed', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}},
        },
    }

    for (resource, method), (names, required) in WRITE_OPERATIONS.items():
        properties = {}
        for name in names:
            if name == 'notes_mode':
                prop = {'type': 'string', 'enum': ['append', 'replace'], 'default': 'append'}
            elif name == 'contact_ids':
                prop = {'type': 'array', 'items': {'type': 'string', 'format': 'uuid'}}
            else:
                field = input_field(resource, name)
                if name.endswith('_id'):
                    prop = {'type': 'string', 'format': 'uuid'}
                elif name in ('salary_min', 'salary_max'):
                    prop = {'type': 'integer', 'minimum': 0, 'maximum': 999999999999}
                elif isinstance(field, models.DateTimeField):
                    prop = {'type': 'string', 'format': 'date-time', 'description': 'ISO 8601 with an offset; defaults to now.'}
                elif isinstance(field, models.DateField):
                    prop = {'type': 'string', 'format': 'date', 'description': 'YYYY-MM-DD in the server TIME_ZONE.'}
                else:
                    prop = {'type': 'string'}
                    if field.max_length:
                        prop['maxLength'] = field.max_length
                    if field.choices:
                        prop['enum'] = list(dict.fromkeys(([''] if field.blank else []) + [v for v, _ in field.choices]))
                if field.null and name not in required:
                    prop['nullable'] = True
                if name in required and prop['type'] == 'string' and 'format' not in prop:
                    prop['minLength'] = 1
            properties[name] = prop
        key = resource.replace('-', '_')
        action = 'Update' if method == 'PATCH' else 'Create'
        request_name = key + action + 'Request'
        schemas[request_name] = {'type': 'object', 'required': required, 'properties': properties, 'additionalProperties': False}
        result = {'$ref': f'#/components/schemas/{key}Detail'}
        if resource == 'activities' and method == 'POST':
            result = object_schema({'activity': result, 'completed_task': {'allOf': [{'$ref': '#/components/schemas/tasksDetail'}], 'nullable': True}})
        path = f'/{resource}/' + ('{id}/' if method == 'PATCH' else '')
        description = 'Requires crm:write. Returns the full saved record. No sending or deletion. Omitted fields stay unchanged; null clears nullable fields. '
        if resource == 'jobs':
            description += 'Notes append a dated line by default; notes_mode=replace overwrites. Applying fills an empty date_applied unless explicitly supplied. All supported status transitions are allowed. Status, interest, outreach_plan and networking_status are independent and manually controlled. Retired priority/status inputs return 400 with replacements. Title and company are immutable.'
        elif resource == 'saved-jobs':
            description += 'Creates an Exploring SavedJob only, never a CRM Job or Company. Company name is plain text. Posting, salary, currency, location and remote type are appended to existing notes. Status/date_applied/company_id are rejected. Duplicate URL or title/company returns 409 with the existing ID.'
        elif resource == 'saved-contacts':
            description += 'POST saves a person to Exploring only; first_name is required and company_name is plain text. PATCH edits Exploring entries, replaces supplied notes, or changes status separately to dismissed/exploring. Explicit status=converted creates a Contact from saved details plus review overrides, or links existing_contact_id without changing that contact. Conversion optionally uses company_id or creates new_company_name; neither is required. phone and relationship_type are conversion-only. Original saved details are preserved. Repeated conversion returns the same saved result, including converted_contact_id and converted_at. No tasks, activities or outreach sequences are created. Possible existing contacts require explicit selection. Uses existing crm:write scope.'
        elif resource == 'activities':
            description += 'Requires a company, job or contact link. Infers company from job. Outreach stage requires hiring_team_outreach. Direction defaults to outbound and never changes job fields. POST can complete a task atomically and returns both records; completed/cancelled tasks are rejected. PATCH returns the activity, replaces supplied notes/contacts, and never changes tasks; completed_task_id and identity fields are immutable.'
        elif resource == 'tasks':
            description += 'New tasks are open, assigned to the token user, with independent medium priority by default. Company inferred from job. Completion sets completed_at; leaving completed clears it. contact_ids replaces the complete list. Prefer create_activity for sent touches.'
        elif resource == 'contacts':
            description += 'Rejects duplicate email, LinkedIn URL, or name/company with existing ID. job_id requires job_role and creates the association atomically.'
        else:
            description += 'Upserts the job/contact pair, allowing cross-company links. Omitted notes stay unchanged.'
        errors = {code: dict(value) for code, value in write_errors.items()}
        errors['403']['description'] = 'Credential lacks crm:write or workspace authorization'
        errors['404']['description'] = 'Record unavailable in the token workspace'
        errors['409']['description'] = 'Duplicate record (existing ID in fields), task state conflict, or concurrent write conflict'
        errors['405'] = {'description': f'Only GET, HEAD, and {method} allowed', 'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Error'}}}}
        success = {'description': 'Full saved record', 'headers': standard_headers, 'content': {'application/json': {'schema': result}}}
        codes = {'200': success} if method == 'PATCH' else {'201': {**success, 'headers': {**standard_headers, 'Location': {'schema': {'type': 'string'}}}}}
        if resource == 'job-contacts':
            codes['200'] = success
        paths[path][method.lower()] = {'operationId': key + action, 'description': description,
            'parameters': ([parameter('id', {'type': 'string', 'format': 'uuid'}, 'path')] if method == 'PATCH' else []) + [
                {'name': 'X-CRM-Source', 'in': 'header', 'required': False, 'schema': {'type': 'string', 'enum': ['api', 'mcp'], 'default': 'api'}}],
            'requestBody': {'required': True, 'content': {'application/json': {'schema': {'$ref': f'#/components/schemas/{request_name}'}}}},
            'responses': {**codes, **errors}}

    count_names = ('active_jobs', 'inactive_jobs', 'overdue_tasks', 'due_today_tasks', 'upcoming_tasks', 'unscheduled_open_tasks')
    history = object_schema({'source_type': {'type': 'string', 'enum': ['activity', 'completed_task']},
        'id': {'type': 'string', 'format': 'uuid'}, 'subject': {'type': 'string'},
        'occurred_at': {'type': 'string', 'format': 'date-time'},
        'company_id': {'type': 'string', 'format': 'uuid', 'nullable': True},
        'job_id': {'type': 'string', 'format': 'uuid', 'nullable': True},
        'api_url': {'type': 'string'}, 'web_url': {'type': 'string'}})
    summary = object_schema({'generated_at': {'type': 'string', 'format': 'date-time'},
        'timezone': {'type': 'string', 'example': 'America/New_York'}, 'today': {'type': 'string', 'format': 'date'},
        'upcoming_end': {'type': 'string', 'format': 'date'}, 'inactivity_days': {'type': 'integer', 'minimum': 1},
        'counts': object_schema({**{name: {'type': 'integer', 'minimum': 0} for name in count_names},
            **{'jobs_by_' + name: object_schema({value: {'type': 'integer', 'minimum': 0} for value, _ in RESOURCES['jobs']['model']._meta.get_field(name).choices})
               for name in ('status', 'interest', 'outreach_plan', 'networking_status')}}),
        'recent_history': {'type': 'array', 'maxItems': 10, 'items': history},
        'recent_history_limit': {'type': 'integer', 'enum': [10]}, 'recent_history_has_more': {'type': 'boolean'}})
    operation('/summary/', 'todaySummary', summary, [], 'Workspace-wide counts, breakdowns across ALL jobs by status/interest/outreach_plan/networking_status, and at most ten recent activities/completed tasks. No query parameters. Upcoming: tomorrow through seven days ahead, inclusive. Only explicit job activities reset inactivity.')
    return {'openapi': '3.0.3', 'info': {'title': 'jobCRM API', 'version': '1.3.0',
        'description': 'Scoped, workspace-bound integration API: CRM reads (crm:read), CRM and Exploring writes (crm:write), private documents (documents:read), and outreach email drafts (email_drafts:write). No sending, deletion, or Exploring promotion. See docs/api.md.'},
        'servers': [{'url': '/api/v1'}], 'security': [{'bearerAuth': []}], 'paths': paths,
        'components': {'securitySchemes': {'bearerAuth': {'type': 'http', 'scheme': 'bearer', 'description': 'Expiring scoped token issued by create_api_token (crm:read, crm:write, documents:read, and/or email_drafts:write).'}}, 'schemas': schemas}}
