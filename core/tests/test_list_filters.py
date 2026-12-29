from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from core.models import Workspace
from jobs.models import JobOpportunity, SavedJob
from outbound_email.models import OutboundEmail
from tasks.models import Task


class RememberedListFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('filter-owner')
        cls.workspace = cls.user.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme')
        cls.contact = Contact.objects.create(
            workspace=cls.workspace, first_name='Alice', company=cls.company, relationship_type='recruiter',
        )
        cls.job = JobOpportunity.objects.create(
            workspace=cls.workspace, title='Engineer', company=cls.company, interest='high', remote_type='remote',
        )
        cls.activity = Activity.objects.create(
            workspace=cls.workspace, created_by=cls.user, subject='Interview',
            activity_type='meeting', company=cls.company, job=cls.job,
        )
        cls.activity.contacts.add(cls.contact)
        cls.task = Task.objects.create(
            workspace=cls.workspace, assigned_to=cls.user, title='Interview prep',
            priority='high', company=cls.company, job=cls.job, due_date=date(2026, 12, 3),
        )
        cls.task.contacts.add(cls.contact)
        cls.saved = SavedJob.objects.create(
            workspace=cls.workspace, url='https://example.com/job', status='dismissed',
        )
        cls.email = OutboundEmail.objects.create(
            workspace=cls.workspace, created_by=cls.user, contact=cls.contact, job=cls.job,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_searches_filters_and_sort_restore_for_each_list(self):
        relationships = {'company': str(self.company.pk), 'job': str(self.job.pk), 'contact': str(self.contact.pk)}
        cases = [
            ('companies', {'q': 'Acme', 'sort': 'name'}, self.company),
            ('contacts', {'q': 'Alice', 'sort': '-company', 'relationship_type': 'recruiter'}, self.contact),
            ('jobs', {'q': 'Engineer', 'sort': 'title', 'status': 'active', 'interest': 'high', 'remote_type': 'remote'}, self.job),
            ('activities', {'q': 'Interview', 'sort': 'subject', 'activity_type': 'meeting', **relationships}, self.activity),
            ('tasks', {'q': 'prep', 'sort': '-title', 'view': 'all', 'priority': 'high',
                       'date_from': '2026-12-01', 'date_to': '2026-12-31', **relationships}, self.task),
            ('exploring', {'status': 'dismissed', 'sort': '-title'}, self.saved),
            ('outbound_email', {'status': 'draft', 'contact': str(self.contact.pk), 'job': str(self.job.pk)}, self.email),
        ]
        for app, params, record in cases:
            with self.subTest(app=app):
                url = reverse(f'{app}:list')
                original = self.client.get(url, params)
                self.assertEqual(list(original.context['object_list']), [record])
                self.client.get(reverse('dashboard:today'))
                restored = self.client.get(url)
                self.assertEqual(restored.status_code, 200)
                self.assertEqual(list(restored.context['object_list']), [record])
                for name, value in params.items():
                    if app == 'exploring' and name == 'sort':
                        self.assertEqual(restored.context['sort'], value)
                    else:
                        self.assertEqual(restored.wsgi_request.GET[name], value)
                self.assertContains(restored, f'href="{url}?reset=1"')

    def test_explicit_search_replaces_previous_filters_and_checkbox_can_be_cleared(self):
        url = reverse('jobs:list')
        self.client.get(url, {'q': 'Engineer', 'inactive': '1', 'interest': 'high'})
        self.assertEqual(self.client.get(url).wsgi_request.GET['inactive'], '1')
        self.client.get(url, {'q': '', 'status': 'all'})
        response = self.client.get(url)
        self.assertEqual(list(response.context['object_list']), [self.job])
        self.assertEqual(response.context['q'], '')
        self.assertNotIn('inactive', response.wsgi_request.GET)
        self.assertNotIn('interest', response.wsgi_request.GET)
        self.assertEqual(response.context['status'], 'all')

    def test_reset_clears_only_the_current_page_and_stays_cleared(self):
        companies = reverse('companies:list')
        contacts = reverse('contacts:list')
        self.client.get(companies, {'q': 'missing'})
        self.client.get(contacts, {'q': 'Alice', 'relationship_type': 'recruiter'})
        response = self.client.get(f'{companies}?reset=1', follow=True)
        self.assertRedirects(response, companies)
        self.assertEqual(response.context['q'], '')
        self.assertEqual(list(response.context['object_list']), [self.company])
        self.assertEqual(self.client.get(companies).context['q'], '')
        self.assertEqual(self.client.get(contacts).context['q'], 'Alice')

    def test_return_starts_on_page_one_and_navigation_keeps_filters(self):
        for index in range(26):
            Company.objects.create(workspace=self.workspace, name=f'Page {index:02}')
        url = reverse('companies:list')
        self.client.get(url, {'q': 'Page', 'sort': 'name', 'page': 2})
        response = self.client.get(url)
        self.assertEqual(response.context['page_obj'].number, 1)
        self.assertEqual(response.context['paginator'].count, 26)
        self.assertContains(response, 'q=Page&amp;sort=name&amp;page=2')
        response = self.client.get(url, {'page': 2})
        self.assertEqual(response.context['page_obj'].number, 2)
        self.assertEqual(response.context['paginator'].count, 26)

    def test_invalid_relationship_filters_do_not_replace_valid_choices(self):
        url = reverse('tasks:list')
        self.client.get(url, {'q': 'prep', 'company': self.company.pk})
        invalid = self.client.get(url, {'company': 'invalid', 'date_from': 'bad'})
        self.assertTrue(invalid.context['filter_form'].errors)
        response = self.client.get(url)
        self.assertEqual(list(response.context['object_list']), [self.task])
        self.assertEqual(response.context['filter_form']['company'].value(), str(self.company.pk))

    def test_preferences_are_isolated_by_user_and_workspace(self):
        url = reverse('companies:list')
        self.client.get(url, {'q': 'Acme'})
        membership = self.user.memberships.get()
        membership.workspace = Workspace.objects.create(name='Reassigned')
        membership.save()
        self.assertEqual(self.client.get(url).context['q'], '')
        membership.workspace = self.workspace
        membership.save()
        self.assertEqual(self.client.get(url).context['q'], 'Acme')
        other = get_user_model().objects.create_user('filter-other')
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).context['q'], '')

    def test_unknown_parameters_and_page_number_are_not_remembered(self):
        url = reverse('companies:list')
        self.client.get(url, {'q': 'Acme', 'workspace': 'forged', 'next': '//example.com', 'page': 1})
        response = self.client.get(url)
        self.assertEqual(response.context['q'], 'Acme')
        for name in ('workspace', 'next', 'page'):
            self.assertNotIn(name, response.wsgi_request.GET)

    def test_deleted_relationship_filters_do_not_block_returning_to_lists(self):
        for app in ('activities', 'outbound_email'):
            self.client.get(reverse(f'{app}:list'), {'contact': self.contact.pk})
        self.contact.delete()
        for app in ('activities', 'outbound_email'):
            with self.subTest(app=app):
                response = self.client.get(reverse(f'{app}:list'))
                self.assertEqual(response.status_code, 200)
                self.assertNotIn('contact', response.wsgi_request.GET)

    def test_failed_pagination_does_not_overwrite_remembered_search(self):
        url = reverse('companies:list')
        self.client.get(url, {'q': 'Acme'})
        self.assertEqual(self.client.get(url, {'q': 'missing', 'page': 99}).status_code, 404)
        self.assertEqual(self.client.get(url, {'page': 99}).status_code, 404)
        self.assertEqual(self.client.get(url).context['q'], 'Acme')
