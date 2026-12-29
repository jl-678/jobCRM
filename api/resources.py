"""Explicit public field and query contracts shared by views and OpenAPI."""
from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from contacts.saved_models import SavedContact
from jobs.models import JobContact, JobDocument, JobOpportunity
from jobs.saved_models import SavedJob
from outbound_email.models import OutboundEmail
from tasks.models import Task


RESOURCES = {
    'saved-contacts': dict(model=SavedContact,
        fields='first_name last_name company_name job_title email linkedin_url interest status converted_contact_id converted_at',
        detail='notes', search=('first_name', 'last_name', 'company_name', 'job_title', 'email', 'notes'),
        filters={'status': SavedContact.Status, 'interest': SavedContact.Interest},
        ordering=('created_at', 'updated_at', 'first_name', 'last_name', 'company_name', 'interest'), default='-created_at'),
    'jobs': dict(model=JobOpportunity,
        fields='title company_id location remote_type status interest outreach_plan networking_status date_discovered date_applied last_activity_at last_relevant_at is_inactive',
        detail='job_url salary_min salary_max currency job_description notes outreach_sequences',
        search=('title', 'company__name', 'job_description', 'notes'),
        filters={'company_id': 'company', 'contact_id': 'contact', 'status': JobOpportunity.Status,
                 'active': bool, 'interest': JobOpportunity.Interest, 'outreach_plan': JobOpportunity.OutreachPlan,
                 'networking_status': JobOpportunity.NetworkingStatus,
                 'remote_type': JobOpportunity.RemoteType, 'inactive': bool},
        ordering=('updated_at', 'title', 'date_applied', 'interest'), default='-updated_at'),
    'companies': dict(model=Company, fields='name website industry', detail='notes',
        search=('name', 'industry'), filters={}, ordering=('updated_at', 'name'), default='-updated_at'),
    'contacts': dict(model=Contact,
        fields='first_name last_name company_id job_title email relationship_type', detail='phone linkedin_url notes outreach_sequences',
        search=('first_name', 'last_name', 'email', 'job_title', 'company__name'),
        filters={'company_id': 'company', 'job_id': 'job', 'relationship_type': Contact.RelationshipType},
        ordering=('updated_at', 'first_name', 'last_name'), default='-updated_at'),
    'activities': dict(model=Activity,
        fields='subject activity_type direction networking_type completed_task_id outreach_stage occurred_at company_id job_id contact_ids', detail='notes',
        search=('subject', 'notes'), filters={'company_id': 'company', 'job_id': 'job', 'contact_id': 'contact',
            'direction': Activity.Direction, 'activity_type': Activity.Type, 'networking_type': Activity._meta.get_field('networking_type').choices, 'outreach_stage': Activity._meta.get_field('outreach_stage').choices,
            'date_from': 'date', 'date_to': 'date'},
        ordering=('occurred_at', 'created_at'), default='-occurred_at'),
    'tasks': dict(model=Task,
        fields='title task_type due_date priority status completed_at company_id job_id contact_ids assigned_to_id', detail='description',
        search=('title', 'description'), filters={'company_id': 'company', 'job_id': 'job', 'contact_id': 'contact',
            'assigned_to_id': 'user', 'status': Task.Status, 'priority': Task.Priority, 'task_type': Task.Type,
            'view': ('all', 'open', 'overdue', 'today', 'upcoming', 'unscheduled', 'completed'),
            'due_from': 'date', 'due_to': 'date'},
        ordering=('due_date', 'priority', 'created_at'), default='due_date'),
    'job-contacts': dict(model=JobContact, fields='job_id contact_id role', detail='notes', search=(),
        filters={'job_id': 'job', 'contact_id': 'contact'}, ordering=(), default='created_at'),
    'documents': dict(model=JobDocument, fields='job_id document_type original_filename uploaded_at download_url text_url', detail='',
        search=(), filters={}, ordering=(), default='-uploaded_at'),
    'email-drafts': dict(model=OutboundEmail,
        fields='status revision contact_id job_id company_id completed_task_id recipient subject outreach_stage',
        detail='body',
        search=('subject', 'body', 'recipient'),
        filters={'contact_id': 'contact', 'job_id': 'job', 'company_id': 'company', 'completed_task_id': 'task',
                 'outreach_stage': OutboundEmail._meta.get_field('outreach_stage').choices},
        ordering=('updated_at', 'created_at'), default='-updated_at'),
    'saved-jobs': dict(model=SavedJob,
        fields='job_title company_name url interest status promoted_job_id promoted_at', detail='notes',
        search=('job_title', 'company_name', 'notes'), filters={'status': SavedJob.Status, 'interest': SavedJob.Interest},
        ordering=('created_at', 'updated_at', 'job_title', 'interest'), default='-created_at'),
}


def fields_for(resource, detail=False):
    config = RESOURCES[resource]
    if resource == 'job-contacts':
        names = ['id', 'api_url']
    elif resource == 'email-drafts':
        names = ['id', 'api_url', 'web_url', 'edit_url']
    else:
        names = ['id', 'api_url', 'web_url']
    model = config['model']
    names += [name for name in ('created_at', 'updated_at') if hasattr(model, name)]
    names += config['fields'].split()
    if detail:
        names += config['detail'].split()
    return names
