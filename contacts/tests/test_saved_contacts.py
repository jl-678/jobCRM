import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from activities.models import Activity
from api.models import ApiToken, ApiWriteAudit
from companies.models import Company
from contacts.models import Contact
from contacts.saved_models import SavedContact
from contacts.saved_services import convert, save_entry
from outreach.models import OutreachSequence
from tasks.models import Task


@override_settings(DEBUG=True)
class SavedContactFixtures(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('saved-contact-owner')
        cls.other = get_user_model().objects.create_user('saved-contact-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme')
        cls.contact = Contact.objects.create(workspace=cls.workspace, company=cls.company,
            first_name='Alice', last_name='Example', email='alice@example.test',
            linkedin_url='https://www.linkedin.com/in/alice-example/', notes='Existing history')
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign, first_name='Private')
        cls.foreign_company = Company.objects.create(workspace=cls.foreign, name='Private Company')

    def setUp(self):
        self.client.force_login(self.user)

    def entry(self, **data):
        return save_entry(workspace=self.workspace, data={'first_name': 'Bob', 'last_name': 'Person', **data})

    def counts(self):
        return (Contact.objects.count(), Company.objects.count(), Task.objects.count(),
                Activity.objects.count(), OutreachSequence.objects.count())

    def url(self, action, entry=None):
        return reverse('exploring_contacts:' + action, args=[entry.pk] if entry else [])


class SavedContactTests(SavedContactFixtures):
    def test_minimal_save_stays_outside_crm_and_normal_contact_choices(self):
        before = self.counts()
        response = self.client.post(self.url('create'), {'first_name': 'Potential'})
        entry = SavedContact.objects.get()
        self.assertRedirects(response, entry.get_absolute_url())
        self.assertEqual(entry.status, 'exploring')
        self.assertEqual(before, self.counts())
        self.assertContains(self.client.get(self.url('list')), 'Potential')
        self.assertNotContains(self.client.get(reverse('contacts:list')), 'Potential')
        self.assertContains(self.client.get(reverse('exploring:list')), self.url('list'))
        for action in ('detail', 'edit', 'convert'):
            self.assertEqual(self.client.get(self.url(action, entry)).status_code, 200)
        self.assertEqual(before, self.counts())

    def test_conversion_reviews_details_preserves_snapshot_and_returns_same_contact_on_retry(self):
        entry = self.entry(company_name='Acme', notes='Why reconnect', interest='high')
        before = self.counts()
        data = {'first_name': 'Robert', 'last_name': 'Person', 'company_name': 'Acme',
                'company': self.company.pk, 'notes': 'Reviewed notes', 'relationship_type': 'former_colleague'}
        response = self.client.post(self.url('convert', entry), data)
        entry.refresh_from_db()
        self.assertRedirects(response, entry.converted_contact.get_absolute_url())
        contact = entry.converted_contact
        self.assertEqual(contact.first_name, 'Robert')
        self.assertEqual(contact.company, self.company)
        self.assertEqual(contact.notes, 'Reviewed notes')
        self.assertEqual(contact.relationship_type, 'former_colleague')
        self.assertEqual(entry.first_name, 'Bob')
        self.assertEqual(entry.notes, 'Why reconnect')
        self.assertEqual(entry.interest, 'high')
        self.assertIsNotNone(entry.converted_at)
        converted_at = entry.converted_at
        self.assertEqual(self.counts(), (before[0] + 1, *before[1:]))
        self.assertRedirects(self.client.post(self.url('convert', entry), data), contact.get_absolute_url())
        entry.refresh_from_db()
        self.assertEqual(entry.converted_at, converted_at)
        self.assertEqual(self.counts(), (before[0] + 1, *before[1:]))
        self.assertNotContains(self.client.get(self.url('list')), 'Bob')
        self.assertContains(self.client.get(self.url('list'), {'status': 'converted'}), 'Open contact')
        task = Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Reconnect')
        task.contacts.add(contact)
        self.assertEqual(task.task_type, 'general_networking')
        self.assertContains(self.client.get(contact.get_absolute_url()), 'Reconnect')

    def test_linking_existing_contact_preserves_its_details_tasks_and_history(self):
        entry = self.entry(first_name='Alice', last_name='Example', email='alice@example.test', notes='Saved reasoning')
        activity = Activity.objects.create(workspace=self.workspace, created_by=self.user, subject='Prior conversation')
        activity.contacts.add(self.contact)
        before = self.counts()
        response = self.client.get(self.url('convert', entry))
        self.assertContains(response, 'Possible existing contacts')
        response = self.client.post(self.url('convert', entry), {'existing_contact': self.contact.pk,
            'first_name': 'Overwrite?', 'notes': 'Overwrite?'})
        self.assertRedirects(response, self.contact.get_absolute_url())
        self.contact.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(entry.converted_contact, self.contact)
        self.assertEqual(self.contact.notes, 'Existing history')
        self.assertEqual(self.contact.first_name, 'Alice')
        self.assertEqual(before, self.counts())
        self.assertTrue(activity.contacts.filter(pk=self.contact.pk).exists())

    def test_duplicate_identity_requires_explicit_existing_contact_selection(self):
        for overrides in ({'email': 'ALICE@example.test'},
                          {'linkedin_url': 'http://linkedin.com/in/ALICE-example?trk=test'},
                          {'first_name': 'Alice', 'last_name': 'Example', 'company_name': 'Acme'}):
            entry = self.entry(**overrides)
            before = self.counts()
            with self.assertRaises(ValidationError):
                convert(workspace=self.workspace, identifier=entry.pk, data={})
            self.assertEqual(before, self.counts())
            entry.refresh_from_db()
            self.assertEqual(entry.status, 'exploring')
            entry.delete()

    def test_company_is_optional_or_explicitly_created_and_invalid_conversion_rolls_back(self):
        entry = self.entry(company_name='Plain text company')
        result, _ = convert(workspace=self.workspace, identifier=entry.pk, data={})
        self.assertIsNone(result.converted_contact.company_id)
        self.assertFalse(Company.objects.filter(name='Plain text company').exists())
        second = self.entry(first_name='Carol', company_name='New company')
        result, _ = convert(workspace=self.workspace, identifier=second.pk,
            data={'new_company_name': 'New company'})
        self.assertEqual(result.converted_contact.company.name, 'New company')
        third = self.entry(first_name='Diana')
        before = self.counts()
        with self.assertRaises(ValidationError):
            convert(workspace=self.workspace, identifier=third.pk,
                data={'new_company_name': 'Rolled back', 'email': 'bad address'})
        self.assertEqual(before, self.counts())
        self.assertFalse(Company.objects.filter(name='Rolled back').exists())

    def test_dismiss_restore_stale_edit_and_deleted_converted_contact(self):
        entry = self.entry()
        before = self.counts()
        self.client.post(self.url('dismiss', entry))
        entry.refresh_from_db()
        self.assertEqual(entry.status, 'dismissed')
        self.assertContains(self.client.get(self.url('list'), {'status': 'dismissed'}), 'Restore to Explore')
        self.assertEqual(self.client.get(self.url('edit', entry)).status_code, 404)
        self.client.post(self.url('restore', entry))
        result, _ = convert(workspace=self.workspace, identifier=entry.pk, data={})
        response = self.client.post(self.url('edit', entry), {'first_name': 'Stale', 'interest': 'low'})
        self.assertEqual(response.status_code, 404)
        result.converted_contact.delete()
        entry.refresh_from_db()
        self.assertEqual(entry.status, 'converted')
        self.assertIsNone(entry.converted_contact_id)
        self.assertContains(self.client.get(entry.get_absolute_url()), 'Linked contact deleted')
        result, created = convert(workspace=self.workspace, identifier=entry.pk, data={})
        self.assertFalse(created)
        self.assertEqual(before, self.counts())

    def test_saved_duplicates_normalize_email_and_linkedin_and_do_not_merge_names(self):
        entry = self.entry(email='bob@example.test', linkedin_url='https://www.linkedin.com/in/bob/')
        for data in ({'email': 'BOB@example.test'}, {'linkedin_url': 'http://linkedin.com/in/BOB?trk=test'}):
            response = self.client.post(self.url('create'), {'first_name': 'Other', 'interest': 'medium', **data})
            self.assertRedirects(response, entry.get_absolute_url())
        self.assertEqual(SavedContact.objects.count(), 1)
        self.entry(first_name='Bob', company_name='Different company')
        self.assertEqual(SavedContact.objects.count(), 2)

    def test_search_interest_sort_pagination_and_workspace_isolation(self):
        for index in range(27):
            self.entry(first_name=f'Person {index:02}', interest='high' if index == 26 else 'low', notes='Event attendee')
        SavedContact.objects.create(workspace=self.foreign, first_name='Private', notes='Event attendee')
        response = self.client.get(self.url('list'), {'sort': 'interest', 'q': 'Event attendee'})
        self.assertEqual(response.context['page_obj'].paginator.count, 27)
        self.assertEqual(response.context['object_list'][0].first_name, 'Person 26')
        self.assertEqual(len(response.context['object_list']), 25)
        response = self.client.get(self.url('list'), {'interest': 'high', 'q': 'Event'})
        self.assertEqual(response.context['page_obj'].paginator.count, 1)
        self.assertNotContains(response, 'Private')

    def test_authorization_csrf_cross_workspace_and_read_only_gets(self):
        entry = self.entry()
        foreign = SavedContact.objects.create(workspace=self.foreign, first_name='Secret')
        before = self.counts()
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        for action in ('dismiss', 'restore'):
            self.assertEqual(strict.post(self.url(action, entry)).status_code, 403)
            self.assertEqual(self.client.get(self.url(action, entry)).status_code, 405)
        self.assertEqual(strict.post(self.url('convert', entry), {'first_name': 'X'}).status_code, 403)
        for action in ('detail', 'edit', 'convert'):
            self.assertEqual(self.client.get(self.url(action, foreign)).status_code, 404)
        for data in ({'existing_contact': self.foreign_contact.pk}, {'company': self.foreign_company.pk}):
            response = self.client.post(self.url('convert', entry), {'first_name': 'Bob', **data})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
        self.assertEqual(before, self.counts())
        self.client.logout()
        self.assertEqual(self.client.get(self.url('list')).status_code, 302)


class SavedContactApiTests(SavedContactFixtures):
    def setUp(self):
        super().setUp()
        self.token, self.secret = ApiToken.issue(user=self.user, name='Existing CRM token',
            scopes=('crm:read', 'crm:write'))
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + self.secret

    def write(self, data, identifier=None):
        path = '/api/v1/saved-contacts/' + (str(identifier) + '/' if identifier else '')
        return (self.client.patch if identifier else self.client.post)(path,
            json.dumps(data), content_type='application/json', HTTP_X_CRM_SOURCE='mcp')

    def test_api_capture_update_convert_using_existing_token_and_scopes(self):
        before = self.counts()
        response = self.write({'first_name': 'Potential', 'company_name': 'Plain text', 'notes': 'Reason'})
        self.assertEqual(response.status_code, 201, response.content)
        identifier = response.json()['id']
        self.assertEqual(before, self.counts())
        self.assertEqual(self.write({'notes': 'Updated', 'interest': 'high'}, identifier).status_code, 200)
        listing = self.client.get('/api/v1/saved-contacts/', {'q': 'Plain text', 'interest': 'high'}).json()
        self.assertEqual(listing['count'], 1)
        self.assertNotIn('notes', listing['results'][0])
        result = self.write({'status': 'converted', 'first_name': 'Reviewed'}, identifier)
        self.assertEqual(result.status_code, 200, result.content)
        contact_id = result.json()['converted_contact_id']
        contact = Contact.objects.get(pk=contact_id)
        self.assertEqual(contact.first_name, 'Reviewed')
        self.assertEqual(contact.notes, 'Updated')
        self.assertIsNone(contact.company_id)
        self.assertEqual(self.write({'status': 'converted'}, identifier).json()['converted_contact_id'], contact_id)
        self.assertEqual(self.write({'notes': 'Stale'}, identifier).status_code, 409)
        self.assertEqual(ApiToken.objects.count(), 1)
        self.assertEqual(ApiWriteAudit.objects.filter(action='contact.create', resource_id=contact.pk).count(), 1)
        self.assertTrue(ApiWriteAudit.objects.filter(action='saved_contact.update', source='mcp').exists())
        self.assertFalse(Task.objects.exists())
        self.assertFalse(Activity.objects.exists())

    def test_api_existing_contact_selection_status_transitions_and_immutable_fields(self):
        entry = self.entry(email='alice@example.test')
        self.assertEqual(self.write({'status': 'converted'}, entry.pk).status_code, 400)
        result = self.write({'status': 'converted', 'existing_contact_id': str(self.contact.pk)}, entry.pk)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()['converted_contact_id'], str(self.contact.pk))
        other = self.entry(first_name='Other')
        for status in ('dismissed', 'exploring'):
            self.assertEqual(self.write({'status': status}, other.pk).json()['status'], status)
        for data in ({'converted_contact_id': str(self.contact.pk)}, {'company_id': str(self.company.pk)},
                     {'status': 'dismissed', 'notes': 'Mixed'}, {'status': 'bad'}, {'first_name': ''}):
            self.assertEqual(self.write(data, other.pk).status_code, 400, data)
        self.assertEqual(self.write({'first_name': 'X', 'status': 'converted'}).status_code, 400)

    def test_api_duplicate_scope_and_foreign_record_protection(self):
        entry = self.entry(email='bob@example.test')
        duplicate = self.write({'first_name': 'Other', 'email': 'BOB@example.test'})
        self.assertEqual(duplicate.status_code, 409, duplicate.content)
        self.assertIn(str(entry.pk), str(duplicate.json()))
        for extra in ({'existing_contact_id': str(self.foreign_contact.pk)}, {'company_id': str(self.foreign_company.pk)}):
            self.assertEqual(self.write({'status': 'converted', **extra}, entry.pk).status_code, 400)
        foreign = SavedContact.objects.create(workspace=self.foreign, first_name='Private')
        for pk in (foreign.pk, uuid4()):
            self.assertEqual(self.write({'notes': 'Private'}, pk).status_code, 404)
            self.assertEqual(self.client.get(f'/api/v1/saved-contacts/{pk}/').status_code, 404)
        _, read_secret = ApiToken.issue(user=self.user, name='Read only', scopes=('crm:read',))
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + read_secret
        self.assertEqual(self.write({'first_name': 'X'}).status_code, 403)
        self.assertEqual(self.write({'status': 'converted'}, entry.pk).status_code, 403)
        self.assertEqual(self.client.get('/api/v1/saved-contacts/').status_code, 200)
