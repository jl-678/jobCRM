import io
import tarfile
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity as Job
from tasks.models import Task
from tasks.forms import TaskForm
from scripts.restore_backup import restore


class PhaseBSecurityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('audited')
        cls.other = get_user_model().objects.create_user('private')
        cls.ws = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.ws, name='Company')
        cls.contact = Contact.objects.create(workspace=cls.ws, first_name='Contact')
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign, first_name='Private')
        cls.job = Job.objects.create(workspace=cls.ws, title='Job')
        cls.activity = Activity.objects.create(workspace=cls.ws, created_by=cls.user, subject='Meeting')
        cls.task = Task.objects.create(workspace=cls.ws, assigned_to=cls.user, title='Task')

    def setUp(self):
        self.client.force_login(self.user)

    def test_many_to_many_guards_cover_forward_and_reverse_operations(self):
        for record in [self.activity, self.task, self.job]:
            with self.subTest(model=type(record).__name__):
                with self.assertRaises(ValidationError), transaction.atomic(): record.contacts.add(self.foreign_contact)
                with self.assertRaises(ValidationError), transaction.atomic():
                    getattr(self.foreign_contact, {Activity: "activities", Task: "tasks", Job: "jobs"}[type(record)]).add(record)
                record.contacts.add(self.contact)
                self.assertEqual(list(record.contacts.all()), [self.contact])

    def test_stale_task_edit_cannot_undo_completion(self):
        original = TaskForm.is_valid
        def complete_while_form_is_validated(form):
            result = original(form)
            concurrent = Task.objects.get(pk=self.task.pk)
            concurrent.set_completed(True)
            return result
        with patch.object(TaskForm, 'is_valid', complete_while_form_is_validated):
            response = self.client.post(reverse('tasks:update', args=[self.task.pk]), {'title':'Edited task'})
        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, 'Edited task')
        self.assertEqual(self.task.status, 'completed')
        self.assertIsNotNone(self.task.completed_at)

    def test_malformed_return_urls_do_not_raise_or_leave_the_site(self):
        for target in ['not-a-view-name', 'https://evil.example/', '//evil.example/', '\\evil.example/', 'javascript:alert(1)']:
            response = self.client.post(reverse('tasks:complete', args=[self.task.pk]), {'next': target})
            self.assertEqual(response.status_code, 302)
            self.assertNotIn('evil.example', response.url)
            self.assertFalse(response.url.startswith('javascript:'))

    def test_all_read_write_paths_and_htmx_are_scoped(self):
        records = [
            ('companies', Company.objects.create(workspace=self.foreign, name='PRIVATE')),
            ('contacts', self.foreign_contact),
            ('jobs', Job.objects.create(workspace=self.foreign, title='PRIVATE')),
            ('activities', Activity.objects.create(workspace=self.foreign, created_by=self.other, subject='PRIVATE')),
            ('tasks', Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='PRIVATE')),
        ]
        for app, record in records:
            for action in ['detail', 'update', 'delete']:
                url = reverse(f'{app}:{action}', args=[record.pk])
                self.assertEqual(self.client.get(url, HTTP_HX_REQUEST='true').status_code, 404)
                self.assertEqual(self.client.post(url, {}, HTTP_HX_REQUEST='true').status_code, 405 if action == 'detail' else 404)

    def test_private_pages_are_not_cached_and_notes_are_escaped(self):
        payload = '<img src=x onerror=alert(1)><script>alert(2)</script>'
        for model, record in [(Activity, self.activity), (Job, self.job)]:
            model.objects.filter(pk=record.pk).update(**{'notes' if model is Activity else 'job_description': payload})
        for url in ['/', self.activity.get_absolute_url(), self.job.get_absolute_url(), self.task.get_absolute_url()]:
            response = self.client.get(url)
            self.assertIn('no-store', response['Cache-Control'])
            self.assertNotContains(response, '<img src=x')
        self.assertContains(self.client.get(self.activity.get_absolute_url()), '&lt;img')

    def test_common_lists_do_not_query_per_row(self):
        self.activity.contacts.add(self.contact); self.task.contacts.add(self.contact)
        urls = [reverse(app+':list') for app in ['activities','tasks','contacts','companies','jobs']]
        before = {}
        for url in urls:
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(url).status_code, 200)
            before[url] = len(queries)
        for i in range(12):
            contact = Contact.objects.create(workspace=self.ws, first_name=f'Contact {i}', company=self.company)
            job = Job.objects.create(workspace=self.ws, title=f'Job {i}', company=self.company)
            activity = Activity.objects.create(workspace=self.ws, created_by=self.user, subject=f'Activity {i}', job=job, company=self.company)
            task = Task.objects.create(workspace=self.ws, assigned_to=self.user, title=f'Task {i}', job=job, company=self.company)
            activity.contacts.add(contact); task.contacts.add(contact)
        for url in urls:
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(url).status_code, 200)
            self.assertLessEqual(len(queries), before[url] + 1, url)

    def test_public_static_storage_cannot_overlap_private_data(self):
        from jobs.checks import private_document_storage
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with override_settings(MEDIA_ROOT=root/'media', STATIC_ROOT=root/'media/public', STATICFILES_DIRS=[]):
                self.assertIn('jobs.E001', [error.id for error in private_document_storage(None)])
            database = {'default':{'ENGINE':'django.db.backends.sqlite3','NAME':root/'public/data.sqlite3'}}
            with patch('jobs.checks.settings.DATABASES', database), override_settings(MEDIA_ROOT=root/'media', STATIC_ROOT=root/'public', STATICFILES_DIRS=[]):
                self.assertIn('jobs.E002', [error.id for error in private_document_storage(None)])

    def test_docx_rejects_utf16_dtd_and_reports_decompression_failure(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from jobs.validators import validate_document
        content = io.BytesIO()
        with ZipFile(content, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE Types [<!ENTITY value "text">]><Types>&value;</Types>'.encode('utf-16'))
            archive.writestr('word/document.xml', '<document/>')
        with self.assertRaises(ValidationError):
            validate_document(SimpleUploadedFile('bad.docx', content.getvalue()))
        import zlib
        with patch('jobs.validators.ZipFile', side_effect=zlib.error('malformed stream')):
            with self.assertRaises(ValidationError):
                validate_document(SimpleUploadedFile('bad.docx', b'not-a-zip'))

    def test_restore_rejects_aliases_and_links(self):
        for names in [('metadata.json','./metadata.json'), ('link',)]:
            with TemporaryDirectory() as directory:
                root = Path(directory)
                with tarfile.open(root/'bad.tar.gz','w:gz') as archive:
                    for name in names:
                        info = tarfile.TarInfo(name)
                        if name == 'link':
                            info.type=tarfile.SYMTYPE;info.linkname='/etc/passwd'
                            archive.addfile(info)
                        else:
                            info.size=2;archive.addfile(info,io.BytesIO(b'{}'))
                with self.assertRaises(ValueError):restore(root/'bad.tar.gz',root/'stage')
                self.assertFalse((root/'stage').exists())


class ProductionHttpTests(TestCase):
    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=None,
                       ALLOWED_HOSTS=['testserver'], SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True)
    def test_tls_headers_host_validation_and_forwarding_default(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get('/login/', HTTP_X_FORWARDED_PROTO='https').status_code, 301)
        response = client.get('/login/', secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(response.cookies['csrftoken']['secure'])
        self.assertEqual(client.get('/health/', secure=True, HTTP_HOST='evil.example').status_code, 400)
        token = client.cookies['csrftoken'].value
        self.assertEqual(client.post('/login/', {'username':'nobody', 'password':'incorrect', 'csrfmiddlewaretoken':token}, secure=True, HTTP_ORIGIN='https://evil.example').status_code, 403)

    @override_settings(SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'))
    def test_forwarding_only_when_explicitly_configured(self):
        self.assertEqual(self.client.get('/login/', HTTP_X_FORWARDED_PROTO='https').status_code, 200)

    def test_gunicorn_refuses_unsafe_storage_before_serving(self):
        import runpy
        from django.core.management.base import SystemCheckError
        configuration = runpy.run_path(str(settings.BASE_DIR/'gunicorn.conf.py'))
        with TemporaryDirectory() as directory, override_settings(DEBUG=False, MEDIA_ROOT=directory, STATIC_ROOT=Path(directory)/'public'), patch('django.db.connections.close_all'):
            with self.assertRaises(SystemCheckError):
                configuration['on_starting'](None)
