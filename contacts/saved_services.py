from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from companies.models import Company
from core.models import Workspace
from .models import Contact
from .saved_models import SavedContact, linkedin_key

SAVED_FIELDS = ('first_name', 'last_name', 'company_name', 'job_title', 'email', 'linkedin_url', 'interest', 'notes')


class DuplicateSavedContact(ValidationError):
    def __init__(self, record):
        self.record = record
        super().__init__('This person is already saved in Exploring contacts.')


def scoped_contacts(workspace):
    return Contact.objects.filter(workspace=workspace).filter(
        Q(company__isnull=True) | Q(company__workspace=workspace)).select_related('company')


def matching_contacts(workspace, data):
    query = Q(pk__in=[])
    if data.get('email', '').strip():
        query |= Q(email__iexact=data['email'].strip())
    if data.get('linkedin_url'):
        key = linkedin_key(data['linkedin_url'])
        ids = [contact.pk for contact in scoped_contacts(workspace).exclude(linkedin_url='')
               if linkedin_key(contact.linkedin_url) == key]
        query |= Q(pk__in=ids)
    first, last = data.get('first_name', '').strip(), data.get('last_name', '').strip()
    if first and last:
        name = Q(first_name__iexact=first, last_name__iexact=last)
        company = data.get('company_name', '').strip()
        if company:
            name &= Q(company__name__iexact=company)
        query |= name
    return scoped_contacts(workspace).filter(query).order_by('first_name', 'last_name', 'id')


def lock_workspace(workspace):
    # A first write serializes UI and API conversion/duplicate checks on SQLite too.
    Workspace.objects.filter(pk=workspace.pk).update(name=F('name'))


@transaction.atomic
def save_entry(*, workspace, data, identifier=None):
    lock_workspace(workspace)
    entry = SavedContact.objects.get(pk=identifier, workspace=workspace) if identifier else SavedContact(workspace=workspace)
    if entry.status != SavedContact.Status.EXPLORING:
        raise ValidationError('Only Exploring contacts can be edited.')
    for name in SAVED_FIELDS:
        if name in data:
            setattr(entry, name, data[name])
    entry.prepare_keys()
    query = Q(pk__in=[])
    if entry.email_key:
        query |= Q(email_key=entry.email_key)
    if entry.linkedin_key:
        query |= Q(linkedin_key=entry.linkedin_key)
    if entry.first_name and entry.last_name and entry.company_name:
        query |= Q(first_name__iexact=entry.first_name, last_name__iexact=entry.last_name,
                   company_name__iexact=entry.company_name)
    duplicate = SavedContact.objects.filter(workspace=workspace).exclude(pk=entry.pk).filter(query).first()
    if duplicate:
        raise DuplicateSavedContact(duplicate)
    entry.full_clean()
    entry.save()
    return entry


@transaction.atomic
def change_status(*, workspace, identifier, status):
    lock_workspace(workspace)
    entry = SavedContact.objects.get(pk=identifier, workspace=workspace)
    expected = {'dismissed': 'exploring', 'exploring': 'dismissed'}
    if status not in expected:
        raise ValidationError('Use conversion to create or link a contact.')
    if entry.status == status:
        return entry
    if entry.status != expected[status]:
        raise ValidationError('This saved contact is no longer eligible for that change.')
    entry.status = status
    entry.save(update_fields=['status', 'updated_at'])
    return entry


@transaction.atomic
def convert(*, workspace, identifier, data):
    lock_workspace(workspace)
    entry = SavedContact.objects.get(pk=identifier, workspace=workspace)
    if entry.status == SavedContact.Status.CONVERTED:
        return entry, False
    if entry.status != SavedContact.Status.EXPLORING:
        raise ValidationError('Restore this contact to Exploring before converting it.')
    contact = data.get('existing_contact')
    created = contact is None
    if contact:
        if not scoped_contacts(workspace).filter(pk=contact.pk).exists():
            raise ValidationError({'existing_contact': 'Choose a contact in your workspace.'})
    else:
        reviewed = {name: data.get(name, getattr(entry, name)) for name in SAVED_FIELDS}
        matches = matching_contacts(workspace, reviewed)
        if matches.exists():
            raise ValidationError({'existing_contact': 'A possible existing contact matches. Select it explicitly before converting.'})
        company = data.get('company')
        new_company_name = data.get('new_company_name', '').strip()
        if company and new_company_name:
            raise ValidationError('Select an existing company or create a company, then try again.')
        if company and company.workspace_id != workspace.pk:
            raise ValidationError({'company': 'Choose a company in your workspace.'})
        if new_company_name:
            company = Company(workspace=workspace, name=new_company_name)
            company.full_clean()
            company.save()
        contact = Contact(workspace=workspace, company=company,
            **{name: reviewed[name] for name in ('first_name', 'last_name', 'job_title', 'email', 'linkedin_url', 'notes')},
            relationship_type=data.get('relationship_type', ''), phone=data.get('phone', ''))
        contact.full_clean()
        contact.save()
    # Preserve the saved snapshot. Review corrections belong to the new Contact.
    entry.status = SavedContact.Status.CONVERTED
    entry.converted_contact = contact
    entry.converted_at = timezone.now()
    entry.save(update_fields=['status', 'converted_contact', 'converted_at', 'updated_at'])
    return entry, created
