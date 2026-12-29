from decimal import Decimal
from datetime import date, timedelta
from html import unescape
import re
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity as Job, JobContact
from jobs.forms import JobForm


class JobTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('jobowner')
        cls.other = get_user_model().objects.create_user('jobother')
        cls.ws = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.ws,name='Acme')
        cls.other_company = Company.objects.create(workspace=cls.foreign,name='Secret')
        cls.job = Job.objects.create(workspace=cls.ws,title='Engineer',company=cls.company,job_description='Python systems',notes='Referral')
        cls.foreign_job = Job.objects.create(workspace=cls.foreign,title='Secret job')
        cls.contact = Contact.objects.create(workspace=cls.ws,first_name='Alice')
        cls.other_contact = Contact.objects.create(workspace=cls.foreign,first_name='Secret')

    def setUp(self):
        self.client.force_login(self.user)

    def test_minimal_create_defaults_and_ownership(self):
        response = self.client.post(reverse('jobs:create'),{'title':'Minimal','workspace':self.foreign.pk})
        self.assertEqual(response.status_code,302)
        job = Job.objects.get(title='Minimal')
        self.assertEqual(job.workspace,self.ws)
        self.assertEqual((job.status,job.interest,job.currency),('identified','medium','USD'))
        self.assertEqual(job.networking_status, Job.NetworkingStatus.NOT_ASSESSED)
        self.assertIsNone(job.company)
        self.assertEqual(job.contacts.count(),0)

    def test_forms_pages_crud_and_inline(self):
        for url in [reverse('jobs:list'),reverse('jobs:create'),self.job.get_absolute_url(),reverse('jobs:update',args=[self.job.pk])]:
            self.assertEqual(self.client.get(url).status_code,200)
        response=self.client.post(reverse('jobs:update',args=[self.job.pk]),{'title':'Updated','salary_min':'100','salary_max':'200','date_applied':'2026-11-01'})
        self.assertEqual(response.status_code,302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.salary_min,Decimal('100'))
        response=self.client.post(reverse('jobs:status',args=[self.job.pk]),{'status':'interviewing','interest':'high','title':'Ignored'})
        self.assertEqual(response.status_code,302)
        self.job.refresh_from_db()
        self.assertEqual((self.job.status,self.job.interest,self.job.title),('interviewing','high','Updated'))
        self.assertEqual(self.client.post(reverse('jobs:status',args=[self.job.pk]),{'status':'bad','interest':'high'}).status_code,200)
        url=reverse('jobs:delete',args=[self.job.pk])
        self.assertContains(self.client.get(url),'Confirm delete')
        self.assertTrue(Job.objects.filter(pk=self.job.pk).exists())
        self.assertEqual(self.client.delete(url).status_code,405)
        self.assertEqual(self.client.post(url).status_code,302)
        self.assertTrue(Contact.objects.filter(pk=self.contact.pk).exists())

    def test_validation(self):
        for data in [{},{'title':'A','salary_min':'-1'},{'title':'A','salary_max':'-1'},{'title':'A','salary_min':'10','salary_max':'9'},{'title':'A','date_applied':'bad'},{'title':'A','currency':'US'},{'title':'A','job_url':'javascript:alert(1)'},{'title':'A','status':'bad'},{'title':'A','company':self.other_company.pk}]:
            self.assertFalse(JobForm(data,workspace=self.ws).is_valid(),data)
        for status in Job.Status.values:
            self.assertTrue(JobForm({'title':'A','status':status},workspace=self.ws).is_valid())
        for interest in Job.Interest.values:
            self.assertTrue(JobForm({'title':'A','interest':interest},workspace=self.ws).is_valid())
        with self.assertRaises(IntegrityError),transaction.atomic():
            Job.objects.create(workspace=self.ws,title='Invalid',salary_min=10,salary_max=9)
        self.job.company=self.other_company
        with self.assertRaises(ValidationError): self.job.full_clean()

    def test_workspace_isolation(self):
        for superuser in [False,True]:
            self.user.is_superuser=superuser;self.user.save()
            for action in ['detail','update','delete','status']:
                url=reverse(f'jobs:{action}',args=[self.foreign_job.pk])
                for method in (['post'] if action=='status' else ['get','post']):
                    self.assertEqual(getattr(self.client,method)(url,{'title':'Attack','status':'applied','interest':'low'}).status_code,405 if action == 'detail' and method == 'post' else 404)
        self.assertNotContains(self.client.get(reverse('jobs:list')),'Secret job')
        self.assertNotContains(self.client.get(reverse('jobs:create')),'Secret</option>')

    def test_search_filters_order_pagination(self):
        closed=Job.objects.create(workspace=self.ws,title='Closed position',status='closed')
        for q in ['Engineer','Acme','systems','Referral']:
            self.assertEqual(list(self.client.get(reverse('jobs:list'),{'q':q}).context['object_list']),[self.job])
        self.assertNotIn(closed,self.client.get(reverse('jobs:list')).context['object_list'])
        self.assertIn(closed,self.client.get(reverse('jobs:list'),{'status':'all'}).context['object_list'])
        self.assertEqual(list(self.client.get(reverse('jobs:list'),{'status':'closed'}).context['object_list']),[closed])
        for i in range(30): Job.objects.create(workspace=self.ws,title=f'Page {i:02}',interest='high',remote_type='remote')
        params={'q':'Page','interest':'high','remote_type':'remote','sort':'title'}
        response=self.client.get(reverse('jobs:list'),params)
        self.assertEqual(len(response.context['object_list']),25)
        self.assertEqual(response.context['paginator'].count,30)
        self.assertContains(response,'page=2')
        self.assertContains(response,'interest=high')
        self.assertEqual(len(self.client.get(reverse('jobs:list'),{**params,'page':2}).context['object_list']),5)
        self.assertEqual(self.client.get(reverse('jobs:list'),{'interest':'low'}).context['paginator'].count,0)
        self.assertEqual(self.client.get(reverse('jobs:list'),{'remote_type':'hybrid'}).context['paginator'].count,0)
        for sort in ['interest','-interest','updated','-updated','applied','-applied','invalid']:
            self.assertEqual(self.client.get(reverse('jobs:list'),{'sort':sort}).status_code,200)

    def test_associations_roles_multiple_jobs_and_removal(self):
        url=reverse('jobs:contact_add',args=[self.job.pk])
        self.assertEqual(self.client.get(url).status_code,200)
        self.assertEqual(self.client.post(url,{'contact':self.contact.pk,'role':'recruiter'}).status_code,302)
        link=self.job.contact_links.get()
        self.assertEqual(self.client.post(reverse('jobs:contact_update',args=[self.job.pk,link.pk]),{'contact':self.contact.pk,'role':'referral','notes':'Introduced'}).status_code,302)
        link.refresh_from_db();self.assertEqual(link.role,'referral')
        self.assertEqual(self.client.post(url,{'contact':self.contact.pk,'role':'other'}).status_code,200)
        second=Contact.objects.create(workspace=self.ws,first_name='Bob')
        JobContact.objects.create(job=self.job,contact=second)
        another=Job.objects.create(workspace=self.ws,title='Another job')
        JobContact.objects.create(job=another,contact=self.contact)
        self.assertEqual(self.job.contacts.count(),2)
        self.assertEqual(self.contact.jobs.count(),2)
        self.assertContains(self.client.get(self.contact.get_absolute_url()),another.get_absolute_url())
        url=reverse('jobs:contact_delete',args=[self.job.pk,link.pk])
        self.assertContains(self.client.get(url),'Confirm delete')
        self.assertEqual(self.client.post(url).status_code,302)
        self.assertTrue(Contact.objects.filter(pk=self.contact.pk).exists())

    def test_company_contact_counts(self):
        self.contact.company = self.company
        self.contact.save()
        Contact.objects.create(workspace=self.ws, first_name='Bob', company=self.company)
        JobContact.objects.create(job=self.job, contact=self.contact)
        another = Job.objects.create(workspace=self.ws, title='Another role', company=self.company)
        empty_company = Company.objects.create(workspace=self.ws, name='No contacts yet')
        empty_job = Job.objects.create(workspace=self.ws, title='Research role', company=empty_company)
        no_company = Job.objects.create(workspace=self.ws, title='No company')
        # Even malformed associations must not expose another workspace's contacts.
        Contact.objects.filter(pk=self.other_contact.pk).update(company=self.company)
        # Joining job activities must not multiply the company's contact count.
        for i in range(2):
            Activity.objects.create(workspace=self.ws, job=self.job, created_by=self.user,
                                    subject=f'Note {i}')

        response = self.client.get(reverse('jobs:list'))
        counts = {job.pk: job.company_contact_count for job in response.context['object_list']}
        self.assertEqual(counts, {self.job.pk: 2, another.pk: 2, empty_job.pk: 0, no_company.pk: 0})
        self.assertContains(response, 'Company contacts')
        self.assertContains(response, '<td>2</td>', count=2, html=True)
        self.assertContains(response, '<span class="badge text-bg-warning" title="Research contacts">0</span>', count=2, html=True)
        empty_response = self.client.get(reverse('jobs:list'), {'q': 'No matching role'})
        self.assertContains(empty_response, '<td colspan="8">No matching jobs.</td>', html=True)

    def test_column_sort_orders(self):
        alpha = Company.objects.create(workspace=self.ws, name='alpha')
        beta = Company.objects.create(workspace=self.ws, name='Beta')
        first = Job.objects.create(workspace=self.ws, title='Sort alpha', company=alpha,
                                   status='applied', interest='low', date_applied=date(2026, 11, 2))
        second = Job.objects.create(workspace=self.ws, title='Sort Beta', company=beta,
                                    status='identified', interest='high', date_applied=date(2026, 11, 1))
        third = Job.objects.create(workspace=self.ws, title='Sort gamma',
                                   status='interviewing', interest='medium')
        Contact.objects.create(workspace=self.ws, first_name='Alpha contact', company=alpha)
        for i in range(2):
            Contact.objects.create(workspace=self.ws, first_name=f'Beta contact {i}', company=beta)
        orders = {
            'company': [first, second, third], '-company': [second, first, third],
            'title': [first, second, third], '-title': [third, second, first],
            'status': [first, second, third], '-status': [third, second, first],
            'interest': [first, third, second], '-interest': [second, third, first],
            'applied': [second, first, third], '-applied': [first, second, third],
            'contacts': [third, first, second], '-contacts': [second, first, third],
        }
        for sort, expected in orders.items():
            with self.subTest(sort=sort):
                response = self.client.get(reverse('jobs:list'), {'q': 'Sort', 'sort': sort})
                self.assertEqual(list(response.context['object_list']), expected)
                self.assertContains(response, f'value="{sort}" selected')
        response = self.client.get(reverse('jobs:list'), {'sort': 'invalid'})
        self.assertEqual(response.context['sort'], '-updated')

    def test_sort_heading_links_toggle_preserve_filters_and_reset_page(self):
        for i in range(26):
            job = Job.objects.create(workspace=self.ws, title=f'Page & sort {i:02}',
                                     interest='high', remote_type='remote')
            Job.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(days=365))
        filters = {'q': 'Page & sort', 'status': 'active', 'interest': 'high',
                   'remote_type': 'remote', 'inactive': '1'}
        for sort in ['company', 'title', 'contacts', 'status', 'interest', 'applied']:
            response = self.client.get(reverse('jobs:list'), {**filters, 'sort': sort, 'page': 2})
            headings = re.findall(r'<th scope="col" aria-sort="([^"]+)"><a [^>]*href="([^"]+)"', response.content.decode())
            self.assertEqual(len(headings), 8)
            self.assertEqual([direction for direction, _ in headings].count('ascending'), 1)
            for direction, href in headings:
                params = parse_qs(urlsplit(unescape(href)).query)
                self.assertNotIn('page', params)
                for key, value in filters.items():
                    self.assertEqual(params[key], [value])
                if direction == 'ascending':
                    self.assertEqual(params['sort'], ['-' + sort])
                    descending = self.client.get(reverse('jobs:list') + unescape(href))
                    self.assertEqual(descending.context['page_obj'].number, 1)
                    self.assertEqual(descending.context['paginator'].count, 26)
                    active_header = next(h for h in descending.context['sort_headers'] if h['direction'] == 'descending')
                    self.assertEqual(active_header['next_sort'], sort)
                    self.assertContains(descending, f'sort={sort}')

    def test_cross_workspace_associations_rejected(self):
        url=reverse('jobs:contact_add',args=[self.job.pk])
        self.assertEqual(self.client.post(url,{'contact':self.other_contact.pk,'role':'other'}).status_code,200)
        self.assertEqual(self.job.contacts.count(),0)
        with self.assertRaises(ValidationError): JobContact.objects.create(job=self.job,contact=self.other_contact)
        self.assertEqual(self.client.get(reverse('jobs:contact_add',args=[self.foreign_job.pk])).status_code,404)
        link=JobContact.objects.create(job=self.foreign_job,contact=self.other_contact)
        for action in ['contact_update','contact_delete']:
            self.assertEqual(self.client.post(reverse('jobs:'+action,args=[self.job.pk,link.pk]),{'contact':self.contact.pk,'role':'other'}).status_code,404)

    def test_deleting_company_and_contact_preserves_jobs(self):
        JobContact.objects.create(job=self.job,contact=self.contact)
        self.company.delete();self.contact.delete()
        self.job.refresh_from_db()
        self.assertIsNone(self.job.company)
        self.assertEqual(self.job.contact_links.count(),0)

    def test_login_and_csrf(self):
        secure=Client(enforce_csrf_checks=True);secure.force_login(self.user)
        for url in [reverse('jobs:create'),reverse('jobs:update',args=[self.job.pk]),reverse('jobs:delete',args=[self.job.pk]),reverse('jobs:status',args=[self.job.pk]),reverse('jobs:contact_add',args=[self.job.pk])]:
            self.assertEqual(secure.post(url,{'title':'No csrf'}).status_code,403)
        self.client.logout()
        for url in [reverse('jobs:list'),reverse('jobs:create'),self.job.get_absolute_url(),reverse('jobs:contact_add',args=[self.job.pk])]:
            self.assertEqual(self.client.get(url).status_code,302)

    def test_networking_status_create_edit_and_preserve(self):
        for value in Job.NetworkingStatus.values:
            with self.subTest(value=value):
                response = self.client.post(reverse('jobs:create'), {
                    'title': f'Network {value}', 'networking_status': value,
                })
                self.assertEqual(response.status_code, 302)
                self.assertEqual(Job.objects.get(title=f'Network {value}').networking_status, value)
        url = reverse('jobs:update', args=[self.job.pk])
        self.assertEqual(self.client.post(url, {
            'title': self.job.title, 'networking_status': 'warm_connection',
        }).status_code, 302)
        self.assertEqual(self.client.post(url, {'title': self.job.title}).status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'warm_connection')
        url = reverse('jobs:status', args=[self.job.pk])
        self.assertEqual(self.client.post(url, {
            'status': 'applied', 'interest': 'high', 'networking_status': 'referral_secured',
        }).status_code, 302)
        self.assertEqual(self.client.post(url, {'status': 'interviewing', 'interest': 'high'}).status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'referral_secured')
        self.assertEqual(self.job.status, 'interviewing')
        for url, data in [
            (url, {'status': 'applied', 'interest': 'high', 'networking_status': 'invalid'}),
            (reverse('jobs:update', args=[self.job.pk]), {'title': 'Invalid', 'networking_status': 'invalid'}),
        ]:
            self.assertEqual(self.client.post(url, data).status_code, 200)
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'referral_secured')

    def test_networking_filters_sorting_badges_and_referrer(self):
        jobs = [Job.objects.create(workspace=self.ws, title=f'Networking {value}',
                                   networking_status=value, interest='high')
                for value in Job.NetworkingStatus.values]
        Job.objects.filter(pk=self.foreign_job.pk).update(networking_status='cold', interest='high')
        url = reverse('jobs:list')
        for value, job in zip(Job.NetworkingStatus.values, jobs):
            response = self.client.get(url, {'networking_status': value, 'interest': 'high'})
            self.assertEqual(list(response.context['object_list']), [job])
            self.assertContains(response, job.get_networking_status_display())
            self.assertContains(response, f'value="{value}" selected')
            self.assertEqual(list(self.client.get(url).context['object_list']), [job])
        for sort, expected in [('networking', jobs), ('-networking', list(reversed(jobs)))]:
            response = self.client.get(url, {'q': 'Networking', 'sort': sort})
            self.assertEqual(list(response.context['object_list']), expected)
        self.client.get(url, {'reset': '1'})
        self.assertEqual(self.client.get(url).context['networking_status'], '')
        job = jobs[Job.NetworkingStatus.values.index('referral_secured')]
        JobContact.objects.create(job=job, contact=self.contact, role='referral', notes='Internal referral submitted')
        response = self.client.get(job.get_absolute_url())
        self.assertContains(response, 'Referral secured')
        self.assertContains(response, self.contact.get_absolute_url())
        self.assertContains(response, 'Internal referral submitted')
        # Linking a referrer does not overwrite the manually assessed networking status.
        JobContact.objects.create(job=jobs[1], contact=self.contact, role='referral')
        jobs[1].refresh_from_db()
        self.assertEqual(jobs[1].networking_status, 'cold')

    def test_interview_transition_preserves_manual_networking_status(self):
        for route, data in [
            ('update', {'title': self.job.title}),
            ('status', {'interest': 'high'}),
        ]:
            with self.subTest(route=route):
                Job.objects.filter(pk=self.job.pk).update(status='applied', networking_status='cold')
                url = reverse(f'jobs:{route}', args=[self.job.pk])
                response = self.client.post(url, {**data, 'status': 'interviewing', 'networking_status': 'cold'})
                self.assertEqual(response.status_code, 302)
                self.job.refresh_from_db()
                self.assertEqual(self.job.networking_status, 'cold')
                self.assertContains(self.client.get(self.job.get_absolute_url()), 'Cold / no connection')
                # Once interviewing, a manual change is retained on subsequent edits.
                self.assertEqual(self.client.post(url, {
                    **data, 'status': 'interviewing', 'networking_status': 'warm_connection',
                }).status_code, 302)
                self.job.refresh_from_db()
                self.assertEqual(self.job.networking_status, 'warm_connection')
        self.assertEqual(self.client.post(reverse('jobs:create'), {
            'title': 'Already interviewing', 'status': 'interviewing',
        }).status_code, 302)
        self.assertEqual(Job.objects.get(title='Already interviewing').networking_status, 'not_assessed')

    def test_interview_transition_with_partial_model_save(self):
        self.job.status = 'interviewing'
        self.job.save(update_fields=['status'])
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'not_assessed')
        self.job.networking_status = 'cold'
        self.job.save(update_fields=['networking_status'])
        self.job.notes = 'New note'
        self.job.save()
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'cold')
        self.job.status = 'applied'
        self.job.save()
        self.assertEqual(self.job.networking_status, 'cold')
        # An in-memory status change excluded from update_fields is not a transition.
        self.job.status = 'interviewing'
        self.job.save(update_fields=['notes'])
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.networking_status), ('applied', 'cold'))

    def test_outreach_plan_fields_filters_and_manual_independence(self):
        url = reverse('jobs:update', args=[self.job.pk])
        response = self.client.post(url, {'title': self.job.title, 'status': 'interviewing',
            'interest': 'medium', 'outreach_plan': 'full_sequence', 'networking_status': 'cold'})
        self.assertEqual(response.status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual((self.job.interest, self.job.outreach_plan, self.job.networking_status),
                         ('medium', 'full_sequence', 'cold'))
        response = self.client.get(reverse('jobs:list'), {'outreach_plan': 'full_sequence', 'interest': 'medium'})
        self.assertEqual(list(response.context['object_list']), [self.job])
        self.assertContains(response, 'Outreach plan')
        self.assertContains(response, 'Full sequence')
        response = self.client.get(self.job.get_absolute_url())
        for text in ['Where is the application', 'How much do you want', 'Which outreach', 'How far has outreach']:
            self.assertContains(response, text)
        form = response.context['status_form']
        self.assertEqual(list(form.fields)[:4], ['status', 'interest', 'outreach_plan', 'networking_status'])
        self.assertEqual(list(form.fields['networking_status'].choices), list(Job.NetworkingStatus.choices))
        self.assertNotIn('networking', Job.Status.values)
        self.assertNotIn('applied_working', Job.Status.values)
