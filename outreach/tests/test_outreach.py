from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobContact, JobOpportunity
from notifications.models import NotificationPreferences, Delivery
from notifications.service import run_once, schedule
from outbound_email import services as email_services
from outreach.choices import Stage
from outreach.forms import FollowUpForm
from outreach.models import OutreachSequence, OutreachFollowUp
from outreach.services import add_business_days, ensure_sequences, suggestion, create_follow_up, set_status, task_outreach_paused
from tasks.models import Task


@override_settings(DEBUG=True, CRM_EMAIL_ENABLED=True, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   DEFAULT_FROM_EMAIL='Casey Example <casey@example.com>', CRM_EMAIL_REPLY_TO='casey@example.com', CRM_EMAIL_SIGNATURE='Casey Example',
                   EMAIL_TIMEOUT=15, TIME_ZONE='America/New_York')
class OutreachTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser('outreach-owner', email='owner@example.com')
        cls.other = get_user_model().objects.create_superuser('outreach-other', email='other@example.com')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme')
        cls.contact = Contact.objects.create(workspace=cls.workspace, first_name='Alice', email='alice@example.com', company=cls.company)
        cls.second = Contact.objects.create(workspace=cls.workspace, first_name='Bob')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, title='Role A', company=cls.company)
        cls.second_job = JobOpportunity.objects.create(workspace=cls.workspace, title='Role B', company=cls.company)
        JobContact.objects.create(job=cls.job, contact=cls.contact)
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign, first_name='Private')

    def setUp(self):
        self.client.force_login(self.user)

    def activity(self, stage=Stage.TOUCH_1, job=True, contacts=None, **kwargs):
        activity = Activity.objects.create(workspace=self.workspace, created_by=self.user,
            job=self.job if job is True else job or None, outreach_stage=stage, subject='Outreach discussion',
            occurred_at=kwargs.pop('occurred_at', timezone.now()), **kwargs)
        activity.contacts.set(contacts or [self.contact])
        ensure_sequences(activity)
        return activity

    def sequence(self, **kwargs):
        self.activity(**kwargs)
        return OutreachSequence.objects.get(contact=self.contact, job=self.job if kwargs.get('job', True) is True else kwargs.get('job') or None)

    def follow_up(self, sequence, stage=Stage.TOUCH_2, **overrides):
        initial = suggestion(sequence)
        data = dict(title=initial['label'], due_date=initial['due_date'].isoformat(), description=initial['description'], reminder_mode='default')
        data.update(overrides)
        form = FollowUpForm(data, sequence=sequence, workspace=self.workspace, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        return create_follow_up(sequence_id=sequence.pk, workspace=self.workspace, user=self.user, stage=stage, form=form)

    def draft(self, stage=Stage.TOUCH_2):
        return email_services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact,
            data=dict(recipient=self.contact.email, subject='A personal email', body='Hello Alice,', job=self.job, outreach_stage=stage,
                      creation_token=email_services.creation_token(user=self.user, workspace=self.workspace, contact=self.contact)))

    def send(self, record):
        return email_services.send_email(identifier=record.pk, workspace=self.workspace, user=self.user, token=email_services.confirm_token(record))

    def test_stage_on_manual_activity_creates_context_sequences_once_including_inline_contact(self):
        data = dict(activity_type='linkedin_message', outreach_stage='touch_1', subject='Introduction',
                    occurred_at='2026-12-02T10:00', contacts=[self.contact.pk, self.second.pk], job=self.job.pk)
        response = self.client.post(reverse('activities:create'), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(OutreachSequence.objects.count(), 2)
        activity = Activity.objects.get()
        ensure_sequences(activity)
        self.assertEqual(OutreachSequence.objects.count(), 2)
        data.update(contacts=[], create_contact='on', **{'related-first_name': 'New person', 'related-email': 'new@example.com'})
        self.assertEqual(self.client.post(reverse('activities:create'), data).status_code, 302)
        self.assertEqual(OutreachSequence.objects.count(), 3)

    def test_stage_requires_contact_but_unspecified_manual_workflow_unchanged(self):
        data = dict(activity_type='email', outreach_stage='touch_1', subject='Email', occurred_at='2026-12-02T10:00')
        response = self.client.post(reverse('activities:create'), data)
        self.assertContains(response, 'Choose at least one contact')
        self.assertFalse(Activity.objects.exists())
        data['outreach_stage'] = ''
        self.assertEqual(self.client.post(reverse('activities:create'), data).status_code, 302)
        self.assertFalse(OutreachSequence.objects.exists())

    def test_contacts_jobs_and_contact_only_outreach_are_independent(self):
        self.activity(job=self.second_job)
        self.activity(job=None)
        self.activity(contacts=[self.second])
        self.activity()
        self.assertEqual(OutreachSequence.objects.count(), 4)
        with self.assertRaises(IntegrityError), transaction.atomic():
            OutreachSequence.objects.create(workspace=self.workspace, contact=self.contact, job=None)
        self.assertEqual(OutreachSequence.objects.get(contact=self.contact, job=None).next_stage, Stage.TOUCH_2)

    def test_other_unspecified_draft_failed_and_unknown_do_not_advance(self):
        for stage in [Stage.OTHER, Stage.UNSPECIFIED]:
            self.activity(stage=stage)
        self.assertFalse(OutreachSequence.objects.exists())
        record = self.draft()
        self.assertFalse(OutreachSequence.objects.exists())
        for status in ['failed', 'unknown']:
            from outbound_email.models import OutboundEmail
            OutboundEmail.objects.filter(pk=record.pk).update(status=status)
            self.assertFalse(OutreachSequence.objects.exists())

    def test_accepted_email_copies_stage_and_offers_optional_third_task(self):
        self.activity()
        record = self.send(self.draft())
        self.assertEqual(record.activity.outreach_stage, Stage.TOUCH_2)
        sequence = OutreachSequence.objects.get()
        proposed = suggestion(sequence)
        self.assertEqual(proposed['stage'], Stage.TOUCH_3)
        for text in ['optional', 'company and industry news', 'independent article', 'personalized observation', 'useful reason']:
            self.assertIn(text, proposed['description'])
        self.assertFalse(Task.objects.exists())
        self.assertContains(self.client.get(record.get_absolute_url()), sequence.get_absolute_url())

    def test_send_confirmation_opens_next_task_form_directly(self):
        for job in (self.job, None):
            with self.subTest(job=job):
                record = email_services.save_draft(user=self.user, workspace=self.workspace, contact=self.contact,
                    data=dict(recipient=self.contact.email, subject='Introduction', body='Hello Alice,',
                              job=job, outreach_stage=Stage.TOUCH_1,
                              creation_token=email_services.creation_token(
                                  user=self.user, workspace=self.workspace, contact=self.contact)))
                response = self.client.post(reverse('outbound_email:send', args=[record.pk]),
                    {'confirmation': email_services.confirm_token(record)}, follow=True)
                sequence = OutreachSequence.objects.get(contact=self.contact, job=job)
                url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2])
                self.assertContains(response,
                    f'<a class="btn btn-primary" href="{url}">Create follow-up task</a>', html=True)
                form_response = self.client.get(url)
                proposed = suggestion(sequence)
                form = form_response.context['form']
                self.assertEqual(form.initial['due_date'], proposed['due_date'])
                self.assertEqual(form.initial['description'], proposed['description'])
                self.assertEqual(form.initial['job'], job.pk if job else None)
                self.assertEqual(form.initial['contacts'], [self.contact.pk])
                self.assertFalse(Task.objects.exists())
        self.assertEqual(len(mail.outbox), 2)

    def test_outreach_prioritizes_create_task_then_links_existing_task(self):
        record = self.send(self.draft(stage=Stage.TOUCH_1))
        sequence = OutreachSequence.objects.get()
        url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2])
        response = self.client.get(sequence.get_absolute_url())
        content = response.content.decode()
        self.assertLess(content.index(f'href="{url}"'), content.index('>Log Activity / Incoming Reply</a>'))
        self.assertLess(content.index('>Log Activity / Incoming Reply</a>'), content.index('>Compose Email</a>'))
        response = self.client.post(url, dict(title='My follow-up', due_date='2027-01-14', reminder_mode='off'))
        task = Task.objects.get()
        self.assertRedirects(response, task.get_absolute_url())
        self.assertEqual(task.outreach_follow_up.stage, Stage.TOUCH_2)
        self.assertEqual(task.job, self.job)
        self.assertEqual(list(task.contacts.all()), [self.contact])
        for page in (sequence.get_absolute_url(), record.get_absolute_url()):
            response = self.client.get(page)
            style = 'btn-outline-primary' if page == sequence.get_absolute_url() else 'btn-primary'
            self.assertContains(response,
                f'<a class="btn {style}" href="{task.get_absolute_url()}">View follow-up task</a>', html=True)
            self.assertNotContains(response, '>Create follow-up task</a>')
        self.assertEqual(Task.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_networking_type_carries_through_sequence_task_and_completion(self):
        sequence = self.sequence(networking_type=Task.Type.JOB_FOLLOW_UP)
        url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2])
        self.assertEqual(self.client.get(url).context['form']['task_type'].value(), Task.Type.JOB_FOLLOW_UP)
        self.assertEqual(self.client.post(url, {'title': 'Call Alice'}).status_code, 302)
        task = Task.objects.get()
        self.assertEqual(task.task_type, Task.Type.JOB_FOLLOW_UP)
        response = self.client.get(reverse('activities:create'), {'task': task.pk})
        self.assertEqual(response.context['form']['outreach_stage'].value(), Stage.TOUCH_2)
        self.assertEqual(response.context['form']['networking_type'].value(), Task.Type.JOB_FOLLOW_UP)
        response = self.client.post(reverse('activities:create'), dict(
            activity_type='phone_call', occurred_at='2026-12-08T10:00', completed_task=task.pk,
            outreach_stage=Stage.TOUCH_2, contacts=[self.contact.pk], job=self.job.pk))
        self.assertEqual(response.status_code, 302)
        activity = Activity.objects.get(completed_task=task)
        self.assertEqual(activity.networking_type, Task.Type.JOB_FOLLOW_UP)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.COMPLETED)

    def test_email_followup_action_tracks_current_sequence_progress(self):
        record = self.send(self.draft(stage=Stage.TOUCH_1))
        self.activity(stage=Stage.TOUCH_2)
        sequence = OutreachSequence.objects.get()
        url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_3])
        self.assertContains(self.client.get(record.get_absolute_url()),
            f'<a class="btn btn-primary" href="{url}">Create follow-up task</a>', html=True)
        self.activity(stage=Stage.TOUCH_3)
        self.assertNotContains(self.client.get(record.get_absolute_url()), '>Create follow-up task</a>')
        self.assertFalse(Task.objects.exists())

    def test_followup_action_is_hidden_for_paused_sequences_and_unstaged_emails(self):
        record = self.draft(stage=Stage.TOUCH_1)
        self.assertNotContains(self.client.get(record.get_absolute_url()), '>Create follow-up task</a>')
        record = self.send(record)
        sequence = OutreachSequence.objects.get()
        set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status='responded', note='Replied')
        for page in (record.get_absolute_url(), sequence.get_absolute_url()):
            self.assertNotContains(self.client.get(page), '>Create follow-up task</a>')
        for stage in (Stage.OTHER, Stage.UNSPECIFIED):
            record = self.send(self.draft(stage=stage))
            self.assertNotContains(self.client.get(record.get_absolute_url()), '>Create follow-up task</a>')
        self.assertFalse(Task.objects.exists())

    def test_business_day_windows_skip_weekends_and_use_local_event_date(self):
        self.assertEqual(add_business_days(date(2026, 12, 4), 5), date(2026, 12, 11))
        sequence = self.sequence(occurred_at=datetime(2026, 12, 5, 2, tzinfo=dt_timezone.utc))  # Friday in New York
        proposed = suggestion(sequence)
        self.assertEqual(proposed['earliest'], date(2026, 12, 11))
        self.assertEqual(proposed['latest'], date(2026, 12, 15))
        self.assertEqual(proposed['due_date'], date(2026, 12, 14))
        self.activity(stage=Stage.TOUCH_2, occurred_at=datetime(2026, 12, 7, 16, tzinfo=dt_timezone.utc))
        sequence = OutreachSequence.objects.get()
        proposed = suggestion(sequence)
        self.assertEqual(proposed['earliest'], date(2026, 12, 16))
        self.assertEqual(proposed['latest'], date(2026, 12, 21))

    def test_followup_reuses_task_and_allows_date_assignee_notes_edits(self):
        sequence = self.sequence()
        task = self.follow_up(sequence, due_date='2027-01-14', description='My own follow-up notes.')
        self.assertEqual(task.due_date, date(2027, 1, 14))
        self.assertEqual(task.description, 'My own follow-up notes.')
        self.assertEqual(task.job, self.job)
        self.assertEqual(list(task.contacts.all()), [self.contact])
        self.assertFalse(task_outreach_paused(task))
        again = self.follow_up(sequence)
        self.assertEqual(again.pk, task.pk)
        self.assertEqual(Task.objects.count(), 1)
        response = self.client.get(reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'js/relationship-form.js')
        response = self.client.get(reverse('tasks:update', args=[task.pk]))
        self.assertTrue(response.context['form'].fields['contacts'].disabled)
        self.assertEqual(len(mail.outbox), 0)

    def test_followup_get_cancel_read_only_and_post_saves(self):
        sequence = self.sequence()
        url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2])
        self.assertContains(self.client.get(url), 'Suggested window')
        self.assertFalse(Task.objects.exists())
        self.assertFalse(OutreachFollowUp.objects.exists())
        response = self.client.post(url, dict(title='My warm follow-up', due_date='2027-01-01', reminder_mode='off'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Task.objects.count(), 1)
        self.client.post(url, dict(title='Double click', due_date='2027-01-01', reminder_mode='off'))
        self.assertEqual(Task.objects.count(), 1)

    def test_outcomes_pause_or_cancel_only_linked_unfinished_tasks_and_never_send(self):
        for status in ['responded', 'declined', 'closed', 'stopped', 'completed']:
            with self.subTest(status=status):
                sequence = self.sequence()
                task = self.follow_up(sequence)
                set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status=status, note='Manual Gmail reply')
                task = Task.objects.get(pk=task.pk)
                self.assertTrue(task_outreach_paused(task))
                ordinary = Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Ordinary manual task')
                self.assertFalse(task_outreach_paused(ordinary))
                self.assertEqual(task.status, Task.Status.PAUSED if status == 'responded' else Task.Status.CANCELLED)
                self.assertIsNone(task.completed_at)
                self.assertEqual(ordinary.status, Task.Status.OPEN)
                self.assertEqual(self.client.get(task.get_absolute_url()).status_code, 200)
                # Reset just this synthetic scope for the next outcome.
                OutreachSequence.objects.filter(pk=sequence.pk).delete()
                Task.objects.all().delete()
                Activity.objects.all().delete()
        self.assertEqual(len(mail.outbox), 0)

    def test_reopening_opportunity_does_not_restart_ended_sequence(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        self.job.status = 'closed'
        self.job.save()
        self.job.status = 'applied'
        self.job.save()
        self.assertEqual(OutreachSequence.objects.get(pk=sequence.pk).status, 'closed')
        self.assertTrue(task_outreach_paused(Task.objects.get(pk=task.pk)))

    def test_unknown_send_no_progress_then_acceptance_reconciliation_propagates_stage(self):
        record = self.draft(stage=Stage.TOUCH_1)
        from unittest.mock import Mock, patch
        backend = Mock()
        backend.send_messages.side_effect = TimeoutError()
        with patch('outbound_email.services.get_connection', return_value=backend):
            sent = self.send(record)
        self.assertEqual(sent.status, 'unknown')
        self.assertFalse(OutreachSequence.objects.exists())
        email_services.resolve_unknown(identifier=sent.pk, workspace=self.workspace, user=self.user,
            outcome='accepted', note='Provider support confirmed Message-ID acceptance.')
        self.assertEqual(OutreachSequence.objects.get().next_stage, Stage.TOUCH_2)
        backend.send_messages.assert_called_once()

    def test_reply_suppresses_existing_pending_notifications(self):
        sequence = self.sequence()
        task = self.follow_up(sequence, due_date=timezone.localdate().isoformat())
        preferences = NotificationPreferences.objects.create(user=self.user, email_enabled=True,
            email_address='owner@example.com', timezone='America/New_York', reminder_days=0)
        when = schedule(task, preferences)
        run_once(when - timedelta(minutes=1))
        self.assertTrue(Delivery.objects.filter(task=task, status='pending').exists())
        set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status='responded', note='Replied via Gmail')
        run_once(when)
        self.assertEqual(Delivery.objects.get(task=task).status, 'cancelled')
        self.assertEqual(len(mail.outbox), 0)

    def test_recorded_next_touch_completes_previous_task_and_offers_next_optional_task(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        self.activity(stage=Stage.TOUCH_2)
        self.assertTrue(task_outreach_paused(Task.objects.get(pk=task.pk)))
        sequence = OutreachSequence.objects.get()
        third = self.follow_up(sequence, stage=Stage.TOUCH_3)
        self.assertFalse(task_outreach_paused(third))
        self.activity(stage=Stage.TOUCH_3)
        sequence = OutreachSequence.objects.get()
        self.assertEqual(sequence.effective_status, 'completed')
        self.assertIsNone(suggestion(sequence))
        self.assertTrue(task_outreach_paused(Task.objects.get(pk=third.pk)))

    def test_three_unanswered_touches_end_sequence_even_when_stage_repeated(self):
        sequence = self.sequence()
        self.activity(stage=Stage.TOUCH_2)
        self.activity(stage=Stage.TOUCH_2)
        sequence = OutreachSequence.objects.get()
        self.assertEqual(sequence.effective_status, 'completed')

    def test_job_closure_suppresses_followup_and_does_not_affect_other_opportunity(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        self.activity(job=self.second_job)
        JobOpportunity.objects.filter(pk=self.job.pk).update(status='closed')
        self.assertTrue(task_outreach_paused(Task.objects.get(pk=task.pk)))
        self.assertEqual(OutreachSequence.objects.get(job=self.job).effective_status, 'closed')
        self.assertEqual(OutreachSequence.objects.get(job=self.second_job).effective_status, 'active')

    def test_paused_sequence_blocks_staged_send_but_allows_normal_correspondence(self):
        sequence = self.sequence()
        record = self.draft()
        set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status='responded', note='Replied')
        with self.assertRaises(ValidationError):
            self.send(record)
        sent = self.send(self.draft(stage=Stage.OTHER))
        self.assertEqual(sent.status, 'accepted')
        self.assertEqual(sent.activity.outreach_stage, Stage.OTHER)
        self.assertEqual(OutreachSequence.objects.get().status, 'responded')

    def test_paused_before_followup_post_rechecks_eligibility(self):
        sequence = self.sequence()
        proposed = suggestion(sequence)
        form = FollowUpForm(dict(title='Old suggestion', due_date=proposed['due_date'], reminder_mode='off'),
            sequence=sequence, workspace=self.workspace, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status='declined', note='No thanks')
        with self.assertRaises(ValidationError):
            create_follow_up(sequence_id=sequence.pk, workspace=self.workspace, user=self.user, stage=Stage.TOUCH_2, form=form)
        self.assertFalse(Task.objects.exists())

    def test_edit_or_delete_activity_updates_progress_without_rewriting_history(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        Activity.objects.update(outreach_stage='other')
        self.assertTrue(task_outreach_paused(Task.objects.get(pk=task.pk)))
        self.assertIsNone(OutreachSequence.objects.get().next_stage)
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())

    def test_preserves_correspondence_and_tasks_when_job_or_contact_deleted(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        self.job.delete()
        self.assertFalse(OutreachSequence.objects.exists())
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())
        self.assertTrue(Activity.objects.exists())
        task.refresh_from_db()
        self.assertEqual(task.reminder_mode, 'off')

    def test_authorization_csrf_and_no_get_writes(self):
        sequence = self.sequence()
        detail = sequence.get_absolute_url()
        status_url = reverse('outreach:status', args=[sequence.pk])
        follow_url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2])
        counts = (Task.objects.count(), Activity.objects.count(), OutreachSequence.objects.count())
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertIn('no-store', self.client.get(detail)['Cache-Control'])
        self.assertEqual(counts, (Task.objects.count(), Activity.objects.count(), OutreachSequence.objects.count()))
        self.assertEqual(self.client.get(status_url).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(status_url, {'status': 'responded'}).status_code, 403)
        self.assertEqual(csrf_client.post(follow_url, {'title': 'Private'}).status_code, 403)
        self.client.force_login(self.other)
        for url in [detail, follow_url]:
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(status_url, {'status': 'responded'}).status_code, 404)
        with self.assertRaises(PermissionDenied):
            set_status(identifier=sequence.pk, workspace=self.workspace, user=self.other, status='responded', note='')
        self.client.logout()
        self.assertEqual(self.client.get(detail).status_code, 302)

    def test_save_followup_action_uses_sequence_but_unstaged_keeps_manual_task_flow(self):
        data = dict(activity_type='linkedin_message', outreach_stage='touch_1', subject='Introduction',
                    occurred_at='2026-12-02T10:00', contacts=[self.contact.pk], job=self.job.pk, action='follow_up')
        response = self.client.post(reverse('activities:create'), data)
        self.assertRedirects(response, OutreachSequence.objects.get().get_absolute_url())
        data['outreach_stage'] = ''
        response = self.client.post(reverse('activities:create'), data)
        self.assertTrue(response.url.startswith(reverse('tasks:create')))

    def test_saved_touch_offers_sequence_as_primary_followup(self):
        response = self.client.post(reverse('activities:create'), dict(
            activity_type='linkedin_message', outreach_stage='touch_1', subject='Introduction',
            occurred_at='2026-12-02T10:00', contacts=[self.contact.pk], job=self.job.pk,
        ), follow=True)
        activity = Activity.objects.get()
        sequence = OutreachSequence.objects.get()
        self.assertContains(response,
            f'<a class="btn btn-primary" href="{sequence.get_absolute_url()}">Follow-up sequence</a>', html=True)
        self.assertContains(response,
            f'<a class="btn btn-outline-secondary" href="{reverse("tasks:create")}?activity={activity.pk}">Create separate follow-up</a>',
            html=True)
        sequence_response = self.client.get(sequence.get_absolute_url())
        follow_up_url = reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_2])
        self.assertContains(sequence_response, follow_up_url)
        task_response = self.client.get(follow_up_url)
        proposed = suggestion(sequence)
        self.assertEqual(task_response.context['form'].initial['due_date'], proposed['due_date'])
        self.assertEqual(task_response.context['form'].initial['description'], proposed['description'])
        self.assertFalse(Task.objects.exists())

    def test_saved_touch_two_offers_optional_third_sequence_followup(self):
        self.activity()
        activity = self.activity(stage=Stage.TOUCH_2)
        sequence = OutreachSequence.objects.get()
        self.assertContains(self.client.get(activity.get_absolute_url()),
            f'<a class="btn btn-primary" href="{sequence.get_absolute_url()}">Follow-up sequence</a>', html=True)
        response = self.client.get(sequence.get_absolute_url())
        self.assertContains(response, reverse('outreach:follow_up', args=[sequence.pk, Stage.TOUCH_3]))
        self.assertContains(response, 'Touch 3 is optional')

    def test_activity_with_multiple_contacts_offers_separate_sequence_links(self):
        unrelated = self.sequence(job=self.second_job)
        activity = self.activity(contacts=[self.contact, self.second])
        response = self.client.get(activity.get_absolute_url())
        for sequence in OutreachSequence.objects.filter(job=self.job):
            self.assertContains(response,
                f'<a class="btn btn-primary" href="{sequence.get_absolute_url()}">Follow-up sequence: {sequence.contact}</a>',
                html=True)
        self.assertNotContains(response, unrelated.get_absolute_url())

    def test_unstaged_activity_keeps_generic_followup(self):
        for stage in (Stage.UNSPECIFIED, Stage.OTHER):
            with self.subTest(stage=stage):
                activity = self.activity(stage=stage)
                self.assertContains(self.client.get(activity.get_absolute_url()),
                    f'<a class="btn btn-outline-primary" href="{reverse("tasks:create")}?activity={activity.pk}">Create follow-up</a>',
                    html=True)

    def test_ended_sequence_shows_view_action_without_suggesting_another_touch(self):
        for stage, status in ((Stage.TOUCH_1, 'responded'), (Stage.TOUCH_3, 'active')):
            with self.subTest(stage=stage, status=status):
                activity = self.activity(stage=stage)
                sequence = OutreachSequence.objects.get()
                sequence.status = status
                sequence.save()
                response = self.client.get(activity.get_absolute_url())
                self.assertContains(response,
                    f'<a class="btn btn-primary" href="{sequence.get_absolute_url()}">View outreach sequence</a>', html=True)
                self.assertNotContains(response, '>Follow-up sequence</a>')

    def test_activity_form_prioritizes_sequence_followup_for_outreach_stages(self):
        for stage in (Stage.TOUCH_1, Stage.TOUCH_2, Stage.TOUCH_3, Stage.OTHER, Stage.UNSPECIFIED):
            with self.subTest(stage=stage):
                activity = self.activity(stage=stage)
                response = self.client.get(reverse('activities:update', args=[activity.pk]))
                in_sequence = stage in (Stage.TOUCH_1, Stage.TOUCH_2, Stage.TOUCH_3)
                style = 'btn-primary' if in_sequence else 'btn-outline-primary'
                label = 'Save and Follow-up Sequence' if in_sequence else 'Save and Create Follow-Up'
                self.assertContains(response,
                    f'<button id="save-follow-up" class="btn {style}" name="action" value="follow_up">{label}</button>',
                    html=True)
        response = self.client.post(reverse('activities:create'), {'outreach_stage': 'touch_1'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['is_sequence_activity'])
        self.assertContains(response, 'Save and Follow-up Sequence')

    def test_job_status_cancels_or_pauses_only_unfinished_sequence_tasks(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        ordinary = Task.objects.create(workspace=self.workspace, job=self.job,
            assigned_to=self.user, title='Independent task')
        completed = Task.objects.create(workspace=self.workspace, job=self.job,
            assigned_to=self.user, title='Finished follow-up')
        completed.set_completed(True)
        completed_at = completed.completed_at
        OutreachFollowUp.objects.create(sequence=sequence, stage=Stage.TOUCH_3, task=completed)
        self.job.status = 'on_hold'
        self.job.save()
        task.refresh_from_db()
        sequence = OutreachSequence.objects.select_related('job').get(pk=sequence.pk)
        self.assertEqual(task.status, 'paused')
        self.assertIsNone(task.completed_at)
        self.assertIsNone(sequence.next_stage)
        self.assertTrue(task_outreach_paused(task))
        self.job.status = 'applied'
        self.job.save()
        task.refresh_from_db()
        self.assertEqual(task.status, 'paused')
        for status in ['closed']:
            with self.subTest(status=status):
                task.set_status('open')
                self.job.status = status
                self.job.save()
                task.refresh_from_db()
                self.assertEqual(task.status, 'cancelled')
                self.assertIsNone(task.completed_at)
        ordinary.refresh_from_db()
        completed.refresh_from_db()
        self.assertEqual(ordinary.status, 'open')
        self.assertEqual(completed.status, 'completed')
        self.assertEqual(completed.completed_at, completed_at)
        response = self.client.get('/')
        self.assertFalse(any(task in group for _, group in response.context['task_groups']))

    def test_existing_sequence_tasks_are_aligned_by_data_migration(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps
        from django.db import connection

        sequence = self.sequence()
        task = self.follow_up(sequence)
        # Existing data from before job-status task transitions were introduced.
        JobOpportunity.objects.filter(pk=self.job.pk).update(status='closed')
        migrate = import_module('tasks.migrations.0004_align_sequence_tasks_with_job_status').align_tasks
        migrate(apps, SimpleNamespace(connection=connection))
        task.refresh_from_db()
        self.assertEqual(task.status, 'cancelled')
        self.assertIsNone(task.completed_at)
        self.assertIsNone(schedule(task, None))
        JobOpportunity.objects.filter(pk=self.job.pk).update(status='on_hold')
        task.set_status('open')
        migrate(apps, SimpleNamespace(connection=connection))
        task.refresh_from_db()
        self.assertEqual(task.status, 'paused')
        self.assertIsNone(schedule(task, None))

    def test_stop_followups_requires_reason_and_explains_contact_job_scope(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        response = self.client.get(sequence.get_absolute_url())
        self.assertContains(response, 'Stop follow-ups to this person')
        self.assertContains(response, 'This affects only this contact and job')
        form = response.context['status_form']
        self.assertEqual(form.fields['status'].label, 'Reason')
        self.assertEqual(form.fields['status'].choices[0][0], '')
        self.assertIsNone(form['status'].value())
        url = reverse('outreach:status', args=[sequence.pk])
        response = self.client.post(url, {'status': '', 'note': 'No reason selected'}, follow=True)
        self.assertContains(response, 'Choose a reason')
        sequence.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(sequence.status, 'active')
        self.assertEqual(task.status, 'open')
        response = self.client.post(url, {'status': 'responded', 'note': 'They replied'}, follow=True)
        self.assertContains(response, 'Unfinished sequence tasks are paused')
        task.refresh_from_db()
        self.assertEqual(task.status, 'paused')

    def test_job_and_contact_panels_group_ended_sequences_with_prominent_status(self):
        ended = self.sequence()
        ongoing = self.sequence(job=self.second_job)
        self.job.status = 'closed'
        self.job.save()
        for record in (self.job, self.contact):
            with self.subTest(record=record):
                response = self.client.get(record.get_absolute_url())
                self.assertEqual([item.pk for item in response.context['ended_outreach_sequences']], [ended.pk])
                self.assertContains(response, 'Ended sequences (1)')
                self.assertContains(response, '<span class="badge text-bg-secondary">Follow-ups stopped</span>', html=True)
                self.assertContains(response, '<span class="badge fs-6 text-bg-secondary">Opportunity closed</span>', html=True)
                self.assertContains(response, ended.get_absolute_url())
        response = self.client.get(self.contact.get_absolute_url())
        self.assertEqual([item.pk for item in response.context['outreach_sequences']], [ongoing.pk])
        self.assertContains(response, '<span class="badge fs-6 text-bg-primary">Active</span>', html=True)
        response = self.client.get(self.job.get_absolute_url())
        self.assertContains(response, 'No ongoing outreach sequences.')

    def test_ended_sequence_detail_explains_closure_without_stop_form(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        for status in ('closed', 'declined', 'stopped', 'completed'):
            with self.subTest(status=status):
                set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user,
                           status=status, note='Saved outcome context')
                response = self.client.get(sequence.get_absolute_url())
                self.assertContains(response, 'follow-ups stopped</h2>')
                self.assertContains(response, 'This sequence has ended.')
                self.assertContains(response, 'Saved outcome context')
                self.assertContains(response, task.get_absolute_url())
                self.assertNotContains(response, 'Stop follow-ups to this person')
                self.assertNotContains(response, reverse('outreach:status', args=[sequence.pk]))
                self.assertNotContains(response, '>Create follow-up task</a>')
                self.assertNotContains(response, '>Record Touch')
        sequence.status = 'active'
        sequence.save()
        self.activity(stage=Stage.TOUCH_3)
        response = self.client.get(sequence.get_absolute_url())
        self.assertContains(response, 'Outreach completed — follow-ups stopped')

    def test_responded_and_on_hold_sequences_remain_visible_as_paused(self):
        sequence = self.sequence()
        for status, job_status, label in [
            ('responded', 'identified', 'Responded — cold outreach paused'),
            ('active', 'on_hold', 'Paused — opportunity on hold'),
        ]:
            with self.subTest(status=status):
                sequence.status = status
                sequence.save()
                self.job.status = job_status
                self.job.save()
                response = self.client.get(self.contact.get_absolute_url())
                self.assertEqual([item.pk for item in response.context['outreach_sequences']], [sequence.pk])
                self.assertFalse(response.context['ended_outreach_sequences'])
                self.assertContains(response, f'<span class="badge fs-6 text-bg-secondary">{label}</span>', html=True)
                detail = self.client.get(sequence.get_absolute_url())
                self.assertContains(detail, 'Stop follow-ups to this person')
                self.assertNotContains(detail, 'This sequence has ended.')

    def test_stop_followups_preserves_completed_cancelled_and_other_sequences(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        task.set_completed(True)
        completed_at = task.completed_at
        cancelled = Task.objects.create(workspace=self.workspace, assigned_to=self.user,
            title='Cancelled follow-up', status='cancelled')
        OutreachFollowUp.objects.create(sequence=sequence, stage=Stage.TOUCH_3, task=cancelled)
        self.activity(job=self.second_job)
        other = OutreachSequence.objects.get(job=self.second_job)
        other_task = self.follow_up(other)
        for status in ['responded', 'declined', 'closed', 'stopped', 'completed']:
            set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status=status, note='')
            task.refresh_from_db()
            cancelled.refresh_from_db()
            other_task.refresh_from_db()
            self.assertEqual(task.status, 'completed')
            self.assertEqual(task.completed_at, completed_at)
            self.assertEqual(cancelled.status, 'cancelled')
            self.assertEqual(other_task.status, 'open')
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'identified')

    def test_ending_outreach_cancels_previously_paused_task(self):
        sequence = self.sequence()
        task = self.follow_up(sequence)
        set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status='responded', note='')
        set_status(identifier=sequence.pk, workspace=self.workspace, user=self.user, status='stopped', note='')
        task.refresh_from_db()
        self.assertEqual(task.status, 'cancelled')
        self.assertIsNone(task.completed_at)

    def test_manual_record_touch_two_and_three_completes_matching_task_once(self):
        sequence = self.sequence()
        self.activity(job=self.second_job)
        other_task = self.follow_up(OutreachSequence.objects.get(job=self.second_job))
        ordinary = Task.objects.create(workspace=self.workspace, assigned_to=self.user,
            job=self.job, title='Independent task')
        for stage in (Stage.TOUCH_2, Stage.TOUCH_3):
            sequence = OutreachSequence.objects.get(pk=sequence.pk)
            task = self.follow_up(sequence, stage=stage)
            response = self.client.get(sequence.get_absolute_url())
            self.assertContains(response, f'Record Touch {stage[-1]}')
            response = self.client.get(reverse('activities:create'),
                {'contact': self.contact.pk, 'job': self.job.pk, 'outreach_stage': stage})
            self.assertEqual(response.context['form']['outreach_stage'].value(), stage)
            data = dict(activity_type='email', outreach_stage=stage, contacts=[self.contact.pk],
                job=self.job.pk, subject='Follow-up sent', occurred_at='2026-12-04T12:00', action='follow_up')
            response = self.client.post(reverse('activities:create'), data)
            self.assertRedirects(response, sequence.get_absolute_url())
            task.refresh_from_db()
            self.assertEqual(task.status, 'completed')
            self.assertIsNotNone(task.completed_at)
            completed_at = task.completed_at
            activity = Activity.objects.filter(outreach_stage=stage).get()
            ensure_sequences(activity)
            task.refresh_from_db()
            self.assertEqual(task.completed_at, completed_at)
            other_task.refresh_from_db()
            ordinary.refresh_from_db()
            self.assertEqual(other_task.status, 'open')
            self.assertEqual(ordinary.status, 'open')
        sequence = OutreachSequence.objects.get(pk=sequence.pk)
        self.assertEqual(sequence.effective_status, 'completed')
        self.assertNotContains(self.client.get(sequence.get_absolute_url()), '>Record Touch')

    def test_accepted_email_completes_touch_two_and_three_tasks(self):
        sequence = self.sequence()
        for stage in (Stage.TOUCH_2, Stage.TOUCH_3):
            sequence = OutreachSequence.objects.get(pk=sequence.pk)
            task = self.follow_up(sequence, stage=stage)
            response = self.client.get(reverse('outbound_email:compose', args=[self.contact.pk]),
                {'job': self.job.pk, 'outreach_stage': stage})
            self.assertEqual(response.context['form']['outreach_stage'].value(), stage)
            record = self.draft(stage=stage)
            task.refresh_from_db()
            self.assertEqual(task.status, 'open')
            record = self.send(record)
            self.assertEqual(record.status, 'accepted')
            task.refresh_from_db()
            self.assertEqual(task.status, 'completed')
            completed_at = task.completed_at
            email_services.reconcile_activity(record.pk, self.workspace)
            task.refresh_from_db()
            self.assertEqual(task.completed_at, completed_at)

    def test_contact_only_recording_preserves_cancelled_tasks_and_job_scope(self):
        sequence = self.sequence(job=None)
        cancelled = self.follow_up(sequence)
        cancelled.set_status('cancelled')
        job_sequence = self.sequence()
        job_task = self.follow_up(job_sequence)
        response = self.client.get(reverse('outbound_email:compose', args=[self.contact.pk]),
            {'job': '', 'outreach_stage': Stage.TOUCH_2})
        self.assertIsNone(response.context['form']['job'].value())
        self.activity(stage=Stage.TOUCH_2, job=None)
        cancelled.refresh_from_db()
        job_task.refresh_from_db()
        self.assertEqual(cancelled.status, 'cancelled')
        self.assertEqual(job_task.status, 'open')
        job_task.set_status('paused')
        self.activity(stage=Stage.OTHER)
        job_task.refresh_from_db()
        self.assertEqual(job_task.status, 'paused')
        self.activity(stage=Stage.TOUCH_2)
        job_task.refresh_from_db()
        self.assertEqual(job_task.status, 'completed')

    def test_failed_or_unknown_email_does_not_complete_followup_task(self):
        from outbound_email.models import OutboundEmail
        sequence = self.sequence()
        task = self.follow_up(sequence)
        record = self.draft()
        for status in ('failed', 'unknown'):
            OutboundEmail.objects.filter(pk=record.pk).update(status=status)
            email_services.reconcile_activity(record.pk, self.workspace)
            task.refresh_from_db()
            self.assertEqual(task.status, 'open')
            self.assertIsNone(task.completed_at)
