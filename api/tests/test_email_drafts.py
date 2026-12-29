import io
import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from api.models import ApiIdempotencyKey, ApiToken, ApiWriteAudit, EMAIL_DRAFTS_WRITE_SCOPE, READ_SCOPE
from api.schema import build_schema
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobContact, JobOpportunity
from outbound_email.models import OutboundEmail
from outbound_email import services as email_services
from tasks.models import Task


@override_settings(
    DEBUG=True,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    CRM_EMAIL_ENABLED=True,
    DEFAULT_FROM_EMAIL='Sender <sender@example.test>',
    CRM_EMAIL_REPLY_TO='sender@example.test',
    CRM_EMAIL_SIGNATURE='Sender\nsender@example.test',
)
class ApiEmailDraftsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('draft-api-owner', password='test-only-password', is_superuser=True)
        cls.other = get_user_model().objects.create_user('draft-api-other', password='test-only-password')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign_workspace = cls.other.memberships.get().workspace

        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme Corp')
        cls.other_company = Company.objects.create(workspace=cls.workspace, name='Beta LLC')
        cls.contact = Contact.objects.create(
            workspace=cls.workspace, company=cls.company,
            first_name='Alice', last_name='Smith', email='alice@acme.test',
        )
        cls.no_email_contact = Contact.objects.create(
            workspace=cls.workspace, company=cls.company,
            first_name='Bob', last_name='NoEmail', email='',
        )
        cls.linked_job = JobOpportunity.objects.create(
            workspace=cls.workspace, company=cls.other_company, title='Staff Engineer',
        )
        JobContact.objects.create(job=cls.linked_job, contact=cls.contact, role='hiring_manager')
        cls.unlinked_job = JobOpportunity.objects.create(
            workspace=cls.workspace, company=cls.company, title='Unlinked Role',
        )

        cls.foreign_company = Company.objects.create(workspace=cls.foreign_workspace, name='Foreign Inc')
        cls.foreign_contact = Contact.objects.create(
            workspace=cls.foreign_workspace, company=cls.foreign_company,
            first_name='Eve', email='eve@foreign.test',
        )
        cls.foreign_job = JobOpportunity.objects.create(
            workspace=cls.foreign_workspace, company=cls.foreign_company, title='Foreign Role',
        )
        JobContact.objects.create(job=cls.foreign_job, contact=cls.foreign_contact)

        cls.read_token, cls.read_secret = ApiToken.issue(user=cls.user, name='Read only')
        cls.rw_token, cls.rw_secret = ApiToken.issue(
            user=cls.user, name='MCP drafts', scopes=(READ_SCOPE, EMAIL_DRAFTS_WRITE_SCOPE),
        )
        cls.write_only_token, cls.write_only_secret = ApiToken.issue(
            user=cls.user, name='Write only', scopes=(EMAIL_DRAFTS_WRITE_SCOPE,),
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.set_token(self.rw_secret)
        mail.outbox.clear()

    def set_token(self, secret):
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + secret

    def post_draft(self, payload, *, headers=None, content_type='application/json', query=''):
        extra = headers or {}
        body = json.dumps(payload) if isinstance(payload, (dict, list)) else payload
        return self.client.post('/api/v1/email-drafts/' + query, data=body, content_type=content_type, **extra)

    def patch_draft(self, draft_id, payload, *, content_type='application/json', query=''):
        body = json.dumps(payload) if isinstance(payload, (dict, list)) else payload
        return self.client.patch(f'/api/v1/email-drafts/{draft_id}/{query}', data=body, content_type=content_type)

    def test_scope_isolation_and_method_boundaries(self):
        # Read-only token cannot create or edit drafts.
        self.set_token(self.read_secret)
        resp = self.post_draft({'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Hello'})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['error']['code'], 'insufficient_scope')
        self.assertEqual(OutboundEmail.objects.count(), 0)

        # Write-only token can create, but cannot read CRM or draft listings.
        self.set_token(self.write_only_secret)
        self.assertEqual(self.client.get('/api/v1/jobs/').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/email-drafts/').status_code, 403)
        created = self.post_draft({'contact_id': str(self.contact.pk), 'subject': 'Intro', 'body': 'Hello Alice'})
        self.assertEqual(created.status_code, 201)
        draft_id = created.json()['id']

        # Read-only token can list/read drafts, cannot PATCH them.
        self.set_token(self.read_secret)
        self.assertEqual(self.client.get('/api/v1/email-drafts/').json()['count'], 1)
        self.assertEqual(self.client.get(f'/api/v1/email-drafts/{draft_id}/').status_code, 200)
        self.assertEqual(self.patch_draft(draft_id, {'revision': 1, 'subject': 'Nope'}).status_code, 403)

        # Unsupported methods return 405 with exact Allow headers; sending/deleting is never exposed.
        self.set_token(self.rw_secret)
        delete_resp = self.client.delete(f'/api/v1/email-drafts/{draft_id}/')
        self.assertEqual(delete_resp.status_code, 405)
        self.assertEqual(delete_resp['Allow'], 'GET, HEAD, PATCH')
        put_resp = self.client.put('/api/v1/email-drafts/', data='{}', content_type='application/json')
        self.assertEqual(put_resp.status_code, 405)
        self.assertEqual(put_resp['Allow'], 'GET, HEAD, POST')
        # Bearer token cannot invoke browser send route.
        send_resp = self.client.post(reverse('outbound_email:send', args=[draft_id]))
        self.assertIn(send_resp.status_code, (302, 403))
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(Activity.objects.count(), 0)

    def test_create_draft_defaults_relationships_and_audit(self):
        # Minimal create: defaults recipient to contact.email and derives company from contact.
        resp = self.post_draft({
            'contact_id': str(self.contact.pk),
            'subject': 'Quick introduction',
            'body': 'Hi Alice,\r\nGreat connecting.',
        })
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.json()
        self.assertEqual(resp['Location'], data['api_url'])
        self.assertEqual(resp['Cache-Control'], 'no-store')
        self.assertEqual(data['status'], 'draft')
        self.assertEqual(data['revision'], 1)
        self.assertEqual(data['contact_id'], str(self.contact.pk))
        self.assertIsNone(data['job_id'])
        self.assertEqual(data['company_id'], str(self.company.pk))
        self.assertEqual(data['recipient'], 'alice@acme.test')
        self.assertEqual(data['subject'], 'Quick introduction')
        self.assertEqual(data['body'], 'Hi Alice,\nGreat connecting.')
        self.assertEqual(data['outreach_stage'], '')
        self.assertEqual(data['web_url'], f"/email/{data['id']}/")
        self.assertEqual(data['edit_url'], f"/email/{data['id']}/edit/")

        record = OutboundEmail.objects.get(pk=data['id'])
        self.assertEqual(record.created_by_id, self.user.pk)
        self.assertEqual(record.purpose, OutboundEmail.Purpose.OUTREACH)
        self.assertEqual(record.from_email, 'Sender <sender@example.test>')

        audit = ApiWriteAudit.objects.get(resource_id=record.pk)
        self.assertEqual(audit.action, 'email_draft.create')
        self.assertEqual(audit.token_id, self.rw_token.pk)
        self.assertEqual(audit.token_name, 'MCP drafts')
        self.assertEqual(audit.user_id, self.user.pk)

        # Full create with linked job overrides derived company and stores outreach stage.
        linked = self.post_draft({
            'contact_id': str(self.contact.pk),
            'job_id': str(self.linked_job.pk),
            'recipient': 'alternate@acme.test',
            'subject': 'Following up on Staff Engineer',
            'body': 'Wanted to share a quick note.',
            'outreach_stage': 'touch_1',
        })
        self.assertEqual(linked.status_code, 201, linked.content)
        self.assertEqual(linked.json()['company_id'], str(self.other_company.pk))
        self.assertEqual(linked.json()['job_id'], str(self.linked_job.pk))
        self.assertEqual(linked.json()['recipient'], 'alternate@acme.test')
        self.assertEqual(linked.json()['outreach_stage'], 'touch_1')

        # Contact with no email succeeds with blank recipient when recipient is omitted.
        no_email = self.post_draft({
            'contact_id': str(self.no_email_contact.pk),
            'subject': 'Hello Bob',
            'body': 'Draft pending email lookup.',
        })
        self.assertEqual(no_email.status_code, 201, no_email.content)
        self.assertEqual(no_email.json()['recipient'], '')
        self.assertEqual(len(mail.outbox), 0)

    def test_create_validation_and_isolation(self):
        bad_payloads = [
            {},
            {'subject': 'No contact', 'body': 'Body'},
            {'contact_id': 'not-a-uuid', 'subject': 'Hi', 'body': 'Body'},
            {'contact_id': str(self.contact.pk), 'subject': '  ', 'body': 'Body'},
            {'contact_id': str(self.contact.pk), 'subject': 'Line 1\nLine 2', 'body': 'Body'},
            {'contact_id': str(self.contact.pk), 'subject': 'x' * 256, 'body': 'Body'},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': '   '},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'recipient': 'not-an-email'},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'outreach_stage': 'invalid'},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'job_id': str(self.unlinked_job.pk)},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'status': 'accepted'},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'purpose': 'test'},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'workspace_id': str(self.workspace.pk)},
            ['not-an-object'],
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assertEqual(self.post_draft(payload).status_code, 400)

        # Query parameters on POST are rejected; non-JSON is 415; oversized is 413.
        self.assertEqual(
            self.post_draft({'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body'}, query='?foo=1').status_code,
            400,
        )
        self.assertEqual(
            self.post_draft('{"contact_id": "x"}', content_type='text/plain').status_code,
            415,
        )
        self.assertEqual(
            self.post_draft({'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'a' * 70000}).status_code,
            413,
        )
        self.assertEqual(self.post_draft('{bad json').status_code, 400)

        # Foreign or nonexistent contact/job UUIDs return 404 even for superuser.
        for payload in (
            {'contact_id': str(self.foreign_contact.pk), 'subject': 'Hi', 'body': 'Body'},
            {'contact_id': str(uuid4()), 'subject': 'Hi', 'body': 'Body'},
            {'contact_id': str(self.contact.pk), 'job_id': str(self.foreign_job.pk), 'subject': 'Hi', 'body': 'Body'},
            {'contact_id': str(self.contact.pk), 'job_id': str(uuid4()), 'subject': 'Hi', 'body': 'Body'},
        ):
            self.assertEqual(self.post_draft(payload).status_code, 404, payload)
        self.assertEqual(OutboundEmail.objects.count(), 0)

    def test_idempotency_key_replay_and_conflicts(self):
        payload = {'contact_id': str(self.contact.pk), 'subject': 'Idempotent', 'body': 'Same body'}
        headers = {'HTTP_IDEMPOTENCY_KEY': 'req-draft-001'}

        first = self.post_draft(payload, headers=headers)
        self.assertEqual(first.status_code, 201)
        second = self.post_draft(payload, headers=headers)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second['Idempotent-Replay'], 'true')
        self.assertEqual(second.json()['id'], first.json()['id'])
        self.assertEqual(OutboundEmail.objects.count(), 1)
        self.assertEqual(ApiIdempotencyKey.objects.count(), 1)
        self.assertEqual(ApiWriteAudit.objects.count(), 1)

        # Reusing the same key with a different payload conflicts.
        conflict = self.post_draft({**payload, 'subject': 'Changed'}, headers=headers)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()['error']['code'], 'idempotency_conflict')

        # Reusing the same key after the draft is no longer a draft also conflicts (never creates a duplicate).
        OutboundEmail.objects.filter(pk=first.json()['id']).update(
            status=OutboundEmail.Status.ACCEPTED, accepted_at=timezone.now(),
        )
        sent_conflict = self.post_draft(payload, headers=headers)
        self.assertEqual(sent_conflict.status_code, 409)
        self.assertEqual(OutboundEmail.objects.count(), 1)

        # Invalid Idempotency-Key headers are rejected with 400.
        for bad_key in ('', 'has spaces', 'x' * 129):
            resp = self.post_draft(payload, headers={'HTTP_IDEMPOTENCY_KEY': bad_key})
            self.assertEqual(resp.status_code, 400, bad_key)

    def test_patch_draft_optimistic_concurrency_and_conflicts(self):
        created = self.post_draft({
            'contact_id': str(self.contact.pk),
            'subject': 'Initial subject',
            'body': 'Initial body',
        }).json()
        draft_id = created['id']

        updated = self.patch_draft(draft_id, {
            'revision': 1,
            'subject': 'Refined subject',
            'body': 'Refined\r\nbody',
            'job_id': str(self.linked_job.pk),
            'outreach_stage': 'touch_2',
        })
        self.assertEqual(updated.status_code, 200, updated.content)
        data = updated.json()
        self.assertEqual(data['revision'], 2)
        self.assertEqual(data['subject'], 'Refined subject')
        self.assertEqual(data['body'], 'Refined\nbody')
        self.assertEqual(data['job_id'], str(self.linked_job.pk))
        self.assertEqual(data['company_id'], str(self.other_company.pk))
        self.assertEqual(data['outreach_stage'], 'touch_2')
        self.assertTrue(ApiWriteAudit.objects.filter(resource_id=draft_id, action='email_draft.update').exists())

        # Unlinking job_id restores company derived from contact.
        unlinked = self.patch_draft(draft_id, {'revision': 2, 'job_id': None, 'recipient': ''})
        self.assertEqual(unlinked.status_code, 200, unlinked.content)
        self.assertEqual(unlinked.json()['revision'], 3)
        self.assertIsNone(unlinked.json()['job_id'])
        self.assertEqual(unlinked.json()['company_id'], str(self.company.pk))
        self.assertEqual(unlinked.json()['recipient'], '')

        # Stale revision returns 409 without overwriting.
        stale = self.patch_draft(draft_id, {'revision': 2, 'subject': 'Stale edit'})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()['error']['code'], 'draft_conflict')
        self.assertEqual(OutboundEmail.objects.get(pk=draft_id).subject, 'Refined subject')

        # Invalid PATCH payloads return 400.
        for payload in (
            {'subject': 'Missing revision'},
            {'revision': True, 'subject': 'Bool revision'},
            {'revision': 3},
            {'revision': 3, 'contact_id': str(self.no_email_contact.pk)},
            {'revision': 3, 'status': 'accepted'},
            {'revision': 3, 'job_id': str(self.unlinked_job.pk)},
            {'revision': 3, 'subject': 'Bad\nsubject'},
        ):
            self.assertEqual(self.patch_draft(draft_id, payload).status_code, 400, payload)

        # Foreign job_id returns 404; foreign/nonexistent/test draft returns 404.
        self.assertEqual(self.patch_draft(draft_id, {'revision': 3, 'job_id': str(self.foreign_job.pk)}).status_code, 404)
        self.assertEqual(self.patch_draft(uuid4(), {'revision': 1, 'subject': 'Missing'}).status_code, 404)
        foreign_draft = OutboundEmail.objects.create(
            workspace=self.foreign_workspace, created_by=self.other, contact=self.foreign_contact,
            subject='Foreign', body='Private', status='draft', revision=1,
        )
        self.assertEqual(self.patch_draft(foreign_draft.pk, {'revision': 1, 'subject': 'Steal'}).status_code, 404)
        test_draft = OutboundEmail.objects.create(
            workspace=self.workspace, created_by=self.user, purpose='test',
            subject='Test', body='Test', status='draft', revision=1,
        )
        self.assertEqual(self.patch_draft(test_draft.pk, {'revision': 1, 'subject': 'No'}).status_code, 404)

        # Editing an already-sent outreach record returns 409.
        OutboundEmail.objects.filter(pk=draft_id).update(
            status=OutboundEmail.Status.ACCEPTED, accepted_at=timezone.now(),
        )
        sent_edit = self.patch_draft(draft_id, {'revision': 3, 'subject': 'Too late'})
        self.assertEqual(sent_edit.status_code, 409)
        self.assertEqual(sent_edit.json()['error']['code'], 'draft_conflict')

    def test_list_filters_excludes_non_drafts_and_works_in_browser_ui(self):
        draft_id = self.post_draft({
            'contact_id': str(self.contact.pk),
            'job_id': str(self.linked_job.pk),
            'subject': 'API drafted note',
            'body': 'Ready for human review.',
            'outreach_stage': 'touch_1',
        }).json()['id']
        # Non-drafts, test records, and foreign drafts are excluded from /api/v1/email-drafts/.
        OutboundEmail.objects.create(
            workspace=self.workspace, created_by=self.user, contact=self.contact,
            subject='Already sent', body='Sent', status='accepted', accepted_at=timezone.now(),
        )
        OutboundEmail.objects.create(
            workspace=self.workspace, created_by=self.user, purpose='test',
            subject='Test draft', body='Test', status='draft',
        )
        OutboundEmail.objects.create(
            workspace=self.foreign_workspace, created_by=self.other, contact=self.foreign_contact,
            subject='Foreign draft', body='Private', status='draft',
        )

        listing = self.client.get('/api/v1/email-drafts/').json()
        self.assertEqual(listing['count'], 1)
        self.assertEqual(listing['results'][0]['id'], draft_id)
        self.assertNotIn('body', listing['results'][0])
        self.assertEqual(self.client.get('/api/v1/email-drafts/', {'contact_id': str(self.contact.pk)}).json()['count'], 1)
        self.assertEqual(self.client.get('/api/v1/email-drafts/', {'job_id': str(self.linked_job.pk)}).json()['count'], 1)
        self.assertEqual(self.client.get('/api/v1/email-drafts/', {'outreach_stage': 'touch_1'}).json()['count'], 1)
        self.assertEqual(self.client.get('/api/v1/email-drafts/', {'q': 'review'}).json()['count'], 1)
        self.assertEqual(self.client.get(f'/api/v1/email-drafts/{draft_id}/').json()['body'], 'Ready for human review.')

        # Browser user can immediately view, edit, and preview the API-created draft.
        browser = Client()
        browser.force_login(self.user)
        self.assertContains(browser.get(reverse('outbound_email:list')), 'API drafted note')
        self.assertContains(browser.get(reverse('outbound_email:detail', args=[draft_id])), 'API drafted note')
        self.assertContains(browser.get(reverse('outbound_email:edit', args=[draft_id])), 'Ready for human review.')
        self.assertContains(browser.get(reverse('outbound_email:preview', args=[draft_id])), 'Ready for human review.')

    def test_cli_scope_creation_redacted_logs_and_openapi_contract(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        call_command(
            'create_api_token', user=self.user.username, name='Scoped CLI', days=10,
            scopes=['crm:read,email_drafts:write'], stdout=stdout, stderr=stderr,
        )
        raw = stdout.getvalue().strip()
        self.assertIn('crm:read email_drafts:write', stderr.getvalue())
        self.set_token(raw)

        with self.assertLogs('api.access', level='INFO') as logs:
            resp = self.post_draft({
                'contact_id': str(self.contact.pk),
                'subject': 'Confidential-Subject-Token',
                'body': 'Confidential-Body-Text',
                'recipient': 'secret-recipient@acme.test',
            })
        self.assertEqual(resp.status_code, 201)
        log_output = '\n'.join(logs.output)
        self.assertIn(resp.json()['id'], log_output)
        for sensitive in (raw, 'Confidential-Subject-Token', 'Confidential-Body-Text', 'secret-recipient@acme.test'):
            self.assertNotIn(sensitive, log_output)

        with self.assertRaises(CommandError):
            call_command(
                'create_api_token', user=self.user.username, name='Bad scope',
                scopes=['crm:send'], stdout=io.StringIO(),
            )

        schema = build_schema()
        self.assertIn('post', schema['paths']['/email-drafts/'])
        self.assertIn('patch', schema['paths']['/email-drafts/{id}/'])
        self.assertNotIn('delete', schema['paths']['/email-drafts/{id}/'])
        call_command('export_api_schema', check=True, stdout=io.StringIO())

    def test_completed_task_link_validation_and_send_reconciliation(self):
        touch_task = Task.objects.create(
            workspace=self.workspace, assigned_to=self.user, job=self.linked_job,
            company=self.other_company, title='Send Touch 1 to Alice',
            task_type=Task.Type.HIRING_TEAM_OUTREACH,
        )
        touch_task.contacts.add(self.contact)
        other_job_task = Task.objects.create(
            workspace=self.workspace, assigned_to=self.user, job=self.unlinked_job,
            company=self.company, title='Other job task',
        )
        closed_task = Task.objects.create(
            workspace=self.workspace, assigned_to=self.user, title='Already done',
            status=Task.Status.COMPLETED, completed_at=timezone.now(),
        )
        foreign_task = Task.objects.create(
            workspace=self.foreign_workspace, assigned_to=self.other, title='Foreign task',
        )

        # Validation & isolation checks on POST.
        for bad in (
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'completed_task_id': 'bad-uuid'},
            {'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'completed_task_id': str(closed_task.pk)},
            {'contact_id': str(self.contact.pk), 'job_id': str(self.linked_job.pk), 'subject': 'Hi', 'body': 'Body', 'completed_task_id': str(other_job_task.pk)},
        ):
            self.assertEqual(self.post_draft(bad).status_code, 400, bad)
        for missing in (foreign_task.pk, uuid4()):
            resp = self.post_draft({'contact_id': str(self.contact.pk), 'subject': 'Hi', 'body': 'Body', 'completed_task_id': str(missing)})
            self.assertEqual(resp.status_code, 404)

        # Create draft linked to Touch 1 task, verify filter + PATCH clear/re-attach.
        created = self.post_draft({
            'contact_id': str(self.contact.pk),
            'job_id': str(self.linked_job.pk),
            'completed_task_id': str(touch_task.pk),
            'subject': 'Touch 1 for Staff Engineer',
            'body': 'Hi Alice, reaching out about the Staff Engineer role.',
            'outreach_stage': 'touch_1',
        }, headers={'HTTP_IDEMPOTENCY_KEY': 'task-draft-1'})
        self.assertEqual(created.status_code, 201, created.content)
        draft_id = created.json()['id']
        self.assertEqual(created.json()['completed_task_id'], str(touch_task.pk))
        self.assertEqual(self.client.get('/api/v1/email-drafts/', {'completed_task_id': str(touch_task.pk)}).json()['count'], 1)
        self.assertEqual(self.client.get('/api/v1/email-drafts/', {'completed_task_id': str(foreign_task.pk)}).status_code, 404)

        # Different completed_task_id with same Idempotency-Key conflicts.
        self.assertEqual(self.post_draft({
            'contact_id': str(self.contact.pk), 'job_id': str(self.linked_job.pk),
            'completed_task_id': None, 'subject': 'Touch 1 for Staff Engineer',
            'body': 'Hi Alice, reaching out about the Staff Engineer role.', 'outreach_stage': 'touch_1',
        }, headers={'HTTP_IDEMPOTENCY_KEY': 'task-draft-1'}).status_code, 409)

        # PATCH can clear and re-attach completed_task_id.
        cleared = self.patch_draft(draft_id, {'revision': 1, 'completed_task_id': None})
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.json()['completed_task_id'])
        reattached = self.patch_draft(draft_id, {'revision': 2, 'completed_task_id': str(touch_task.pk)})
        self.assertEqual(reattached.status_code, 200)
        self.assertEqual(reattached.json()['completed_task_id'], str(touch_task.pk))

        # Browser preview announces task completion; confirming send closes and links the task in one step.
        browser = Client()
        browser.force_login(self.user)
        preview = browser.get(reverse('outbound_email:preview', args=[draft_id]))
        self.assertContains(preview, 'Send Touch 1 to Alice')
        self.assertContains(preview, 'Sending this email will also mark task')

        record = OutboundEmail.objects.get(pk=draft_id)
        confirm = email_services.confirm_token(record)
        send_resp = browser.post(reverse('outbound_email:send', args=[draft_id]), {'confirmation': confirm}, follow=True)
        self.assertContains(send_resp, 'Linked task marked completed.')

        record.refresh_from_db()
        touch_task.refresh_from_db()
        self.assertEqual(record.status, OutboundEmail.Status.ACCEPTED)
        self.assertIsNotNone(record.activity_id)
        self.assertEqual(record.activity.completed_task_id, touch_task.pk)
        self.assertEqual(record.activity.networking_type, Task.Type.HIRING_TEAM_OUTREACH)
        self.assertEqual(touch_task.status, Task.Status.COMPLETED)
        self.assertEqual(touch_task.completed_at, record.accepted_at)

    def test_send_is_fail_safe_if_linked_task_was_already_closed_and_compose_task_prepopulation(self):
        task = Task.objects.create(
            workspace=self.workspace, assigned_to=self.user, job=self.linked_job,
            company=self.other_company, title='Recruiter follow-up',
            task_type=Task.Type.JOB_FOLLOW_UP,
        )
        # Browser compose with ?task= prepopulates completed_task and job.
        browser = Client()
        browser.force_login(self.user)
        compose = browser.get(reverse('outbound_email:compose', args=[self.contact.pk]) + f'?task={task.pk}')
        self.assertEqual(compose.status_code, 200)
        self.assertEqual(compose.context['form'].initial.get('completed_task'), task.pk)
        self.assertEqual(compose.context['form'].initial.get('job'), self.linked_job.pk)

        draft = self.post_draft({
            'contact_id': str(self.contact.pk),
            'job_id': str(self.linked_job.pk),
            'completed_task_id': str(task.pk),
            'subject': 'Quick follow-up',
            'body': 'Checking back in on the role.',
        }).json()
        draft_id = draft['id']

        # Manually cancel the task before sending; unrelated PATCH edits still succeed.
        task.set_status(Task.Status.CANCELLED)
        edited = self.patch_draft(draft_id, {'revision': 1, 'subject': 'Quick follow-up (updated)'})
        self.assertEqual(edited.status_code, 200)

        preview = browser.get(reverse('outbound_email:preview', args=[draft_id]))
        self.assertContains(preview, 'will not be changed when sending')

        record = OutboundEmail.objects.get(pk=draft_id)
        browser.post(reverse('outbound_email:send', args=[draft_id]), {'confirmation': email_services.confirm_token(record)})
        record.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(record.status, OutboundEmail.Status.ACCEPTED)
        self.assertIsNotNone(record.activity_id)
        self.assertIsNone(record.activity.completed_task_id)
        self.assertEqual(record.activity.networking_type, Task.Type.JOB_FOLLOW_UP)
        self.assertEqual(task.status, Task.Status.CANCELLED)
