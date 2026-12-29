from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

from django.db.models import Q
from django.urls import reverse

from .resources import fields_for


def scalar(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    return value


def api_url(resource, record):
    if resource == 'documents':
        return f'/api/v1/jobs/{record.job_id}/documents/'
    return f'/api/v1/{resource}/{record.pk}/'


def serialize_outreach_sequences(record):
    sequences = record.outreach_sequences.filter(
        workspace_id=record.workspace_id, contact__workspace_id=record.workspace_id,
    ).filter(Q(job__isnull=True) | Q(job__workspace_id=record.workspace_id)).select_related('job')
    return [{
        'id': str(sequence.pk),
        'contact_id': str(sequence.contact_id),
        'job_id': scalar(sequence.job_id),
        'status': sequence.status,
        'effective_status': sequence.effective_status,
        'status_label': sequence.status_label,
        'is_ended': sequence.is_ended,
        'status_note': sequence.status_note,
        'touch_count': len(sequence.touches),
        'next_stage': sequence.next_stage,
        'updated_at': scalar(sequence.updated_at),
        'web_url': sequence.get_absolute_url(),
    } for sequence in sequences]


def serialize(resource, record, *, detail=False):
    result = {}
    for name in fields_for(resource, detail):
        if name == 'api_url':
            value = api_url(resource, record)
        elif name == 'web_url':
            value = record.get_absolute_url()
        elif name == 'edit_url':
            value = reverse('outbound_email:edit', args=[record.pk]) if record.contact_id else None
        elif resource == 'documents' and name in ('download_url', 'text_url'):
            value = f'/api/v1/documents/{record.pk}/{"download" if name == "download_url" else "text"}/'
        elif name == 'outreach_sequences':
            value = serialize_outreach_sequences(record)
        elif name == 'contact_ids':
            value = [str(contact.pk) for contact in record.api_contacts]
        else:
            value = scalar(getattr(record, name))
        result[name] = value
    return result
