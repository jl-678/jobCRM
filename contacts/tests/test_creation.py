from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from companies.models import Company
from contacts.models import Contact
from jobs.models import JobContact, JobOpportunity


class ContactCreationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('contact-owner')
        cls.workspace = cls.user.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, company=cls.company, title='Engineer')
        cls.other_company = Company.objects.create(workspace=cls.workspace, name='Other')
        cls.independent_job = JobOpportunity.objects.create(workspace=cls.workspace, title='Independent')
        foreign_user = get_user_model().objects.create_user('contact-foreign')
        cls.foreign_job = JobOpportunity.objects.create(
            workspace=foreign_user.memberships.get().workspace, title='Private job',
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse('contacts:create')

    def test_form_shows_workspace_jobs_with_company_metadata(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'contact-form.js')
        self.assertContains(response, f'data-company="{self.company.pk}"')
        self.assertContains(response, 'Engineer')
        self.assertContains(response, 'Independent')
        self.assertNotContains(response, 'Private job')
        self.assertFalse(Contact.objects.exists())

    def test_company_detail_links_to_prefilled_contact_form(self):
        company_url = self.company.get_absolute_url()
        create_url = f'{self.url}?company={self.company.pk}'
        self.assertContains(
            self.client.get(company_url),
            f'<a class="btn btn-primary btn-sm" href="{create_url}">Add contact</a>',
            html=True,
        )
        response = self.client.get(create_url)
        self.assertEqual(response.context['form']['company'].value(), self.company.pk)
        self.assertEqual(response.context['cancel_url'], company_url)
        self.assertContains(response, f'<a href="{company_url}">Back to company</a>', html=True)
        self.assertContains(
            response, f'<a class="btn btn-outline-secondary" href="{company_url}">Cancel</a>',
            html=True,
        )
        self.assertFalse(Contact.objects.exists())

    def test_create_from_company_saves_link_and_appears_on_company_page(self):
        create_url = f'{self.url}?company={self.company.pk}'
        form_response = self.client.get(create_url)
        response = self.client.post(create_url, {
            'first_name': 'Alex', 'company': form_response.context['form']['company'].value(),
        })
        contact = Contact.objects.get()
        self.assertRedirects(response, contact.get_absolute_url())
        self.assertEqual(contact.company, self.company)
        self.assertEqual(contact.workspace, self.workspace)
        self.assertFalse(contact.job_links.exists())
        self.assertContains(self.client.get(self.company.get_absolute_url()), contact.get_absolute_url())

    def test_company_context_preserved_after_validation_error(self):
        response = self.client.post(f'{self.url}?company={self.company.pk}', {
            'company': self.company.pk, 'email': 'invalid',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('first_name', response.context['form'].errors)
        self.assertIn('email', response.context['form'].errors)
        self.assertEqual(response.context['form']['company'].value(), str(self.company.pk))
        self.assertEqual(response.context['cancel_url'], self.company.get_absolute_url())
        self.assertFalse(Contact.objects.exists())

    def test_company_prefill_rejects_inaccessible_or_invalid_companies(self):
        foreign_company = Company.objects.create(
            workspace=self.foreign_job.workspace, name='Private company',
        )
        for company_id in (foreign_company.pk, uuid4(), 'invalid'):
            for method in ('get', 'post'):
                with self.subTest(company_id=company_id, method=method):
                    response = getattr(self.client, method)(f'{self.url}?company={company_id}')
                    self.assertEqual(response.status_code, 404)
                    self.assertNotContains(response, 'Private company', status_code=404)
        self.assertFalse(Contact.objects.exists())

    def test_normal_contact_form_keeps_contacts_return_link(self):
        response = self.client.get(self.url)
        self.assertIsNone(response.context['form']['company'].value())
        self.assertContains(
            response, f'<a href="{reverse("contacts:list")}">Back to contacts</a>', html=True,
        )

    def test_job_screens_link_to_contact_creation_with_job_and_company_selected(self):
        create_url = f'{self.url}?job={self.job.pk}'
        for url, label in (
            (self.job.get_absolute_url(), 'Add contact'),
            (reverse('jobs:contact_add', args=[self.job.pk]), 'Create new contact'),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, f'href="{create_url}"')
                self.assertContains(response, label)
        response = self.client.get(create_url)
        self.assertEqual(response.context['form']['company'].value(), self.company.pk)
        self.assertEqual(response.context['form']['job'].value(), self.job.pk)
        self.assertContains(response,
            f'<a href="{self.job.get_absolute_url()}">Back to job</a>', html=True)
        self.assertContains(response,
            f'<a class="btn btn-outline-secondary" href="{self.job.get_absolute_url()}">Cancel</a>', html=True)
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(JobContact.objects.exists())

    def test_create_from_job_links_contact_and_returns_to_job(self):
        for job in (self.job, self.independent_job):
            with self.subTest(job=job):
                create_url = f'{self.url}?job={job.pk}'
                form = self.client.get(create_url).context['form']
                response = self.client.post(create_url, {
                    'first_name': 'Alex', 'job': form['job'].value(),
                    'company': form['company'].value() or '',
                    'workspace': self.foreign_job.workspace_id,
                })
                self.assertRedirects(response, job.get_absolute_url())
                contact = job.contacts.get()
                self.assertEqual(contact.company_id, job.company_id)
                self.assertEqual(contact.workspace, self.workspace)
                self.assertContains(self.client.get(job.get_absolute_url()), contact.get_absolute_url())

    def test_job_context_and_values_preserved_after_validation_error(self):
        response = self.client.post(f'{self.url}?job={self.job.pk}', {
            'company': self.company.pk, 'job': self.job.pk, 'email': 'invalid',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('first_name', response.context['form'].errors)
        self.assertIn('email', response.context['form'].errors)
        self.assertEqual(response.context['form']['job'].value(), str(self.job.pk))
        self.assertEqual(response.context['form']['company'].value(), str(self.company.pk))
        self.assertEqual(response.context['cancel_url'], self.job.get_absolute_url())
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(JobContact.objects.exists())

    def test_job_prefill_rejects_inaccessible_or_invalid_jobs(self):
        for job_id in (self.foreign_job.pk, uuid4(), 'invalid'):
            for method in ('get', 'post'):
                with self.subTest(job_id=job_id, method=method):
                    payload = {
                        'first_name': 'Alex', 'company': self.company.pk, 'job': self.job.pk,
                    } if method == 'post' else {}
                    response = getattr(self.client, method)(f'{self.url}?job={job_id}', payload)
                    self.assertEqual(response.status_code, 404)
                    self.assertNotContains(response, 'Private job', status_code=404)
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(JobContact.objects.exists())

    def test_changed_or_removed_job_selection_does_not_link_original_job(self):
        for selected_job in ('', str(self.independent_job.pk)):
            with self.subTest(selected_job=selected_job):
                response = self.client.post(f'{self.url}?job={self.job.pk}', {
                    'first_name': 'Alex', 'job': selected_job,
                })
                contact = Contact.objects.latest('created_at')
                self.assertRedirects(response, contact.get_absolute_url())
                self.assertEqual(contact.job_links.count(), int(bool(selected_job)))
                self.assertFalse(self.job.contacts.exists())

    def test_failed_job_link_from_job_page_rolls_back_contact(self):
        with patch('contacts.forms.JobContact.objects.get_or_create', side_effect=IntegrityError('conflict')):
            response = self.client.post(f'{self.url}?job={self.job.pk}', {
                'first_name': 'Alex', 'company': self.company.pk, 'job': self.job.pk,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertEqual(response.context['cancel_url'], self.job.get_absolute_url())
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(JobContact.objects.exists())

    def test_create_and_link_in_one_submission(self):
        response = self.client.post(self.url, {
            'first_name': 'Alex', 'company': self.company.pk, 'job': self.job.pk,
        })
        contact = Contact.objects.get()
        self.assertRedirects(response, contact.get_absolute_url())
        self.assertEqual(contact.company, self.company)
        self.assertEqual(contact.job_links.get().job, self.job)
        self.assertContains(self.client.get(contact.get_absolute_url()), self.job.get_absolute_url())

    def test_optional_company_and_job(self):
        for extra in ({}, {'company': self.company.pk}, {'job': self.job.pk}, {'job': self.independent_job.pk}):
            with self.subTest(extra=extra):
                response = self.client.post(self.url, {'first_name': 'Alex', **extra})
                self.assertEqual(response.status_code, 302)
        self.assertEqual(Contact.objects.count(), 4)
        self.assertEqual(JobContact.objects.count(), 2)

    def test_invalid_relationships_create_nothing(self):
        for extra, field in (
            ({'company': self.other_company.pk, 'job': self.job.pk}, 'job'),
            ({'company': self.company.pk, 'job': self.independent_job.pk}, 'job'),
            ({'job': self.foreign_job.pk}, 'job'),
            ({'job': 'invalid'}, 'job'),
        ):
            with self.subTest(extra=extra):
                response = self.client.post(self.url, {'first_name': 'Alex', **extra})
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['form'].errors)
                self.assertFalse(Contact.objects.exists())
                self.assertFalse(JobContact.objects.exists())

    def test_invalid_contact_preserves_job_selection(self):
        response = self.client.post(self.url, {'company': self.company.pk, 'job': self.job.pk})
        self.assertIn('first_name', response.context['form'].errors)
        self.assertEqual(response.context['form']['job'].value(), str(self.job.pk))
        self.assertFalse(Contact.objects.exists())

    def test_failed_link_rolls_back_contact(self):
        with patch('contacts.forms.JobContact.objects.get_or_create', side_effect=IntegrityError('conflict')):
            response = self.client.post(self.url, {'first_name': 'Alex', 'job': self.job.pk})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertFalse(Contact.objects.exists())

    def test_create_company_and_networking_contact_without_job(self):
        response = self.client.post(self.url, {
            'first_name': 'Alex', 'relationship_type': 'professional_contact',
            'create_company': 'on', 'related-name': '  Networking   Co  ',
            'related-website': 'https://example.com',
            'workspace': self.foreign_job.workspace_id,
            'related-workspace': self.foreign_job.workspace_id,
        })
        contact = Contact.objects.get()
        self.assertRedirects(response, contact.get_absolute_url())
        self.assertEqual(contact.company.name, 'Networking Co')
        self.assertEqual(contact.company.website, 'https://example.com')
        self.assertEqual(contact.company.workspace, self.workspace)
        self.assertEqual(contact.workspace, self.workspace)
        self.assertEqual(contact.relationship_type, 'professional_contact')
        self.assertFalse(contact.job_links.exists())
        self.assertEqual(JobOpportunity.objects.count(), 3)

    def test_new_company_only_requires_name_and_ignores_stale_relationships(self):
        response = self.client.post(self.url, {
            'first_name': 'Alex', 'create_company': 'on', 'related-name': 'Networking Co',
            'company': 'invalid', 'job': self.foreign_job.pk,
        })
        self.assertEqual(response.status_code, 302)
        contact = Contact.objects.get()
        self.assertEqual(contact.company.name, 'Networking Co')
        self.assertEqual(contact.company.website, '')
        self.assertFalse(contact.job_links.exists())

    def test_unchecked_company_option_ignores_stale_fields(self):
        response = self.client.post(self.url, {
            'first_name': 'Alex', 'company': self.company.pk, 'job': self.job.pk,
            'related-name': 'Ignored', 'related-website': 'invalid',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Contact.objects.get().company, self.company)
        self.assertEqual(Contact.objects.get().job_links.get().job, self.job)
        self.assertEqual(Company.objects.count(), 2)

    def test_invalid_company_preserves_contact_and_company_values(self):
        for extra, field in (
            ({'related-name': ''}, 'name'),
            ({'related-name': '  ACME  '}, 'name'),
            ({'related-name': 'Networking Co', 'related-website': 'invalid'}, 'website'),
        ):
            with self.subTest(extra=extra):
                response = self.client.post(self.url, {
                    'first_name': 'Alex', 'create_company': 'on', **extra,
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['inline_form'].errors)
                self.assertEqual(response.context['form']['first_name'].value(), 'Alex')
                self.assertEqual(response.context['inline_form']['name'].value(), extra['related-name'])
                self.assertTrue(response.context['form']['create_company'].value())
                self.assertContains(response, 'id="inline-related-fields" data-inline-fields >')
                self.assertFalse(Contact.objects.exists())
                self.assertEqual(Company.objects.count(), 2)

    def test_invalid_contact_does_not_create_company_and_both_forms_show_errors(self):
        for name in ('Networking Co', ''):
            with self.subTest(name=name):
                response = self.client.post(self.url, {'create_company': 'on', 'related-name': name})
                self.assertIn('first_name', response.context['form'].errors)
                if not name:
                    self.assertIn('name', response.context['inline_form'].errors)
                self.assertFalse(Contact.objects.exists())
                self.assertEqual(Company.objects.count(), 2)

    def test_failed_contact_save_rolls_back_new_company(self):
        with patch('contacts.models.Contact.save', side_effect=IntegrityError('conflict')):
            response = self.client.post(self.url, {
                'first_name': 'Alex', 'create_company': 'on', 'related-name': 'Networking Co',
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertFalse(Contact.objects.exists())
        self.assertEqual(Company.objects.count(), 2)

    def test_get_shows_quick_company_option_without_creating_records(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'Create new company')
        self.assertContains(response, 'related-name')
        self.assertContains(response, 'related-website')
        self.assertContains(response, 'inline-related-form.js')
        self.assertContains(response, 'hidden disabled')
        self.assertFalse(Contact.objects.exists())
        self.assertEqual(Company.objects.count(), 2)

    def test_edit_preserves_existing_links_and_roles(self):
        contact = Contact.objects.create(workspace=self.workspace, first_name='Alex')
        self.assertNotContains(self.client.get(reverse('contacts:update', args=[contact.pk])), 'Create new company')
        link = JobContact.objects.create(job=self.job, contact=contact, role='recruiter', notes='Keep')
        response = self.client.post(reverse('contacts:update', args=[contact.pk]), {'first_name': 'Updated'})
        self.assertRedirects(response, contact.get_absolute_url())
        link.refresh_from_db()
        self.assertEqual((link.role, link.notes), ('recruiter', 'Keep'))


class ContactJobFilteringTests(SimpleTestCase):
    def test_company_changes_filter_jobs_and_clear_incompatible_selection(self):
        runtime = shutil.which('node')
        jsc = Path('/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc')
        if not runtime and jsc.is_file():
            runtime = str(jsc)
        if not runtime:
            self.skipTest('Node or JavaScriptCore is required.')
        harness = """
function assert(value) { if (!value) throw new Error('Job filtering failed'); }
const company = {value: '', addEventListener(event, callback) { this.change = callback; }};
const createCompany = {checked: false, addEventListener(event, callback) { this.change = callback; }};
const jobField = {hidden: false};
const job = {value: 'a', options: [
  {value: '', dataset: {}}, {value: 'a', dataset: {company: 'acme'}},
  {value: 'b', dataset: {company: 'other'}}, {value: 'c', dataset: {company: ''}},
], replaceChildren(...options) { this.options = options; }, closest() { return jobField; }};
globalThis.document = {getElementById(id) {
  return {id_company: company, id_job: job, id_create_company: createCompany}[id];
}};
"""
        scenarios = """
assert(job.options.length === 4 && job.value === 'a');
company.value = 'acme'; company.change();
assert(job.options.length === 2 && job.value === 'a');
company.value = 'other'; company.change();
assert(job.options.length === 2 && job.options[1].value === 'b' && job.value === '');
company.value = ''; company.change();
assert(job.options.length === 4);
job.value = 'c'; company.value = 'acme'; company.change();
assert(job.value === '');
company.value = 'empty'; company.change();
assert(job.options.length === 1 && job.options[0].value === '');
company.value = 'acme'; company.change(); job.value = 'a';
createCompany.checked = true; createCompany.change();
assert(job.disabled && jobField.hidden && job.value === '');
createCompany.checked = false; createCompany.change();
assert(!job.disabled && !jobField.hidden && job.options.length === 2);
"""
        with TemporaryDirectory() as directory:
            script = Path(directory) / 'contact-filter.js'
            script.write_text(harness + (settings.BASE_DIR / 'static/js/contact-form.js').read_text() + scenarios)
            result = subprocess.run([runtime, str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
