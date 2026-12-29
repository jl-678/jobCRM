import io
import subprocess
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from api.models import ApiToken, DOCUMENTS_READ_SCOPE, READ_SCOPE
from api.pdf_worker import MAX_PAGES, MAX_TEXT_CHARS
from api.schema import build_schema
from core.models import WorkspaceMembership
from jobs.models import JobDocument, JobOpportunity


def pdf_bytes(texts=('Resume: led engineering teams', 'Cover letter: excited about the role'), *, password=None):
    """Real PDFs with fonts, text operators, page trees, and cross-reference tables."""
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')}))
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        content = DecodedStreamObject()
        content.set_data(f'BT /F1 12 Tf 72 720 Td ({text}) Tj ET'.encode('ascii'))
        page[NameObject('/Contents')] = writer._add_object(content)
    if password:
        writer.encrypt(password)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class DocumentApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('document-api-owner', is_superuser=True)
        cls.other = get_user_model().objects.create_user('document-api-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign_workspace = cls.other.memberships.get().workspace
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, title='Director')
        cls.foreign_job = JobOpportunity.objects.create(workspace=cls.foreign_workspace, title='Other job')
        cls.token, cls.secret = ApiToken.issue(user=cls.user, name='Documents', scopes=(READ_SCOPE, DOCUMENTS_READ_SCOPE))

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True, HTTP_AUTHORIZATION='Bearer ' + self.secret)
        self.original = pdf_bytes()
        self.document = self.make_document(self.original)

    def make_document(self, content, name='resume.pdf', *, foreign=False):
        return JobDocument.objects.create(workspace=self.foreign_workspace if foreign else self.workspace,
            job=self.foreign_job if foreign else self.job, uploaded_by=self.other if foreign else self.user,
            document_type='resume', original_filename=name, file=ContentFile(content, name=name))

    def url(self, action='text', identifier=None):
        return f'/api/v1/documents/{identifier or self.document.pk}/{action}/'

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()['error']['code'], code)
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertEqual(response['X-Request-ID'], response.json()['request_id'])

    def test_pdf_text_and_original_download_are_read_only(self):
        with self.document.file.open('rb') as stream:
            before = stream.read()
        with patch.object(self.document.file.storage, 'save') as save, patch.object(self.document.file.storage, 'delete') as delete:
            with self.assertLogs('api.access', level='INFO') as logs:
                response = self.client.get(self.url())
            self.assertEqual(response.status_code, 200, response.content)
            data = response.json()
            self.assertIn('Resume: led engineering teams', data['text'])
            self.assertIn('Cover letter: excited about the role', data['text'])
            self.assertEqual(data['page_count'], 2)
            self.assertEqual(data['empty_page_numbers'], [])
            self.assertEqual(data['extraction_method'], 'pypdf')
            self.assertEqual(data['id'], str(self.document.pk))
            self.assertEqual(data['job_id'], str(self.job.pk))
            self.assertEqual(data['original_filename'], 'resume.pdf')
            self.assertEqual(set(data), set(build_schema()['components']['schemas']['DocumentText']['required']))
            self.assertNotIn(self.document.file.name, response.content.decode())
            self.assertNotIn('led engineering', '\n'.join(logs.output))
            self.assertNotIn(self.secret, '\n'.join(logs.output))
            download = self.client.get(self.url('download'))
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download['Content-Type'], 'application/octet-stream')
            self.assertIn('attachment; filename="resume.pdf"', download['Content-Disposition'])
            self.assertEqual(download['Cache-Control'], 'no-store')
            self.assertEqual(b''.join(download.streaming_content), before)
            download.close()
            save.assert_not_called()
            delete.assert_not_called()
        with self.document.file.open('rb') as stream:
            self.assertEqual(stream.read(), self.original)
        self.assertEqual(JobDocument.objects.count(), 1)

    def test_explicit_scope_and_session_separation(self):
        for scopes in [(READ_SCOPE,), ('email_drafts:write',)]:
            _, secret = ApiToken.issue(user=self.user, name='No file access', scopes=scopes)
            for action in ('text', 'download'):
                self.assert_error(self.client.get(self.url(action), HTTP_AUTHORIZATION='Bearer ' + secret), 403, 'insufficient_scope')
        self.client.force_login(self.user)
        for action in ('text', 'download'):
            self.assert_error(self.client.get(self.url(action), HTTP_AUTHORIZATION=''), 401, 'invalid_credentials')
        _, secret = ApiToken.issue(user=self.user, name='Files only', scopes=(DOCUMENTS_READ_SCOPE,))
        self.assertEqual(self.client.get(self.url(), HTTP_AUTHORIZATION='Bearer ' + secret).status_code, 200)
        self.assertEqual(self.client.get('/api/v1/jobs/', HTTP_AUTHORIZATION='Bearer ' + secret).status_code, 403)

    def test_workspace_isolation_and_inconsistent_relationships_before_file_access(self):
        foreign = self.make_document(b'foreign content', foreign=True)
        with patch('django.db.models.fields.files.FieldFile.open', side_effect=AssertionError('Must not access storage')):
            for action in ('text', 'download'):
                for identifier in (foreign.pk, uuid4(), 'bad', 'resume.pdf'):
                    self.assert_error(self.client.get(self.url(action, identifier)), 404, 'not_found')
            JobDocument.objects.filter(pk=self.document.pk).update(job=self.foreign_job)
            for action in ('text', 'download'):
                self.assert_error(self.client.get(self.url(action)), 404, 'not_found')

    def test_revoked_expired_inactive_and_reassigned_credentials(self):
        for field, value, status in [('revoked_at', timezone.now(), 401),
                ('expires_at', timezone.now() - timedelta(seconds=1), 401)]:
            with self.subTest(field=field):
                original = getattr(self.token, field)
                setattr(self.token, field, value)
                self.token.save()
                for action in ('text', 'download'):
                    self.assertEqual(self.client.get(self.url(action)).status_code, status)
                setattr(self.token, field, original)
                self.token.save()
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.user.is_active = True
        self.user.save()
        WorkspaceMembership.objects.filter(user=self.user).update(workspace=self.foreign_workspace)
        for action in ('text', 'download'):
            self.assertEqual(self.client.get(self.url(action)).status_code, 403)

    def test_methods_parameters_and_head(self):
        for action in ('text', 'download'):
            with self.subTest(action=action):
                for method in ('post', 'put', 'patch', 'delete', 'options', 'trace'):
                    response = getattr(self.client, method)(self.url(action))
                    self.assert_error(response, 405, 'method_not_allowed')
                    self.assertEqual(response['Allow'], 'GET, HEAD')
                self.assert_error(self.client.get(self.url(action), {'path': '/etc/passwd'}), 400, 'invalid_parameters')
                response = self.client.head(self.url(action))
                self.assertEqual(response.status_code, 200)
                if response.streaming:
                    self.assertEqual(b''.join(response.streaming_content), b'')
                else:
                    self.assertEqual(response.content, b'')
                response.close()
        malformed = self.make_document(b'not a pdf')
        response = self.client.head(self.url(identifier=malformed.pk))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.content, b'')

    def test_missing_file_and_unsupported_type(self):
        self.document.file.storage.delete(self.document.file.name)
        for action in ('text', 'download'):
            self.assert_error(self.client.get(self.url(action)), 404, 'not_found')
        text = self.make_document(b'Plain text', name='notes.txt')
        self.assert_error(self.client.get(self.url(identifier=text.pk)), 415, 'unsupported_document_type')
        download = self.client.get(self.url('download', text.pk))
        self.assertEqual(b''.join(download.streaming_content), b'Plain text')
        download.close()

    def test_real_encrypted_invalid_blank_and_partial_pdfs(self):
        for content, code in [(pdf_bytes(password='secret'), 'encrypted_pdf'),
                (b'%PDF-1.7\nprivate corrupt content\n%%EOF', 'invalid_pdf'),
                (pdf_bytes(('',)), 'no_extractable_text')]:
            document = self.make_document(content)
            self.assert_error(self.client.get(self.url(identifier=document.pk)), 422, code)
        document = self.make_document(pdf_bytes(('Visible text', '')))
        response = self.client.get(self.url(identifier=document.pk))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['empty_page_numbers'], [2])
        self.assertIn('OCR', ' '.join(response.json()['warnings']))

    def test_real_page_text_stream_and_file_limits(self):
        documents = [self.make_document(pdf_bytes(('',) * (MAX_PAGES + 1))),
            self.make_document(pdf_bytes(('x' * (MAX_TEXT_CHARS + 1),)))]
        # A highly compressed content stream must be bounded after decompression.
        writer = PdfWriter()
        writer.append(PdfReader(io.BytesIO(pdf_bytes(('',)))))
        stream = DecodedStreamObject()
        stream.set_data(b' ' * (8 * 1024 * 1024 + 1))
        writer.pages[0][NameObject('/Contents')] = writer._add_object(stream.flate_encode())
        output = io.BytesIO()
        writer.write(output)
        documents.append(self.make_document(output.getvalue()))
        for document in documents:
            self.assert_error(self.client.get(self.url(identifier=document.pk)), 413, 'extraction_limit')
        with patch('api.documents.MAX_PDF_BYTES', 10):
            self.assert_error(self.client.get(self.url()), 413, 'extraction_limit')

    def test_timeout_and_killed_worker_are_bounded_and_redacted(self):
        with patch('api.documents.subprocess.run', side_effect=subprocess.TimeoutExpired('private command', 15)):
            self.assert_error(self.client.get(self.url()), 413, 'extraction_limit')
        with patch('api.documents.subprocess.run', return_value=subprocess.CompletedProcess([], -9, b'', b'')):
            self.assert_error(self.client.get(self.url()), 413, 'extraction_limit')

    def test_cli_scope_and_metadata_discovery(self):
        output = io.StringIO()
        call_command('create_api_token', user=self.user.username, name='MCP files',
            scopes=[READ_SCOPE, DOCUMENTS_READ_SCOPE], stdout=output, stderr=io.StringIO())
        response = self.client.get(self.url(), HTTP_AUTHORIZATION='Bearer ' + output.getvalue().strip())
        self.assertEqual(response.status_code, 200)
        listing = self.client.get(f'/api/v1/jobs/{self.job.pk}/documents/').json()['results'][0]
        self.assertEqual(listing['text_url'], self.url())
        self.assertEqual(listing['download_url'], self.url('download'))
        self.assertNotIn('text', listing)
