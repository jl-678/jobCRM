import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity, JobContact
from tasks.models import Task


class ActivityInlineContactTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('inline-contact-owner')
        cls.workspace = cls.user.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='SampleSoft')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, company=cls.company, title='Engineer')
        cls.existing_contact = Contact.objects.create(workspace=cls.workspace, first_name='Existing')
        other = get_user_model().objects.create_user('inline-contact-other')
        cls.foreign_workspace = other.memberships.get().workspace
        cls.foreign_company = Company.objects.create(workspace=cls.foreign_workspace, name='Private')

    def setUp(self):
        self.client.force_login(self.user)

    def data(self, **extra):
        return {
            'activity_type': 'meeting', 'occurred_at': '2026-11-24T12:30',
            'subject': 'Discussion', 'create_contact': 'on',
            'related-first_name': 'Sam', **extra,
        }

    def test_create_links_contact_company_job_and_existing_contacts(self):
        response = self.client.post(reverse('activities:create'), self.data(**{
            'company': self.company.pk, 'job': self.job.pk,
            'contacts': [self.existing_contact.pk],
            'related-last_name': 'Sample', 'related-email': 'sam@example.com',
            'related-job_title': 'Hiring manager',
            'workspace': self.foreign_workspace.pk,
            'related-workspace': self.foreign_workspace.pk,
            'related-company': self.foreign_company.pk,
        }))
        activity = Activity.objects.get()
        contact = Contact.objects.get(first_name='Sam')
        self.assertRedirects(response, activity.get_absolute_url())
        self.assertEqual(contact.workspace, self.workspace)
        self.assertEqual(contact.company, self.company)
        self.assertEqual((contact.last_name, contact.email, contact.job_title), ('Sample', 'sam@example.com', 'Hiring manager'))
        self.assertEqual(set(activity.contacts.all()), {contact, self.existing_contact})
        self.assertTrue(self.job.contacts.filter(pk=contact.pk).exists())

    def test_contact_can_be_created_without_company_or_job(self):
        response = self.client.post(reverse('activities:create'), self.data())
        self.assertEqual(response.status_code, 302)
        contact = Activity.objects.get().contacts.get()
        self.assertEqual(contact.first_name, 'Sam')
        self.assertIsNone(contact.company)
        self.assertFalse(contact.jobs.exists())

    def test_company_is_inherited_from_job_when_not_explicitly_selected(self):
        response = self.client.post(reverse('activities:create'), self.data(job=self.job.pk))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Activity.objects.get().contacts.get().company, self.company)

    def test_company_only_activity_does_not_create_a_job_link(self):
        response = self.client.post(reverse('activities:create'), self.data(company=self.company.pk))
        self.assertEqual(response.status_code, 302)
        contact = Activity.objects.get().contacts.get()
        self.assertEqual(contact.company, self.company)
        self.assertFalse(contact.jobs.exists())

    def test_unchecked_option_ignores_stale_contact_fields(self):
        response = self.client.post(reverse('activities:create'), self.data(**{
            'create_contact': '', 'related-email': 'invalid',
        }))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Activity.objects.get().contacts.exists())
        self.assertEqual(Contact.objects.count(), 1)

    def test_invalid_contact_preserves_both_forms_and_saves_nothing(self):
        for extra, field in [({'related-first_name': ''}, 'first_name'), ({'related-email': 'invalid'}, 'email')]:
            with self.subTest(extra=extra):
                response = self.client.post(reverse('activities:create'), self.data(**extra))
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['inline_form'].errors)
                self.assertContains(response, 'Discussion')
                self.assertContains(response, 'inline-related-form.js')
                self.assertTrue(response.context['form']['create_contact'].value())
                self.assertFalse(Activity.objects.exists())
                self.assertEqual(Contact.objects.count(), 1)

    def test_invalid_activity_and_contact_show_both_errors(self):
        response = self.client.post(reverse('activities:create'), self.data(**{
            'occurred_at': '', 'related-first_name': '',
        }))
        self.assertIn('occurred_at', response.context['form'].errors)
        self.assertIn('first_name', response.context['inline_form'].errors)
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(Contact.objects.count(), 1)

    def test_failed_related_save_rolls_back_contact_and_activity(self):
        with patch('jobs.models.JobContact.save', side_effect=IntegrityError('conflict')):
            response = self.client.post(reverse('activities:create'), self.data(job=self.job.pk))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(Contact.objects.count(), 1)
        self.assertFalse(JobContact.objects.exists())

    def test_repeat_submission_does_not_duplicate_contact(self):
        data = self.data(submission_token=uuid.uuid4(), job=self.job.pk)
        first = self.client.post(reverse('activities:create'), data)
        second = self.client.post(reverse('activities:create'), data)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first.url, second.url)
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(Contact.objects.filter(first_name='Sam').count(), 1)
        self.assertEqual(JobContact.objects.count(), 1)

    def test_follow_up_includes_new_contact(self):
        response = self.client.post(reverse('activities:create'), self.data(action='follow_up'))
        activity = Activity.objects.get()
        self.assertEqual(response.url, reverse('tasks:create') + f'?activity={activity.pk}')
        self.assertEqual(self.client.get(response.url).context['form'].initial['contacts'], [activity.contacts.get().pk])
        self.assertFalse(Task.objects.exists())

    def test_forged_company_does_not_create_contact(self):
        response = self.client.post(reverse('activities:create'), self.data(company=self.foreign_company.pk))
        self.assertEqual(response.status_code, 200)
        self.assertIn('company', response.context['form'].errors)
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(Contact.objects.count(), 1)

    def test_get_and_cancel_do_not_create_contact(self):
        response = self.client.get(reverse('activities:create'))
        self.assertContains(response, 'Create new contact')
        self.assertContains(response, 'related-first_name')
        self.assertContains(response, 'hidden disabled')
        self.client.get(reverse('activities:list'))
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(Contact.objects.count(), 1)
