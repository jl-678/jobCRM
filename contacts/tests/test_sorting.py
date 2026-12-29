from datetime import timedelta
from html import unescape
import re
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from tasks.models import Task


class ContactSortingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('contact-sorting-owner')
        cls.workspace = cls.user.memberships.get().workspace
        alpha = Company.objects.create(workspace=cls.workspace, name='alpha')
        beta = Company.objects.create(workspace=cls.workspace, name='Beta')
        cls.first = Contact.objects.create(workspace=cls.workspace, first_name='Sort alpha', company=beta,
                                          job_title='Engineer', relationship_type='recruiter')
        cls.second = Contact.objects.create(workspace=cls.workspace, first_name='Sort Beta', company=alpha,
                                           job_title='analyst', relationship_type='former_colleague')
        cls.third = Contact.objects.create(workspace=cls.workspace, first_name='Sort gamma',
                                          job_title='Manager', relationship_type='other')
        for contact, days in ((cls.first, 3), (cls.first, 2), (cls.second, 1)):
            activity = Activity.objects.create(workspace=cls.workspace, created_by=cls.user,
                subject='Discussion', occurred_at=timezone.now() - timedelta(days=days))
            activity.contacts.add(contact)
        for contact in (cls.first, cls.second, cls.second):
            task = Task.objects.create(workspace=cls.workspace, assigned_to=cls.user, title='Follow up')
            task.contacts.add(contact)

    def setUp(self):
        self.client.force_login(self.user)

    def test_all_columns_sort_both_directions_and_select_matching_dropdown_option(self):
        first, second, third = self.first, self.second, self.third
        orders = {
            'name': [first, second, third], '-name': [third, second, first],
            'company': [second, first, third], '-company': [first, second, third],
            'title': [second, first, third], '-title': [third, first, second],
            'relationship_type': [second, third, first], '-relationship_type': [first, third, second],
            'last_interaction': [first, second, third], '-last_interaction': [second, first, third],
            'open_tasks': [third, first, second], '-open_tasks': [second, first, third],
        }
        for sort, expected in orders.items():
            with self.subTest(sort=sort):
                response = self.client.get(reverse('contacts:list'), {'q': 'Sort', 'sort': sort})
                self.assertEqual(list(response.context['object_list']), expected)
                self.assertContains(response, f'value="{sort}" selected')
        response = self.client.get(reverse('contacts:list'), {'sort': 'invalid'})
        self.assertEqual(response.context['sort'], '')

    def test_heading_clicks_preserve_filters_toggle_direction_and_return_to_page_one(self):
        for index in range(26):
            Contact.objects.create(workspace=self.workspace, first_name=f'Page & sort {index:02}',
                                   relationship_type='recruiter')
        url = reverse('contacts:list')
        filters = {'q': 'Page & sort', 'relationship_type': 'recruiter'}
        for sort in ('name', 'company', 'title', 'relationship_type', 'last_interaction', 'open_tasks'):
            response = self.client.get(url, {**filters, 'sort': sort, 'page': 2})
            headings = re.findall(r'<th scope="col" aria-sort="([^"]+)"><a [^>]*href="([^"]+)"', response.content.decode())
            self.assertEqual(len(headings), 6)
            self.assertEqual([direction for direction, _ in headings].count('ascending'), 1)
            for direction, href in headings:
                params = parse_qs(urlsplit(unescape(href)).query)
                self.assertNotIn('page', params)
                for key, value in filters.items():
                    self.assertEqual(params[key], [value])
                if direction == 'ascending':
                    self.assertEqual(params['sort'], ['-' + sort])
                    descending = self.client.get(url + unescape(href))
                    self.assertEqual(descending.context['page_obj'].number, 1)
                    self.assertEqual(descending.context['paginator'].count, 26)
                    header = next(item for item in descending.context['sort_headers'] if item['direction'] == 'descending')
                    self.assertEqual(header['next_sort'], sort)
                    restored = self.client.get(url)
                    self.assertEqual(restored.context['sort'], '-' + sort)
                    self.assertEqual(restored.context['q'], filters['q'])
