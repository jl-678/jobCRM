from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity


class CompanySortingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('company-sort-owner')
        cls.workspace = cls.user.memberships.get().workspace
        cls.zebra = Company.objects.create(workspace=cls.workspace, name='Zebra', industry='technology')
        cls.alpha = Company.objects.create(workspace=cls.workspace, name='alpha', industry='Banking')
        cls.middle = Company.objects.create(workspace=cls.workspace, name='Middle', industry='finance')
        for index in range(2):
            Contact.objects.create(workspace=cls.workspace, company=cls.alpha, first_name=f'Contact {index}')
            JobOpportunity.objects.create(workspace=cls.workspace, company=cls.middle, title=f'Job {index}')
        Contact.objects.create(workspace=cls.workspace, company=cls.middle, first_name='Middle contact')
        JobOpportunity.objects.create(workspace=cls.workspace, company=cls.alpha, title='Alpha job')
        other = get_user_model().objects.create_user('other-company-sort-owner')
        Company.objects.create(workspace=other.memberships.get().workspace, name='A foreign company')

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('companies:list')

    def test_default_blank_invalid_and_reset_use_case_insensitive_name(self):
        for params in ({}, {'sort': ''}, {'sort': 'invalid_sql'}):
            response = self.client.get(self.url, params)
            self.assertEqual(list(response.context['object_list']), [self.alpha, self.middle, self.zebra])
            self.assertEqual(response.context['sort'], 'name')
            self.assertContains(response, 'aria-sort="ascending"')
        self.client.get(self.url, {'sort': '-name'})
        self.assertEqual(list(self.client.get(self.url).context['object_list']), [self.zebra, self.middle, self.alpha])
        response = self.client.get(self.url, {'reset': '1'}, follow=True)
        self.assertEqual(list(response.context['object_list']), [self.alpha, self.middle, self.zebra])

    def test_all_columns_sort_in_both_directions_with_correct_counts(self):
        orders = {'name': [self.alpha, self.middle, self.zebra], 'industry': [self.alpha, self.middle, self.zebra],
                  'contacts': [self.zebra, self.middle, self.alpha], 'jobs': [self.zebra, self.alpha, self.middle]}
        for field, expected in orders.items():
            for prefix, records in [('', expected), ('-', list(reversed(expected)))]:
                with self.subTest(sort=prefix + field):
                    response = self.client.get(self.url, {'sort': prefix + field})
                    self.assertEqual(list(response.context['object_list']), records)
                    header = next(item for item in response.context['sort_headers'] if item['direction'] != 'none')
                    self.assertEqual(header['next_sort'], field if prefix else '-' + field)
        response = self.client.get(self.url, {'sort': 'updated'})
        self.assertEqual(response.context['sort'], 'updated')
        self.assertEqual(response.context['object_list'][0], self.middle)

    def test_headers_preserve_search_and_reset_pagination(self):
        for index in range(27):
            Company.objects.create(workspace=self.workspace, name=f'Page {index:02}')
        response = self.client.get(self.url, {'q': 'Page', 'sort': 'name', 'page': 2})
        self.assertEqual(len(response.context['object_list']), 2)
        self.assertContains(response, 'href="?q=Page&amp;sort=-name"')
        self.assertContains(response, 'href="?q=Page&amp;sort=jobs"')
        self.assertNotContains(response, 'sort=-name&amp;page=2')
