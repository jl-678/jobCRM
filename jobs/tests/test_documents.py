import io
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, Client, SimpleTestCase, override_settings
from django.urls import reverse
from jobs.models import JobOpportunity as Job, JobDocument
from jobs.validators import validate_document, MAX_DOCUMENT_SIZE
from django.core.exceptions import ValidationError


def upload(name='resume.txt', content=b'Resume text'):
    return SimpleUploadedFile(name,content)


def docx():
    data=io.BytesIO()
    with ZipFile(data,'w') as archive:
        archive.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>')
    return data.getvalue()


class DocumentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user=get_user_model().objects.create_user('documentowner')
        cls.other=get_user_model().objects.create_user('documentother')
        cls.ws=cls.user.memberships.get().workspace
        cls.foreign=cls.other.memberships.get().workspace
        cls.job=Job.objects.create(workspace=cls.ws,title='Engineer')
        cls.foreign_job=Job.objects.create(workspace=cls.foreign,title='Other')

    def setUp(self):
        self.directory=TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings_override=override_settings(MEDIA_ROOT=self.directory.name)
        self.settings_override.enable();self.addCleanup(self.settings_override.disable)
        self.client.force_login(self.user)

    def save_document(self):
        response=self.client.post(reverse('jobs:document_upload',args=[self.job.pk]),{'file':upload(),'document_type':'resume','workspace':self.foreign.pk,'job':self.foreign_job.pk,'uploaded_by':self.other.pk})
        self.assertEqual(response.status_code,302)
        return self.job.documents.first()

    def test_upload_all_formats_types_and_versions(self):
        for name,content,kind in [('resume.txt',b'Resume','resume'),('resume.txt',b'Revised','resume'),('letter.pdf',b'%PDF-1.7\nbody\n%%EOF','cover_letter'),('other.docx',docx(),'other')]:
            response=self.client.post(reverse('jobs:document_upload',args=[self.job.pk]),{'file':upload(name,content),'document_type':kind})
            self.assertEqual(response.status_code,302)
        documents=list(self.job.documents.all())
        self.assertEqual(len(documents),4)
        self.assertEqual(len({doc.file.name for doc in documents}),4)
        for document in documents:
            self.assertTrue(document.file.storage.exists(document.file.name))
            self.assertTrue(document.file.name.startswith(f'workspaces/{self.ws.pk}/jobs/{self.job.pk}/'))
            self.assertNotIn(document.original_filename,Path(document.file.name).name)
            document.refresh_from_db()
            with document.file.open('rb') as stored: self.assertTrue(stored.read())
        self.assertContains(self.client.get(self.job.get_absolute_url()),'letter.pdf')

    def test_download_attachment_authorized_and_no_public_media(self):
        document=self.save_document()
        self.assertEqual(document.workspace,self.ws)
        self.assertEqual(document.uploaded_by,self.user)
        response=self.client.get(reverse('documents:download',args=[document.pk]))
        self.assertEqual(b''.join(response.streaming_content),b'Resume text');response.close()
        self.assertIn('attachment',response['Content-Disposition'])
        self.assertIn('resume.txt',response['Content-Disposition'])
        self.assertEqual(response['Content-Type'],'application/octet-stream')
        self.assertTrue({'private', 'no-store'}.issubset({part.strip() for part in response['Cache-Control'].split(',')}))
        self.assertEqual(self.client.get('/media/'+document.file.name).status_code,404)
        self.client.force_login(self.other)
        for action in ['download','delete']:
            self.assertEqual(self.client.get(reverse('documents:'+action,args=[document.pk])).status_code,404)
        self.assertEqual(self.client.post(reverse('documents:delete',args=[document.pk])).status_code,404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('documents:download',args=[document.pk])).status_code,302)

    def test_foreign_job_upload_rejected(self):
        url=reverse('jobs:document_upload',args=[self.foreign_job.pk])
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.client.post(url,{'file':upload(),'document_type':'resume'}).status_code,404)
        self.assertFalse(JobDocument.objects.exists())

    def test_invalid_upload_leaves_no_files_or_records(self):
        for name,content in [('bad.exe',b'executable'),('bad.pdf',b'not pdf'),('bad.docx',b'not zip'),('bad.txt',b'\x00binary'),('empty.txt',b''),('bad.txt',b'\xff')]:
            response=self.client.post(reverse('jobs:document_upload',args=[self.job.pk]),{'file':upload(name,content),'document_type':'resume'})
            self.assertEqual(response.status_code,200)
            self.assertIn('file',response.context['form'].errors)
        self.assertFalse(JobDocument.objects.exists())
        self.assertFalse(list(Path(self.directory.name).rglob('*')))

    def test_size_limit_and_pointer_reset(self):
        valid=upload('valid.txt',b'x'*MAX_DOCUMENT_SIZE)
        validate_document(valid)
        self.assertEqual(valid.tell(),0)
        with self.assertRaises(ValidationError): validate_document(upload('big.txt',b'x'*(MAX_DOCUMENT_SIZE+1)))
        with self.assertRaises(ValidationError): validate_document(upload('bad.docx',docx().replace(b'word/document.xml',b'evil/document.xml')))

    def test_delete_confirmation_and_cleanup_after_commit(self):
        document=self.save_document();path=Path(document.file.path)
        url=reverse('documents:delete',args=[document.pk])
        self.assertContains(self.client.get(url),'Confirm delete')
        self.assertTrue(path.exists())
        self.assertEqual(self.client.delete(url).status_code,405)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(url).status_code,302)
            self.assertTrue(path.exists())
        self.assertFalse(path.exists())
        self.assertFalse(JobDocument.objects.filter(pk=document.pk).exists())

    def test_job_cascade_cleanup(self):
        first=self.save_document();second=self.save_document()
        paths=[Path(first.file.path),Path(second.file.path)]
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(reverse('jobs:delete',args=[self.job.pk])).status_code,302)
        self.assertFalse(JobDocument.objects.exists())
        self.assertFalse(any(path.exists() for path in paths))

    def test_rollback_preserves_document_file(self):
        document=self.save_document();path=Path(document.file.path)
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    document.delete()
                    raise ValueError('rollback')
            except ValueError: pass
        self.assertTrue(path.exists())
        self.assertEqual(JobDocument.objects.count(),1)

    def test_failed_upload_cleans_written_file(self):
        original=JobDocument.save
        def failing_save(instance,*args,**kwargs):
            original(instance,*args,**kwargs)
            raise OSError('simulated failure')
        with patch.object(JobDocument,'save',failing_save), self.assertLogs('jobs.views', level='ERROR'):
            response=self.client.post(reverse('jobs:document_upload',args=[self.job.pk]),{'file':upload(),'document_type':'resume'})
        self.assertContains(response,'could not be saved')
        self.assertFalse(JobDocument.objects.exists())
        self.assertFalse([p for p in Path(self.directory.name).rglob('*') if p.is_file()])

    def test_cleanup_failure_logged_and_missing_download_404(self):
        document=self.save_document()
        from jobs.signals import delete_stored_file
        with patch.object(document.file.storage,'delete',side_effect=OSError('failure')),self.assertLogs('jobs.signals',level='ERROR'):
            delete_stored_file(document.file.storage,document.file.name)
        document.file.storage.delete(document.file.name)
        self.assertEqual(self.client.get(reverse('documents:download',args=[document.pk])).status_code,404)

    def test_upload_delete_csrf_and_login(self):
        document=self.save_document()
        client=Client(enforce_csrf_checks=True);client.force_login(self.user)
        for url in [reverse('jobs:document_upload',args=[self.job.pk]),reverse('documents:delete',args=[document.pk])]:
            self.assertEqual(client.post(url,{}).status_code,403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('jobs:document_upload',args=[self.job.pk])).status_code,302)

    def test_storage_must_be_outside_static_and_names_are_safe(self):
        from jobs.checks import private_document_storage
        with override_settings(STATIC_ROOT=self.directory.name, MEDIA_ROOT=str(Path(self.directory.name)/'public')):
            self.assertEqual(private_document_storage(None)[0].id,'jobs.E001')
        response=self.client.post(reverse('jobs:document_upload',args=[self.job.pk]),{'file':upload('../../escape.txt'),'document_type':'resume'})
        self.assertEqual(response.status_code,302)
        document=self.job.documents.get()
        self.assertEqual(document.original_filename,'escape.txt')
        self.assertNotIn('..',document.file.name)
        self.assertTrue(Path(document.file.path).is_relative_to(Path(self.directory.name)))

    def test_inline_pdf_and_attachment_headers_and_view_action(self):
        pdf = b'%PDF-1.7\nbody\n%%EOF'
        self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), {
            'file': upload('Resume.PDF', pdf), 'document_type': 'resume',
        })
        document = self.job.documents.get()
        url = reverse('documents:view', args=[document.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response['Content-Disposition'].startswith('inline;'))
        self.assertTrue({'private', 'no-store'}.issubset({part.strip() for part in response['Cache-Control'].split(',')}))
        self.assertEqual(b''.join(response.streaming_content), pdf)
        response.close()
        response = self.client.get(reverse('documents:download', args=[document.pk]))
        self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
        response.close()
        detail = self.client.get(self.job.get_absolute_url())
        self.assertContains(detail, f'href="{url}" target="_blank" rel="noopener noreferrer">View</a>')
        text = self.save_document()
        self.assertNotContains(self.client.get(self.job.get_absolute_url()), reverse('documents:view', args=[text.pk]))
        self.assertEqual(self.client.get(reverse('documents:view', args=[text.pk])).status_code, 404)

    def test_inline_pdf_authorization_missing_files_and_read_only(self):
        self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), {
            'file': upload('resume.pdf', b'%PDF-1.7\n%%EOF'), 'document_type': 'resume',
        })
        document = self.job.documents.get()
        url = reverse('documents:view', args=[document.pk])
        self.assertEqual(self.client.post(url).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.other.is_superuser = True
        self.other.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.user)
        document.file.storage.delete(document.file.name)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_batch_upload_independent_categories_and_persistence(self):
        response = self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), {
            'file': [upload('resume.pdf', b'%PDF-1.7\n%%EOF'), upload('letter.docx', docx()), upload('notes.txt', b'Notes')],
            'document_type': ['resume', 'cover_letter', 'other'],
        })
        self.assertEqual(response.status_code, 302)
        documents = list(self.job.documents.order_by('uploaded_at'))
        self.assertEqual([d.document_type for d in documents], ['resume', 'cover_letter', 'other'])
        self.assertEqual(len({d.file.name for d in documents}), 3)
        detail = self.client.get(self.job.get_absolute_url())
        for document in documents:
            self.assertEqual(document.workspace, self.ws)
            self.assertEqual(document.uploaded_by, self.user)
            self.assertContains(detail, document.original_filename)
            document.refresh_from_db()
            with document.file.open('rb') as stored:
                self.assertTrue(stored.read())

    def test_batch_validation_checks_every_file_before_saving(self):
        url = reverse('jobs:document_upload', args=[self.job.pk])
        for bad in [upload('bad.pdf', b'invalid'), upload('bad.exe', b'executable'), upload('big.txt', b'x' * (MAX_DOCUMENT_SIZE + 1))]:
            with patch.object(JobDocument, 'save') as save:
                response = self.client.post(url, {
                    'file': [upload(), bad], 'document_type': ['resume', 'other'],
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn('file', response.context['form'].errors)
                save.assert_not_called()
            self.assertFalse(JobDocument.objects.exists())
            self.assertFalse([p for p in Path(self.directory.name).rglob('*') if p.is_file()])

    def test_batch_missing_or_invalid_categories_and_empty_selection(self):
        url = reverse('jobs:document_upload', args=[self.job.pk])
        for categories in [['resume'], ['resume', 'invalid'], ['resume', 'other', 'cover_letter']]:
            response = self.client.post(url, {
                'file': [upload(), upload('letter.txt')], 'document_type': categories,
            })
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
        self.assertEqual(self.client.post(url, {'document_type': 'resume'}).status_code, 200)
        self.assertFalse(JobDocument.objects.exists())

    def test_batch_failure_cleans_prior_and_failing_files_preserves_existing(self):
        existing = self.save_document()
        original = JobDocument.save
        count = 0
        def fail_second(instance, *args, **kwargs):
            nonlocal count
            count += 1
            original(instance, *args, **kwargs)
            if count == 2:
                raise OSError('failure after writing the second file')
        with patch.object(JobDocument, 'save', fail_second), self.assertLogs('jobs.views', level='ERROR'):
            response = self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), {
                'file': [upload('first.txt'), upload('second.txt'), upload('third.txt')],
                'document_type': ['resume', 'cover_letter', 'other'],
            })
        self.assertContains(response, 'could not be saved')
        self.assertEqual(count, 2)
        self.assertEqual(list(JobDocument.objects.all()), [existing])
        self.assertEqual([p for p in Path(self.directory.name).rglob('*') if p.is_file()], [Path(existing.file.path)])

    def test_batch_duplicate_names_and_foreign_job_rejection(self):
        url = reverse('jobs:document_upload', args=[self.job.pk])
        response = self.client.post(url, {'file': [upload(), upload()], 'document_type': ['resume', 'resume']})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.job.documents.count(), 2)
        self.assertEqual(len({d.file.name for d in self.job.documents.all()}), 2)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {'file': [upload(), upload()], 'document_type': ['resume', 'other']}).status_code, 404)
        self.assertEqual(self.job.documents.count(), 2)

    def test_upload_screen_starts_with_two_independent_rows(self):
        response = self.client.get(reverse('jobs:document_upload', args=[self.job.pk]))
        self.assertEqual(len(response.context['upload_rows'].forms), 2)
        for index in range(2):
            self.assertContains(response, f'name="documents-{index}-file"')
            self.assertContains(response, f'name="documents-{index}-document_type"')
        self.assertNotContains(response, 'name="default_document_type"')
        self.assertContains(response, 'Add another file')
        self.assertContains(response, 'Upload all files')

    def post_rows(self, rows):
        data = {'documents-TOTAL_FORMS': str(len(rows)), 'documents-INITIAL_FORMS': '0'}
        for index, (file, category) in enumerate(rows):
            data[f'documents-{index}-document_type'] = category
            if file is not None:
                data[f'documents-{index}-file'] = file
        return self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), data)

    def test_rows_upload_together_with_independent_categories_and_blank_gap(self):
        response = self.post_rows([
            (upload('resume.txt'), 'resume'), (None, 'other'),
            (upload('letter.txt'), 'cover_letter'), (upload('notes.txt'), 'other'),
        ])
        self.assertRedirects(response, self.job.get_absolute_url())
        self.assertEqual(dict(self.job.documents.values_list('original_filename', 'document_type')),
                         {'resume.txt': 'resume', 'letter.txt': 'cover_letter', 'notes.txt': 'other'})

    def test_one_file_with_second_row_blank_and_empty_submission(self):
        response = self.post_rows([(None, 'other'), (None, 'other')])
        self.assertContains(response, 'Choose at least one file')
        self.assertFalse(JobDocument.objects.exists())
        response = self.post_rows([(None, 'other'), (upload(), 'resume')])
        self.assertRedirects(response, self.job.get_absolute_url())
        self.assertEqual(self.job.documents.get().document_type, 'resume')

    def test_invalid_row_prevents_entire_batch_and_preserves_categories(self):
        for bad_file, category in [(upload('bad.exe'), 'other'), (upload(), 'invalid')]:
            response = self.post_rows([(upload('resume.txt'), 'resume'), (bad_file, category)])
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['upload_rows'].errors[1])
            self.assertEqual(response.context['upload_rows'].forms[0]['document_type'].value(), 'resume')
        self.assertFalse(JobDocument.objects.exists())
        self.assertFalse([p for p in Path(self.directory.name).rglob('*') if p.is_file()])

    def test_row_upload_failure_rolls_back_files_and_records(self):
        original = JobDocument.save
        def fail_second(instance, *args, **kwargs):
            original(instance, *args, **kwargs)
            if instance.document_type == 'cover_letter':
                raise OSError('simulated second upload failure')
        with patch.object(JobDocument, 'save', fail_second), self.assertLogs('jobs.views', level='ERROR'):
            response = self.post_rows([(upload(), 'resume'), (upload('letter.txt'), 'cover_letter')])
        self.assertContains(response, 'could not be saved')
        self.assertFalse(JobDocument.objects.exists())
        self.assertFalse([p for p in Path(self.directory.name).rglob('*') if p.is_file()])

    def test_batch_without_javascript_applies_selected_category_to_all_files(self):
        response = self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), {
            'file': [upload('first.txt'), upload('second.txt')],
            'default_document_type': 'cover_letter',
        })
        self.assertRedirects(response, self.job.get_absolute_url())
        self.assertEqual(self.job.documents.count(), 2)
        self.assertEqual(set(self.job.documents.values_list('document_type', flat=True)), {'cover_letter'})

    def test_batch_shared_category_does_not_hide_invalid_files_or_categories(self):
        url = reverse('jobs:document_upload', args=[self.job.pk])
        for fields in [
            {'file': [upload(), upload('bad.exe')], 'default_document_type': 'resume'},
            {'file': [upload(), upload()], 'default_document_type': 'invalid'},
            {'file': [upload(), upload()], 'document_type': ['resume', 'invalid'], 'default_document_type': 'other'},
            {'file': [upload(), upload()], 'document_type': ['resume'], 'default_document_type': 'other'},
        ]:
            response = self.client.post(url, fields)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
        self.assertFalse(JobDocument.objects.exists())
        self.assertFalse([p for p in Path(self.directory.name).rglob('*') if p.is_file()])

    def test_edit_category_preserves_file_and_ownership(self):
        document = self.save_document()
        url = reverse('documents:update', args=[document.pk])
        self.assertContains(self.client.get(self.job.get_absolute_url()), f'href="{url}">Edit category</a>')
        response = self.client.get(url)
        self.assertContains(response, document.original_filename)
        self.assertEqual(response.context['form']['document_type'].value(), 'resume')
        file_name, uploaded_at = document.file.name, document.uploaded_at
        storage = document.file.storage
        with patch.object(storage, 'save') as save, patch.object(storage, 'delete') as delete:
            for category in ['cover_letter', 'other', 'resume']:
                response = self.client.post(url, {
                    'document_type': category, 'file': upload('replacement.txt', b'Changed'),
                    'workspace': self.foreign.pk, 'job': self.foreign_job.pk,
                    'uploaded_by': self.other.pk, 'original_filename': 'changed.txt',
                })
                self.assertRedirects(response, self.job.get_absolute_url())
                document.refresh_from_db()
                self.assertEqual(document.document_type, category)
            save.assert_not_called()
            delete.assert_not_called()
        self.assertEqual(document.file.name, file_name)
        self.assertEqual(document.original_filename, 'resume.txt')
        self.assertEqual(document.uploaded_at, uploaded_at)
        self.assertEqual(document.workspace, self.ws)
        self.assertEqual(document.job, self.job)
        self.assertEqual(document.uploaded_by, self.user)
        with document.file.open('rb') as stored:
            self.assertEqual(stored.read(), b'Resume text')
        self.assertEqual(JobDocument.objects.count(), 1)

    def test_edit_category_rejects_invalid_or_missing_category(self):
        document = self.save_document()
        url = reverse('documents:update', args=[document.pk])
        for fields in [{}, {'document_type': 'invalid'}]:
            response = self.client.post(url, fields)
            self.assertEqual(response.status_code, 200)
            self.assertIn('document_type', response.context['form'].errors)
            document.refresh_from_db()
            self.assertEqual(document.document_type, 'resume')

    def test_edit_category_authorization_csrf_and_allowed_methods(self):
        document = self.save_document()
        url = reverse('documents:update', args=[document.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(url, {'document_type': 'other'}).status_code, 403)
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.client.logout()
        for method in [self.client.get, self.client.post]:
            self.assertEqual(method(url).status_code, 302)
        self.client.force_login(self.other)
        for superuser in [False, True]:
            self.other.is_superuser = superuser
            self.other.save()
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url, {'document_type': 'other'}).status_code, 404)
        self.client.force_login(self.user)
        JobDocument.objects.filter(pk=document.pk).update(job=self.foreign_job)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {'document_type': 'other'}).status_code, 404)
        document.refresh_from_db()
        self.assertEqual(document.document_type, 'resume')

    def test_windows_filename_and_deletion_leave_other_versions_intact(self):
        first = self.save_document()
        response = self.client.post(reverse('jobs:document_upload', args=[self.job.pk]), {
            'file': upload('C:\\fakepath\\resume.txt', b'Another version'), 'document_type': 'resume',
        })
        self.assertEqual(response.status_code, 302)
        second = self.job.documents.exclude(pk=first.pk).get()
        self.assertEqual(second.original_filename, 'resume.txt')
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('documents:delete', args=[first.pk]))
        self.assertFalse(first.file.storage.exists(first.file.name))
        self.assertTrue(second.file.storage.exists(second.file.name))
        response = self.client.get(reverse('documents:download', args=[second.pk]))
        self.assertEqual(b''.join(response.streaming_content), b'Another version')
        response.close()


class DocumentUploadInteractionTests(SimpleTestCase):
    def test_add_rows_keeps_existing_files_and_categories_and_uses_unique_names(self):
        runtime = shutil.which('node')
        jsc = Path('/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc')
        if not runtime and jsc.is_file():
            runtime = str(jsc)
        if not runtime:
            self.skipTest('Node or JavaScriptCore is needed to exercise form interactions.')
        harness = """
function assert(value, message) { if (!value) throw new Error(message); }
const existing = [{file: 'resume.pdf', category: 'resume'}, {file: 'letter.pdf', category: 'cover_letter'}];
const added = [];
const rows = {
  set innerHTML(value) { throw new Error('Replacing existing rows discards file selections'); },
  insertAdjacentHTML(position, html) { added.push(html); }
};
const template = {innerHTML: '<input id="id_documents-__prefix__-file" name="documents-__prefix__-file"><select name="documents-__prefix__-document_type"></select>'};
const add = {hidden: true, addEventListener(event, fn) { this[event] = fn; }};
const total = {value: '2'};
const max = {value: '4'};
const focused = [];
const nodes = {'document-rows': rows, 'document-row-template': template, 'add-document-row': add,
  'id_documents-TOTAL_FORMS': total, 'id_documents-MAX_NUM_FORMS': max};
globalThis.document = {getElementById(id) { return nodes[id] || {focus() { focused.push(id); }}; }};
"""
        scenarios = """
assert(!add.hidden && !add.disabled, 'Add button should be available');
add.click();
assert(total.value === '3', 'New row must be included in the submitted count');
assert(added[0].includes('documents-2-file') && added[0].includes('documents-2-document_type'), 'New row needs paired indexed controls');
assert(!added[0].includes('__prefix__'), 'Replace all template placeholders');
assert(focused[0] === 'id_documents-2-file', 'Focus the new file picker');
assert(existing[0].file === 'resume.pdf' && existing[1].category === 'cover_letter', 'Existing selections must stay unchanged');
add.click();
assert(total.value === '4' && added[1].includes('documents-3-file'), 'Repeated additions need unique names');
assert(add.disabled, 'Disable at the server row limit');
add.click();
assert(added.length === 2, 'Do not add beyond the row limit');
"""
        with TemporaryDirectory() as directory:
            script = Path(directory) / 'document-interactions.js'
            script.write_text(harness + '\n' + (settings.BASE_DIR / 'static/js/document-upload.js').read_text() + '\n' + scenarios)
            result = subprocess.run([runtime, str(script)], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
