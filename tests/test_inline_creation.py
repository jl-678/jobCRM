from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from jobs.models import JobOpportunity


class InlineCreationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('inline-owner')
        cls.workspace = cls.user.memberships.get().workspace
        cls.other = get_user_model().objects.create_user('inline-other')
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Existing')
        cls.foreign_company = Company.objects.create(workspace=cls.foreign, name='Foreign')

    def setUp(self):
        self.client.force_login(self.user)

    def test_company_with_job(self):
        response = self.client.post(reverse('companies:create'), {
            'name': 'New company', 'add_job': 'on', 'related-title': 'Engineer',
            'related-job_url': 'https://example.com/job', 'related-location': 'Boston',
            'workspace': self.foreign.pk,
        })
        company = Company.objects.get(name='New company')
        job = company.jobs.get()
        self.assertRedirects(response, company.get_absolute_url())
        self.assertEqual(job.title, 'Engineer')
        self.assertEqual(job.job_url, 'https://example.com/job')
        self.assertEqual(job.location, 'Boston')
        self.assertEqual(job.workspace, self.workspace)
        self.assertEqual(company.workspace, self.workspace)
        self.assertEqual((job.status, job.interest, job.currency), ('identified', 'medium', 'USD'))
        self.assertEqual(job.date_discovered, timezone.localdate())
        self.assertContains(self.client.get(company.get_absolute_url()), job.get_absolute_url())

    def test_job_with_company(self):
        response = self.client.post(reverse('jobs:create'), {
            'title': 'Engineer', 'create_company': 'on', 'related-name': '  New   company ',
            'related-website': 'https://example.com', 'company': self.foreign_company.pk,
            'workspace': self.foreign.pk,
        })
        job = JobOpportunity.objects.get(title='Engineer')
        self.assertRedirects(response, job.get_absolute_url())
        self.assertEqual(job.company.name, 'New company')
        self.assertEqual(job.company.website, 'https://example.com')
        self.assertEqual(job.company.workspace, self.workspace)
        self.assertEqual(job.workspace, self.workspace)

    def test_unchecked_sections_ignore_stale_values(self):
        response = self.client.post(reverse('companies:create'), {
            'name': 'Company only', 'related-title': 'Ignored', 'related-job_url': 'invalid',
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(JobOpportunity.objects.exists())
        response = self.client.post(reverse('jobs:create'), {
            'title': 'Existing company job', 'company': self.company.pk,
            'related-name': 'Ignored', 'related-website': 'invalid',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(JobOpportunity.objects.get().company, self.company)
        self.assertFalse(Company.objects.filter(name='Ignored').exists())

    def test_invalid_inline_fields_preserve_values_and_save_nothing(self):
        for route, data, error in [
            ('companies:create', {'name': 'Unsaved', 'add_job': 'on', 'related-job_url': 'invalid'}, 'title'),
            ('jobs:create', {'title': 'Unsaved', 'create_company': 'on', 'related-website': 'invalid'}, 'name'),
            ('jobs:create', {'title': 'Unsaved', 'create_company': 'on', 'related-name': 'existing'}, 'name'),
        ]:
            with self.subTest(route=route, data=data):
                response = self.client.post(reverse(route), data)
                self.assertEqual(response.status_code, 200)
                self.assertIn(error, response.context['inline_form'].errors)
                self.assertContains(response, 'Unsaved')
                self.assertFalse(Company.objects.filter(name='Unsaved').exists())
                self.assertFalse(JobOpportunity.objects.exists())

    def test_both_forms_show_errors(self):
        for route, data, primary_error, inline_error in [
            ('companies:create', {'add_job': 'on'}, 'name', 'title'),
            ('jobs:create', {'create_company': 'on'}, 'title', 'name'),
        ]:
            response = self.client.post(reverse(route), data)
            self.assertIn(primary_error, response.context['form'].errors)
            self.assertIn(inline_error, response.context['inline_form'].errors)

    def test_invalid_job_does_not_create_company(self):
        response = self.client.post(reverse('jobs:create'), {
            'create_company': 'on', 'related-name': 'Unsaved', 'salary_min': '-10',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Unsaved')
        self.assertFalse(Company.objects.filter(name='Unsaved').exists())

    def test_failed_second_save_rolls_back_first_save(self):
        for route, data, target in [
            ('companies:create', {'name': 'Unsaved', 'add_job': 'on', 'related-title': 'Engineer'},
             'jobs.models.JobOpportunity.save'),
            ('jobs:create', {'title': 'Engineer', 'create_company': 'on', 'related-name': 'Unsaved'},
             'jobs.models.JobOpportunity.save'),
        ]:
            with self.subTest(route=route), patch(target, side_effect=IntegrityError('conflict')):
                response = self.client.post(reverse(route), data)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].non_field_errors())
                self.assertFalse(Company.objects.filter(name='Unsaved').exists())
                self.assertFalse(JobOpportunity.objects.exists())

    def test_application_prompt_still_works(self):
        response = self.client.post(reverse('jobs:create'), {
            'title': 'Applied', 'status': 'applied', 'record_application': 'on',
            'create_company': 'on', 'related-name': 'New company',
        })
        job = JobOpportunity.objects.get(title='Applied')
        self.assertRedirects(response, reverse('activities:create') + f'?job={job.pk}&application=1')

    def test_existing_company_still_requires_workspace_access(self):
        response = self.client.post(reverse('jobs:create'), {
            'title': 'Forged', 'company': self.foreign_company.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('company', response.context['form'].errors)
        self.assertFalse(JobOpportunity.objects.exists())

    def test_get_and_cancel_do_not_create_records(self):
        for route, toggle in [('companies:create', 'Also add a job'), ('jobs:create', 'Create new company')]:
            response = self.client.get(reverse(route))
            self.assertContains(response, toggle)
            self.assertContains(response, 'inline-related-form.js')
            self.assertContains(response, 'Cancel')
        self.assertEqual(Company.objects.count(), 2)
        self.assertFalse(JobOpportunity.objects.exists())
