from datetime import timedelta
from email import message_from_bytes
from io import StringIO
import smtplib
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models.query import QuerySet
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobContact, JobOpportunity
from notifications.models import NotificationPreferences
from outbound_email import services
from outbound_email.forms import DraftForm
from outbound_email.models import OutboundEmail

SIGNATURE = 'Casey Example\ncasey@example.com\n555-0100'


@override_settings(DEBUG=True, CRM_EMAIL_ENABLED=True,
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   DEFAULT_FROM_EMAIL='Casey Example <casey@example.com>', CRM_EMAIL_REPLY_TO='casey@example.com',
                   CRM_EMAIL_SIGNATURE=SIGNATURE, EMAIL_TIMEOUT=15)
class EmailTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('email-owner', email='owner@example.com')
        cls.user.user_permissions.add(Permission.objects.get(codename='send_email', content_type__app_label='outbound_email'))
        cls.other = get_user_model().objects.create_user('email-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme')
        cls.contact = Contact.objects.create(workspace=cls.workspace, first_name='Alice', email='alice@example.com', company=cls.company)
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, title='Engineer', company=cls.company)
        JobContact.objects.create(contact=cls.contact, job=cls.job)
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign, first_name='Secret', email='secret@example.com')
        cls.foreign_job = JobOpportunity.objects.create(workspace=cls.foreign, title='Secret job')

    def setUp(self):
        self.client.force_login(self.user)

    def draft(self, **changes):
        data = dict(recipient=self.contact.email, subject='Personal introduction', body='Hello Alice,\n\n    Some  thoughts.\n', job=self.job,
                    creation_token=services.creation_token(user=self.user, workspace=self.workspace, contact=self.contact))
        data.update(changes)
        return services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact, data=data)

    def send(self, record, **kwargs):
        return services.send_email(identifier=record.pk, workspace=self.workspace, user=self.user,
                                   token=kwargs.pop('token', services.confirm_token(record)), **kwargs)

    def test_compose_prepopulation_and_get_does_not_write(self):
        response = self.client.get(reverse('outbound_email:compose', args=[self.contact.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form'].initial['recipient'], self.contact.email)
        self.assertEqual(response.context['form'].initial['job'], self.job.pk)
        self.assertEqual(OutboundEmail.objects.count(), 0)
        self.assertContains(response, 'readonly')
        self.assertContains(response, '555-0100')
        self.assertContains(self.client.get(self.contact.get_absolute_url()), 'Compose Email')
        self.assertContains(self.client.get(self.job.get_absolute_url()), reverse('outbound_email:compose', args=[self.contact.pk]) + f'?job={self.job.pk}')

    def test_multiple_jobs_do_not_auto_select_and_explicit_context_selects(self):
        second = JobOpportunity.objects.create(workspace=self.workspace, title='Second role')
        JobContact.objects.create(contact=self.contact, job=second)
        url = reverse('outbound_email:compose', args=[self.contact.pk])
        self.assertIsNone(self.client.get(url).context['form'].initial.get('job'))
        self.assertEqual(self.client.get(url, {'job': second.pk}).context['form'].initial['job'], second.pk)
        unlinked = JobOpportunity.objects.create(workspace=self.workspace, title='Unlinked')
        self.assertEqual(self.client.get(url, {'job': unlinked.pk}).status_code, 404)

    def test_missing_contact_email_explained_and_recipient_validation(self):
        self.contact.email = ''
        self.contact.save()
        response = self.client.get(reverse('outbound_email:compose', args=[self.contact.pk]))
        self.assertContains(response, 'This contact has no email address')
        for recipient in ['bad', 'alice@example.com\r\nBcc: victim@example.com', 'alice@example.com,bob@example.com']:
            form = DraftForm({'recipient': recipient, 'revision': 0}, workspace=self.workspace, contact=self.contact)
            self.assertFalse(form.is_valid())
            self.assertIn('recipient', form.errors)

    def test_partial_draft_post_save_edit_and_preview_preserve_text(self):
        url = reverse('outbound_email:compose', args=[self.contact.pk])
        initial = self.client.get(url).context['form'].initial
        body = '\nHello,\r\n\r\n    1. Preserve  spaces.\r\n<script>unsafe()</script>\n\n'
        response = self.client.post(url, {'creation_token': initial['creation_token'], 'revision': 0, 'body': body, 'action': 'save'})
        record = OutboundEmail.objects.get()
        self.assertRedirects(response, record.get_absolute_url())
        self.assertEqual(record.body, body.replace('\r\n', '\n'))
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(len(mail.outbox), 0)
        response = self.client.get(reverse('outbound_email:edit', args=[record.pk]))
        self.assertEqual(response.context['form'].instance.body, record.body)
        data = dict(revision=record.revision, recipient='alternate@example.com', subject='Updated subject', body=record.body, action='preview')
        response = self.client.post(reverse('outbound_email:edit', args=[record.pk]), data)
        self.assertRedirects(response, reverse('outbound_email:preview', args=[record.pk]))
        preview = self.client.get(response.url)
        record.refresh_from_db()
        self.assertContains(preview, escape(record.rendered_body))
        self.assertNotContains(preview, '<script>unsafe()</script>')
        self.assertContains(preview, 'Confirm Simulated Send')
        self.assertEqual(self.contact.email, 'alice@example.com')
        self.assertIsNone(record.job_id)
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_create_resubmission_and_stale_edit_do_not_overwrite(self):
        record = self.draft()
        token = services.creation_token(user=self.user, workspace=self.workspace, contact=self.contact, identifier=record.pk)
        with self.assertRaises(ValidationError):
            services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact,
                data=dict(creation_token=token, body='Overwrite'))
        data = dict(revision=record.revision, recipient=record.recipient, subject='First edit', body=record.body, job=self.job)
        services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact, identifier=record.pk, data=data)
        with self.assertRaises(ValidationError):
            services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact, identifier=record.pk, data=dict(data, subject='Stale edit'))
        record.refresh_from_db()
        self.assertEqual(record.subject, 'First edit')
        self.assertEqual(OutboundEmail.objects.count(), 1)

    def test_signature_exactly_once_across_edits_preview_send_and_activity(self):
        body = 'Hello,\n\n' + SIGNATURE + '\n'
        record = self.draft(body=body)
        self.assertEqual(record.rendered_body, body)
        record = services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact, identifier=record.pk,
            data=dict(revision=record.revision, recipient=record.recipient, subject=record.subject, body=record.body, job=self.job))
        sent = self.send(record)
        self.assertEqual(mail.outbox[0].body, body)
        self.assertEqual(sent.rendered_body.count(SIGNATURE), 1)
        self.assertEqual(sent.activity.notes.count(SIGNATURE), 1)
        self.assertEqual(mail.outbox[0].reply_to, ['casey@example.com'])
        self.assertEqual(mail.outbox[0].extra_headers['Message-ID'], sent.message_id)
        with override_settings(CRM_EMAIL_SIGNATURE='Different future signature'):
            sent.refresh_from_db()
            self.assertEqual(sent.rendered_body, body)

    def test_accepted_email_logs_one_complete_activity_in_all_existing_histories(self):
        record = self.draft()
        sent = self.send(record)
        self.assertEqual(sent.status, 'accepted')
        activity = sent.activity
        self.assertEqual(activity.activity_type, Activity.Type.EMAIL)
        self.assertEqual(activity.subject, sent.subject)
        self.assertEqual(activity.occurred_at, sent.accepted_at)
        self.assertEqual(activity.created_by, self.user)
        self.assertEqual(activity.company, self.company)
        self.assertEqual(activity.job, self.job)
        self.assertEqual(list(activity.contacts.all()), [self.contact])
        self.assertIn(sent.rendered_body, activity.notes)
        self.assertIn(sent.recipient, activity.notes)
        for obj in [self.contact, self.job, self.company]:
            response = self.client.get(reverse(f'{obj._meta.app_label}:activity_history', args=[obj.pk]))
            self.assertIn(activity, response.context['related_activities'])
        self.assertContains(self.client.get(activity.get_absolute_url()), sent.get_absolute_url())
        self.assertEqual(len(mail.outbox), 1)
        self.send(record)
        services.reconcile_activity(sent.pk, self.workspace)
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_no_job_activity_is_in_contact_and_company_histories(self):
        sent = self.send(self.draft(job=None))
        self.assertIsNone(sent.activity.job_id)
        self.assertEqual(sent.activity.company, self.company)

    @patch('outbound_email.services.get_connection')
    def test_open_authentication_and_connection_failure_are_failed_sanitized(self, connect):
        for failure in [smtplib.SMTPAuthenticationError(535, b'PASSWORD-SECRET'), ConnectionRefusedError('PASSWORD-SECRET')]:
            backend = Mock()
            backend.open.side_effect = failure
            connect.return_value = backend
            sent = self.send(self.draft())
            self.assertEqual(sent.status, 'failed')
            self.assertNotIn('PASSWORD-SECRET', sent.error)
            backend.send_messages.assert_not_called()
        self.assertFalse(Activity.objects.exists())

    @patch('outbound_email.services.get_connection')
    def test_smtp_rejection_is_failed_but_timeout_and_disconnect_are_unknown(self, connect):
        for failure, expected in [(smtplib.SMTPDataError(550, b'private provider data'), 'failed'),
                                  (smtplib.SMTPRecipientsRefused({'alice@example.com': (550, b'private')}), 'failed'),
                                  (TimeoutError('private'), 'unknown'), (smtplib.SMTPServerDisconnected('private'), 'unknown')]:
            backend = Mock()
            backend.send_messages.side_effect = failure
            connect.return_value = backend
            record = self.draft()
            sent = self.send(record)
            self.assertEqual(sent.status, expected)
            self.assertIsNone(sent.accepted_at)
            self.assertIsNone(sent.activity_id)
            self.assertNotIn('private', sent.error)
            self.send(record)
            self.assertEqual(backend.send_messages.call_count, 1)

    @patch('outbound_email.services.get_connection')
    def test_cleanup_error_after_acceptance_does_not_change_outcome(self, connect):
        backend = Mock()
        backend.send_messages.return_value = 1
        backend.close.side_effect = smtplib.SMTPResponseException(500, b'private')
        connect.return_value = backend
        with self.assertLogs('outbound_email.services', level='WARNING') as logs:
            sent = self.send(self.draft())
        self.assertEqual(sent.status, 'accepted')
        self.assertIsNotNone(sent.activity_id)
        self.assertNotIn('private', str(logs.output))

    def test_activity_failure_retains_acceptance_and_reconciles_without_resend(self):
        record = self.draft()
        with patch('outbound_email.services.Activity.objects.get_or_create', side_effect=DatabaseError('private')):
            with self.assertLogs('outbound_email.services', level='ERROR'):
                sent = self.send(record)
        self.assertEqual(sent.status, 'accepted')
        self.assertIsNone(sent.activity_id)
        self.assertEqual(len(mail.outbox), 1)
        response = self.client.post(reverse('outbound_email:reconcile', args=[sent.pk]))
        self.assertEqual(response.status_code, 302)
        sent.refresh_from_db()
        self.assertIsNotNone(sent.activity_id)
        self.client.post(reverse('outbound_email:reconcile', args=[sent.pk]))
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_stale_preview_and_changed_settings_block_send(self):
        record = self.draft()
        old_token = services.confirm_token(record)
        record = services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact, identifier=record.pk,
            data=dict(revision=record.revision, recipient=record.recipient, subject='Changed', body=record.body, job=self.job))
        with self.assertRaises(ValidationError):
            self.send(record, token=old_token)
        with override_settings(CRM_EMAIL_SIGNATURE='Changed signature'):
            with self.assertRaises(ValidationError):
                self.send(record)
        self.assertEqual(len(mail.outbox), 0)
        record.refresh_from_db()
        self.assertEqual(record.status, 'draft')

    def test_expired_or_missing_confirmation_blocks_send(self):
        record = self.draft()
        for token in ['', 'tampered']:
            with self.assertRaises(ValidationError):
                self.send(record, token=token)
        with patch('django.core.signing.time.time', return_value=timezone.now().timestamp() - 7200):
            token = services.confirm_token(record)
        with self.assertRaises(ValidationError):
            self.send(record, token=token)
        self.assertEqual(len(mail.outbox), 0)

    def test_disabled_send_preserves_drafts_history_and_manual_logging(self):
        sent = self.send(self.draft())
        record = self.draft()
        with override_settings(CRM_EMAIL_ENABLED=False):
            with self.assertRaises(ValidationError):
                self.send(record)
            for url in [sent.get_absolute_url(), record.get_absolute_url(), reverse('outbound_email:preview', args=[record.pk]), reverse('outbound_email:edit', args=[record.pk])]:
                self.assertEqual(self.client.get(url).status_code, 200)
            response = self.client.post(reverse('activities:create') + f'?contact={self.contact.pk}',
                {'activity_type': 'email', 'occurred_at': '2026-12-02T10:00', 'subject': 'Incoming Gmail reply',
                 'notes': 'Manually recorded correspondence', 'contacts': [self.contact.pk]})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(Activity.objects.filter(subject='Incoming Gmail reply').exists())

    def test_permissions_workspace_isolation_and_foreign_tokens(self):
        own = self.draft()
        self.client.force_login(self.other)
        for name in ['detail', 'edit', 'preview', 'delete']:
            self.assertEqual(self.client.get(reverse(f'outbound_email:{name}', args=[own.pk])).status_code, 404)
        for name in ['send', 'reconcile', 'recover', 'resolve', 'copy']:
            self.assertEqual(self.client.post(reverse(f'outbound_email:{name}', args=[own.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('outbound_email:list')), own.subject)
        self.assertEqual(self.client.get(reverse('outbound_email:test')).status_code, 403)
        with self.assertRaises(PermissionDenied):
            services.send_email(identifier=own.pk, workspace=self.foreign, user=self.other, token='')
        self.other.is_superuser = True
        self.other.save()
        self.assertEqual(self.client.get(own.get_absolute_url()).status_code, 404)
        token = services.creation_token(user=self.user, workspace=self.workspace, contact=self.contact)
        with self.assertRaises(ValidationError):
            services.creation_id(token, user=self.other, workspace=self.foreign, contact=self.foreign_contact)
        self.client.logout()
        self.assertEqual(self.client.get(own.get_absolute_url()).status_code, 302)

    def test_member_without_send_permission_can_draft_but_cannot_send(self):
        self.user.user_permissions.clear()
        fresh_user = get_user_model().objects.get(pk=self.user.pk)
        record = self.draft()
        with self.assertRaises(PermissionDenied):
            services.send_email(identifier=record.pk, workspace=self.workspace, user=fresh_user, token=services.confirm_token(record))
        response = self.client.post(reverse('outbound_email:send', args=[record.pk]), {'confirmation': services.confirm_token(record)})
        self.assertEqual(response.status_code, 403)

    def test_csrf_and_post_only_actions(self):
        record = self.draft()
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        for action in ['send', 'resolve', 'recover', 'reconcile', 'copy']:
            url = reverse(f'outbound_email:{action}', args=[record.pk])
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(csrf_client.post(url).status_code, 403)
        self.assertEqual(csrf_client.post(reverse('outbound_email:delete', args=[record.pk])).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_email_deletion_confirmation_and_linked_activity_retained(self):
        record = self.draft()
        url = reverse('outbound_email:delete', args=[record.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertTrue(OutboundEmail.objects.filter(pk=record.pk).exists())
        self.client.post(url)
        self.assertFalse(OutboundEmail.objects.filter(pk=record.pk).exists())
        sent = self.send(self.draft())
        activity_id = sent.activity_id
        self.client.post(reverse('outbound_email:delete', args=[sent.pk]))
        self.assertFalse(OutboundEmail.objects.filter(pk=sent.pk).exists())
        self.assertTrue(Activity.objects.filter(pk=activity_id).exists())

    def test_deleted_contact_job_and_activity_preserve_correspondence(self):
        sent = self.send(self.draft())
        body = sent.rendered_body
        sent.activity.delete()
        self.contact.delete()
        self.job.delete()
        sent.refresh_from_db()
        self.assertIsNone(sent.activity_id)
        self.assertIsNone(sent.contact_id)
        self.assertIsNone(sent.job_id)
        self.assertEqual(sent.rendered_body, body)
        self.assertContains(self.client.get(sent.get_absolute_url()), sent.recipient)
        services.reconcile_activity(sent.pk, self.workspace)
        self.assertEqual(Activity.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_test_email_requires_preview_is_idempotent_and_never_logs_activity(self):
        self.assertFalse(NotificationPreferences.objects.exists())
        url = reverse('outbound_email:test')
        response = self.client.get(url)
        self.assertContains(response, 'casey@example.com')
        token = response.context['form'].initial['creation_token']
        response = self.client.post(url, {'recipient': 'test@example.com', 'creation_token': token})
        record = OutboundEmail.objects.get()
        self.assertEqual(record.purpose, 'test')
        self.assertEqual(len(mail.outbox), 0)
        self.assertRedirects(response, reverse('outbound_email:preview', args=[record.pk]))
        self.client.post(url, {'recipient': 'test@example.com', 'creation_token': token})
        self.assertEqual(OutboundEmail.objects.count(), 1)
        preview = self.client.get(reverse('outbound_email:preview', args=[record.pk]))
        self.client.post(reverse('outbound_email:send', args=[record.pk]), {'confirmation': preview.context['confirmation']})
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('[JobCRM TEST]', mail.outbox[0].subject)
        self.assertIn(SIGNATURE, mail.outbox[0].body)
        self.assertFalse(Activity.objects.exists())
        self.assertFalse(NotificationPreferences.objects.exists())

    def test_recovery_command_never_sends_and_leaves_live_attempt_alone(self):
        interrupted = self.draft()
        live = self.draft()
        for record, when in [(interrupted, timezone.now() - timedelta(hours=1)), (live, timezone.now())]:
            OutboundEmail.objects.filter(pk=record.pk).update(status='sending', attempted_at=when)
        output = StringIO()
        call_command('reconcile_outbound_email', stdout=output)
        interrupted.refresh_from_db()
        live.refresh_from_db()
        self.assertEqual(interrupted.status, 'unknown')
        self.assertEqual(live.status, 'sending')
        self.assertIn('No email sent', output.getvalue())
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(Activity.objects.exists())

    def test_unknown_resolution_requires_evidence_and_never_resends(self):
        record = self.draft()
        OutboundEmail.objects.filter(pk=record.pk).update(status='unknown', attempted_at=timezone.now(), attempted_by=self.user)
        with self.assertRaises(ValidationError):
            services.resolve_unknown(identifier=record.pk, workspace=self.workspace, user=self.user, outcome='accepted', note='')
        resolved = services.resolve_unknown(identifier=record.pk, workspace=self.workspace, user=self.user,
                                             outcome='accepted', note='Provider support confirmed this Message-ID.')
        self.assertEqual(resolved.status, 'accepted')
        self.assertEqual(resolved.resolved_by, self.user)
        self.assertIsNotNone(resolved.activity_id)
        self.assertEqual(len(mail.outbox), 0)
        self.send(record)
        self.assertEqual(len(mail.outbox), 0)

    def test_failed_copy_requires_new_preview_and_blocks_unknown_copy(self):
        record = self.draft()
        OutboundEmail.objects.filter(pk=record.pk).update(status='unknown')
        self.client.post(reverse('outbound_email:copy', args=[record.pk]))
        self.assertEqual(OutboundEmail.objects.count(), 1)
        services.resolve_unknown(identifier=record.pk, workspace=self.workspace, user=self.user,
                                  outcome='failed', note='Provider verified no acceptance.')
        response = self.client.get(record.get_absolute_url())
        token = response.context['copy_token']
        response = self.client.post(reverse('outbound_email:copy', args=[record.pk]), {'creation_token': token})
        self.assertEqual(response.status_code, 302)
        copy = OutboundEmail.objects.exclude(pk=record.pk).get()
        self.assertEqual(copy.status, 'draft')
        self.assertEqual(copy.body, record.body)
        self.assertIsNone(copy.message_id)
        self.client.post(reverse('outbound_email:copy', args=[record.pk]), {'creation_token': token})
        self.assertEqual(OutboundEmail.objects.count(), 2)
        self.assertEqual(len(mail.outbox), 0)

    def test_cross_workspace_and_unlinked_job_form_validation(self):
        form = DraftForm(dict(recipient=self.contact.email, subject='Hello', body='Hello', job=self.foreign_job.pk, revision=0),
                         workspace=self.workspace, contact=self.contact)
        self.assertFalse(form.is_valid())
        self.assertIn('job', form.errors)
        record = self.draft()
        record.contact = self.foreign_contact
        with self.assertRaises(ValidationError):
            record.full_clean()

    def test_changed_relationship_and_header_injection_are_blocked_before_smtp(self):
        record = self.draft()
        JobContact.objects.filter(contact=self.contact, job=self.job).delete()
        with self.assertRaises(ValidationError):
            self.send(record)
        record = self.draft(job=None)
        OutboundEmail.objects.filter(pk=record.pk).update(subject='Hello\nBcc: private@example.com')
        record.refresh_from_db()
        with self.assertRaises(ValidationError):
            self.send(record)
        self.assertEqual(len(mail.outbox), 0)

    def test_accepted_constraint_and_no_activity_for_failures(self):
        record = self.draft()
        with self.assertRaises(IntegrityError), transaction.atomic():
            OutboundEmail.objects.filter(pk=record.pk).update(status='accepted')
        OutboundEmail.objects.filter(pk=record.pk).update(status='failed')
        services.reconcile_activity(record.pk, self.workspace)
        self.assertFalse(Activity.objects.exists())

    def test_production_rejects_local_backend_and_configuration_errors_are_nonfatal(self):
        with override_settings(DEBUG=False):
            self.assertIn('Production outreach requires the standard Django SMTP backend.', services.configuration_errors())
        with override_settings(EMAIL_BACKEND=services.SMTP_BACKEND, EMAIL_HOST='', EMAIL_USE_TLS=True, EMAIL_USE_SSL=True,
                               EMAIL_TIMEOUT=0, DEFAULT_FROM_EMAIL='invalid', CRM_EMAIL_SIGNATURE=''):
            errors = services.configuration_errors()
            self.assertGreaterEqual(len(errors), 5)
            self.assertEqual(self.client.get(self.contact.get_absolute_url()).status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_enclosing_transaction_rejected_before_network_or_claim(self):
        record = self.draft()
        with transaction.atomic():
            with self.assertRaises(RuntimeError):
                self.send(record)
        record.refresh_from_db()
        self.assertEqual(record.status, 'draft')
        self.assertEqual(len(mail.outbox), 0)

    def test_token_collision_cannot_link_unrelated_manual_activity(self):
        record = self.draft()
        manual = Activity.objects.create(workspace=self.workspace, created_by=self.user,
                                         submission_token=record.pk, subject='Manual correspondence', notes='Keep manual text.')
        with self.assertLogs('outbound_email.services', level='ERROR'):
            sent = self.send(record)
        self.assertEqual(sent.status, 'accepted')
        self.assertIsNone(sent.activity_id)
        manual.refresh_from_db()
        self.assertEqual(manual.notes, 'Keep manual text.')
        self.assertEqual(len(mail.outbox), 1)

    def test_lists_filter_by_contact_and_job_and_preserve_history_cache_policy(self):
        record = self.draft()
        unrelated = Contact.objects.create(workspace=self.workspace, first_name='Bob')
        url = reverse('outbound_email:list')
        self.assertContains(self.client.get(url, {'job': self.job.pk}), record.subject)
        self.assertNotContains(self.client.get(url, {'contact': unrelated.pk}), record.subject)
        self.assertEqual(self.client.get(url, {'job': self.foreign_job.pk}).status_code, 404)
        self.assertIn('no-store', self.client.get(record.get_absolute_url())['Cache-Control'])

    @override_settings(EMAIL_BACKEND=services.SMTP_BACKEND, EMAIL_HOST='smtp.example.com',
                       EMAIL_HOST_USER='smtp-user', EMAIL_HOST_PASSWORD='PRIVATE-PASSWORD',
                       EMAIL_USE_TLS=True, EMAIL_USE_SSL=False)
    @patch('django.core.mail.backends.smtp.smtplib.SMTP')
    def test_standard_django_smtp_backend_uses_message_snapshot_and_signature(self, smtp):
        smtp.return_value.sendmail.return_value = {}
        record = self.draft()
        sent = self.send(record)
        smtp.assert_called_once()
        self.assertEqual(smtp.call_args.args, ('smtp.example.com', 587))
        self.assertEqual(smtp.call_args.kwargs['timeout'], 15)
        smtp.return_value.starttls.assert_called_once()
        smtp.return_value.login.assert_called_once_with('smtp-user', 'PRIVATE-PASSWORD')
        smtp.return_value.sendmail.assert_called_once()
        smtp.return_value.quit.assert_called_once()
        sender, recipients, raw = smtp.return_value.sendmail.call_args.args
        self.assertEqual(sender, record.from_email)
        self.assertEqual(recipients, [record.recipient])
        message = message_from_bytes(raw)
        self.assertEqual(message['Message-ID'], sent.message_id)
        self.assertEqual(message['Reply-To'], 'casey@example.com')
        body = message.get_payload(decode=True).decode(message.get_content_charset()).replace('\r\n', '\n')
        self.assertEqual(body, sent.rendered_body)
        self.assertFalse(sent.is_simulated)
        self.assertEqual(sent.status, 'accepted')
        self.assertIn('SMTP accepted', sent.activity.notes)

    def test_result_database_failure_leaves_claim_and_never_repeats_send(self):
        record = self.draft()
        original_update = QuerySet.update

        def update(queryset, **kwargs):
            if kwargs.get('status') == 'accepted':
                raise DatabaseError('Synthetic persistence failure after acceptance')
            return original_update(queryset, **kwargs)

        with patch.object(QuerySet, 'update', autospec=True, side_effect=update):
            with self.assertRaises(DatabaseError):
                self.send(record)
        record.refresh_from_db()
        self.assertEqual(record.status, 'sending')
        self.assertIsNotNone(record.message_id)
        self.assertEqual(len(mail.outbox), 1)
        self.send(record)
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(Activity.objects.exists())

    def test_delete_test_and_outreach_records_in_every_finished_status(self):
        for purpose in ('test', 'outreach'):
            for status in ('draft', 'accepted', 'failed', 'unknown'):
                with self.subTest(purpose=purpose, status=status):
                    record = OutboundEmail.objects.create(workspace=self.workspace, created_by=self.user,
                        purpose=purpose, status=status, subject='Disposable test',
                        accepted_at=timezone.now() if status == 'accepted' else None)
                    url = reverse('outbound_email:delete', args=[record.pk])
                    self.assertContains(self.client.get(url), 'Delete email record?')
                    self.assertTrue(OutboundEmail.objects.filter(pk=record.pk).exists())
                    self.assertRedirects(self.client.post(url), reverse('outbound_email:list'))
                    self.assertFalse(OutboundEmail.objects.filter(pk=record.pk).exists())
        self.assertFalse(Activity.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_delete_is_workspace_scoped_and_rechecks_sending_after_confirmation(self):
        record = self.draft()
        url = reverse('outbound_email:delete', args=[record.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        # A send can begin after the confirmation page was opened.
        OutboundEmail.objects.filter(pk=record.pk).update(status='sending')
        response = self.client.post(url, follow=True)
        self.assertContains(response, 'currently being sent')
        self.assertTrue(OutboundEmail.objects.filter(pk=record.pk, status='sending').exists())
        self.assertNotContains(self.client.get(url), '<form method="post">')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertTrue(OutboundEmail.objects.filter(pk=record.pk).exists())

    def test_delete_controls_on_email_pages_related_panels_and_activity(self):
        draft = self.draft()
        delete_url = reverse('outbound_email:delete', args=[draft.pk])
        for page in (reverse('outbound_email:list'), draft.get_absolute_url(),
                     reverse('outbound_email:edit', args=[draft.pk]),
                     reverse('outbound_email:preview', args=[draft.pk]),
                     self.contact.get_absolute_url(), self.job.get_absolute_url()):
            with self.subTest(page=page):
                self.assertContains(self.client.get(page), f'href="{delete_url}"')
        sent = self.send(draft)
        delete_url = reverse('outbound_email:delete', args=[sent.pk])
        for page in (reverse('outbound_email:list'), sent.get_absolute_url(),
                     self.contact.get_absolute_url(), self.job.get_absolute_url(),
                     sent.activity.get_absolute_url()):
            with self.subTest(page=page):
                self.assertContains(self.client.get(page), f'href="{delete_url}"')
        activity_id = sent.activity_id
        self.client.post(delete_url)
        self.assertTrue(Activity.objects.filter(pk=activity_id).exists())
        self.assertTrue(Contact.objects.filter(pk=self.contact.pk).exists())
        self.assertTrue(JobOpportunity.objects.filter(pk=self.job.pk).exists())
        self.assertNotContains(self.client.get(reverse('outbound_email:list')), 'Personal introduction')
