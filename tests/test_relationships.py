import uuid
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, Client
from django.urls import reverse
from companies.models import Company
from companies.forms import CompanyForm
from contacts.models import Contact
from contacts.forms import ContactForm


class RelationshipTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('owner')
        cls.other = get_user_model().objects.create_user('other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme', industry='Technology')
        cls.foreign_company = Company.objects.create(workspace=cls.foreign, name='Secret company')
        cls.contact = Contact.objects.create(workspace=cls.workspace, first_name='Alice', last_name='Smith', company=cls.company, email='alice@example.com', job_title='Engineer', relationship_type='recruiter')
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign, first_name='Secret contact', company=cls.foreign_company)

    def setUp(self):
        self.client.force_login(self.user)

    def entities(self):
        return [('companies', Company, self.company, self.foreign_company, {'name':'New company'}), ('contacts', Contact, self.contact, self.foreign_contact, {'first_name':'New contact'})]

    def test_all_routes_require_authentication(self):
        self.client.logout()
        for app, model, own, foreign, data in self.entities():
            for action in ['list','create','detail','update','delete']:
                url = reverse(f'{app}:{action}', args=[own.pk] if action in ['detail','update','delete'] else [])
                for method in ['get','post']:
                    response = getattr(self.client, method)(url, data)
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(response.url.startswith('/login/'))

    def test_minimal_create_ignores_client_ownership(self):
        for app, model, own, foreign, data in self.entities():
            response = self.client.post(reverse(f'{app}:create'), {**data,'workspace':self.foreign.pk, 'workspace_id':self.foreign.pk})
            self.assertEqual(response.status_code,302)
            record = model.objects.get(**data)
            self.assertEqual(record.workspace, self.workspace)
            self.assertIsInstance(record.pk,uuid.UUID)
            self.assertIsNotNone(record.created_at.utcoffset())
            if app == 'contacts': self.assertIsNone(record.company)

    def test_update_and_detail(self):
        for app, model, own, foreign, data in self.entities():
            self.assertEqual(self.client.get(own.get_absolute_url()).status_code,200)
            self.assertEqual(self.client.get(reverse(f'{app}:update',args=[own.pk])).status_code,200)
            response=self.client.post(reverse(f'{app}:update',args=[own.pk]),{**data,'workspace':self.foreign.pk})
            self.assertRedirects(response, own.get_absolute_url())
            own.refresh_from_db()
            self.assertEqual(own.workspace,self.workspace)
            self.assertEqual(getattr(own,next(iter(data))),next(iter(data.values())))

    def test_foreign_objects_return_404_for_read_edit_delete(self):
        for app, model, own, foreign, data in self.entities():
            for action in ['detail','update','delete']:
                for method in ['get','post']:
                    with self.subTest(app=app,action=action,method=method):
                        self.assertEqual(getattr(self.client,method)(reverse(f'{app}:{action}',args=[foreign.pk]),data).status_code,405 if action == 'detail' and method == 'post' else 404)
            foreign.refresh_from_db()
            self.assertEqual(foreign.workspace,self.foreign)

    def test_superuser_is_also_scoped(self):
        self.user.is_superuser=True
        self.user.save()
        self.test_foreign_objects_return_404_for_read_edit_delete()

    def test_lists_and_search_do_not_leak(self):
        for app, model, own, foreign, data in self.entities():
            response=self.client.get(reverse(f'{app}:list'),{'workspace':self.foreign.pk})
            self.assertEqual(list(response.context['object_list']),[own])
            response=self.client.get(reverse(f'{app}:list'),{'q':'Secret'})
            self.assertEqual(list(response.context['object_list']),[])

    def test_company_selection_is_scoped_and_forgery_rejected(self):
        form=ContactForm(workspace=self.workspace)
        self.assertEqual(list(form.fields['company'].queryset),[self.company])
        for url in [reverse('contacts:create'),reverse('contacts:update',args=[self.contact.pk])]:
            response=self.client.post(url,{'first_name':'Forged','company':self.foreign_company.pk})
            self.assertEqual(response.status_code,200)
            self.assertIn('company',response.context['form'].errors)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.first_name,'Alice')
        self.assertFalse(Contact.objects.filter(first_name='Forged').exists())

    def test_model_rejects_foreign_company(self):
        self.contact.company=self.foreign_company
        with self.assertRaises(ValidationError): self.contact.full_clean()

    def test_company_normalization_and_duplicates(self):
        form=CompanyForm({'name':'  New   Company  '},workspace=self.workspace)
        self.assertTrue(form.is_valid(),form.errors)
        company=form.save()
        self.assertEqual(company.name,'New Company')
        form=CompanyForm({'name':'new company'},workspace=self.workspace)
        self.assertFalse(form.is_valid())
        self.assertIn('name',form.errors)
        self.assertTrue(CompanyForm({'name':'new company'},workspace=self.foreign).is_valid())
        self.assertTrue(CompanyForm({'name':'New Company'},instance=company,workspace=self.workspace).is_valid())
        with self.assertRaises(IntegrityError),transaction.atomic():
            Company.objects.create(workspace=self.workspace,name='NEW COMPANY')

    def test_duplicate_update_is_invalid(self):
        second=Company.objects.create(workspace=self.workspace,name='Second')
        response=self.client.post(reverse('companies:update',args=[second.pk]),{'name':' acme '})
        self.assertEqual(response.status_code,200)
        self.assertIn('name',response.context['form'].errors)
        second.refresh_from_db()
        self.assertEqual(second.name,'Second')

    def test_required_fields_and_invalid_values(self):
        for form_class in [CompanyForm,ContactForm]:
            self.assertFalse(form_class({},workspace=self.workspace).is_valid())
        for values in [{'first_name':'A','email':'bad'},{'first_name':'A','linkedin_url':'javascript:alert(1)'},{'first_name':'A','relationship_type':'invalid'}]:
            self.assertFalse(ContactForm(values,workspace=self.workspace).is_valid())
        self.assertFalse(CompanyForm({'name':'A','website':'ftp://example.com'},workspace=self.workspace).is_valid())

    def test_company_multiple_contacts_and_detail_links(self):
        second=Contact.objects.create(workspace=self.workspace,first_name='Bob',company=self.company)
        response=self.client.get(self.company.get_absolute_url())
        self.assertContains(response,self.contact.get_absolute_url())
        self.assertContains(response,second.get_absolute_url())
        self.assertEqual(self.company.contacts.count(),2)
        self.assertEqual(self.client.get(reverse('companies:list')).context['object_list'][0].contact_count,2)

    def test_get_delete_is_confirmation_and_post_deletes(self):
        for app, model, own, foreign, data in self.entities():
            url=reverse(f'{app}:delete',args=[own.pk])
            self.assertContains(self.client.get(url),'Confirm delete')
            self.assertTrue(model.objects.filter(pk=own.pk).exists())
            self.assertRedirects(self.client.post(url),reverse(f'{app}:list'))
            self.assertFalse(model.objects.filter(pk=own.pk).exists())
        self.assertTrue(Company.objects.filter(pk=self.foreign_company.pk).exists())

    def test_company_deletion_preserves_contacts(self):
        self.client.post(reverse('companies:delete',args=[self.company.pk]))
        self.contact.refresh_from_db()
        self.assertIsNone(self.contact.company_id)
        self.assertEqual(self.contact.workspace,self.workspace)
        self.assertEqual(self.contact.email,'alice@example.com')
        self.foreign_contact.refresh_from_db()
        self.assertEqual(self.foreign_contact.company,self.foreign_company)

    def test_contact_deletion_preserves_company(self):
        self.client.post(reverse('contacts:delete',args=[self.contact.pk]))
        self.assertTrue(Company.objects.filter(pk=self.company.pk).exists())

    def test_csrf_protects_all_writes(self):
        client=Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        for app,model,own,foreign,data in self.entities():
            for action in ['create','update','delete']:
                url=reverse(f'{app}:{action}',args=[] if action=='create' else [own.pk])
                self.assertEqual(client.post(url,data).status_code,403)

    def test_search_fields_and_relationship_filter(self):
        for query in ['alice','SMITH','Alice Smith','example.com','engineer','ACME']:
            response=self.client.get(reverse('contacts:list'),{'q':query})
            self.assertEqual(list(response.context['object_list']),[self.contact])
        for query in ['acme','TECHNOLOGY']:
            self.assertEqual(list(self.client.get(reverse('companies:list'),{'q':query}).context['object_list']),[self.company])
        self.assertEqual(len(self.client.get(reverse('contacts:list'),{'relationship_type':'recruiter'}).context['object_list']),1)
        self.assertEqual(len(self.client.get(reverse('contacts:list'),{'relationship_type':'referral'}).context['object_list']),0)

    def test_sorting_pagination_and_query_preservation(self):
        for i in range(30):
            Company.objects.create(workspace=self.workspace,name=f'Page company {i:02d}')
            Contact.objects.create(workspace=self.workspace,first_name=f'Page contact {i:02d}')
        for app in ['companies','contacts']:
            response=self.client.get(reverse(f'{app}:list'),{'q':'Page','sort':'name'})
            self.assertEqual(len(response.context['object_list']),25)
            self.assertEqual(response.context['paginator'].count,30)
            self.assertContains(response,'page=2')
            self.assertContains(response,'q=Page')
            response2=self.client.get(reverse(f'{app}:list'),{'q':'Page','sort':'name','page':2})
            self.assertEqual(len(response2.context['object_list']),5)
            self.assertTrue(set(response.context['object_list']).isdisjoint(response2.context['object_list']))
            descending=self.client.get(reverse(f'{app}:list'),{'q':'Page','sort':'-name'})
            self.assertIn('29',str(descending.context['object_list'][0]))
            self.assertEqual(self.client.get(reverse(f'{app}:list'),{'sort':'invalid_sql'}).status_code,200)

    def test_html_is_escaped(self):
        self.contact.notes='<script>alert(1)</script>'
        self.contact.save()
        response=self.client.get(self.contact.get_absolute_url())
        self.assertContains(response,'&lt;script&gt;')
        self.assertNotContains(response,'<script>alert(1)</script>')

    def test_delete_requires_post(self):
        for app, model, own, foreign, data in self.entities():
            self.assertEqual(self.client.delete(reverse(f'{app}:delete',args=[own.pk])).status_code,405)
            self.assertTrue(model.objects.filter(pk=own.pk).exists())
