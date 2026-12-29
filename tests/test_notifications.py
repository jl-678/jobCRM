from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from unittest.mock import patch
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from contacts.models import Contact
from notifications.channels import DeliveryError, send
from notifications.models import Delivery, NotificationPreferences
from notifications.service import run_once, schedule
from tasks.forms import TaskForm
from tasks.models import Task


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', APP_BASE_URL='https://crm.example.com')
class NotificationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('reminder-owner')
        self.workspace = self.user.memberships.get().workspace
        self.preferences = NotificationPreferences.objects.create(
            user=self.user, email_enabled=True, email_address='owner@example.com', timezone='America/New_York')
        self.now = datetime(2026, 11, 29, 14, tzinfo=dt_timezone.utc)
        self.task = Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Call Acme', due_date=date(2026, 11, 30))

    def test_default_schedule_timezone_and_dst(self):
        self.assertEqual(schedule(self.task, self.preferences), self.now)
        self.task.due_date = date(2026, 7, 10)
        self.assertEqual(schedule(self.task, self.preferences).hour, 13)
        self.task.due_date = date(2026, 3, 9)
        self.preferences.reminder_time = time(2, 30)
        self.assertEqual(schedule(self.task, self.preferences).astimezone(ZoneInfo('America/New_York')).hour, 3)

    def test_email_sent_once_with_link(self):
        run_once(self.now)
        run_once(self.now + timedelta(minutes=1))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('https://crm.example.com' + self.task.get_absolute_url(), mail.outbox[0].body)
        self.assertEqual(Delivery.objects.get().status, 'sent')

    @override_settings(PUSHOVER_APP_TOKEN='test-token')
    @patch('notifications.channels.urlopen')
    def test_contact_names_in_email_and_pushover_reminders(self, opener):
        import io

        self.preferences.pushover_enabled = True
        self.preferences.pushover_user_key = 'test-key'
        self.preferences.save()
        opener.side_effect = lambda *args, **kwargs: io.StringIO('{"status":1}')
        jane = Contact.objects.create(workspace=self.workspace, first_name='Jane', last_name='Smith')
        alex = Contact.objects.create(workspace=self.workspace, first_name='Alex')
        self.task.contacts.add(jane)
        multiple = Task.objects.create(
            workspace=self.workspace, assigned_to=self.user, title='Follow up with team', due_date=self.task.due_date)
        multiple.contacts.add(jane, alex)
        Task.objects.create(
            workspace=self.workspace, assigned_to=self.user, title='Review notes', due_date=self.task.due_date)

        run_once(self.now)

        expected = {
            self.task.title: 'Contacts: Jane Smith',
            multiple.title: 'Contacts: Alex, Jane Smith',
            'Review notes': 'Contacts: None',
        }
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(opener.call_count, 3)
        for email in mail.outbox:
            self.assertIn(expected[email.body.splitlines()[0]], email.body.splitlines())
        for call in opener.call_args_list:
            payload = parse_qs(call.args[0].data.decode())
            message = payload['message'][0]
            self.assertIn(expected[message.splitlines()[0]], message.splitlines())
        self.assertEqual(Delivery.objects.filter(status='sent').count(), 6)

    def test_reschedule_cancel_and_reassignment(self):
        run_once(self.now - timedelta(days=2))
        self.task.due_date += timedelta(days=1)
        self.task.save()
        run_once(self.now - timedelta(days=1))
        self.assertEqual(Delivery.objects.filter(status='cancelled').count(), 1)
        self.assertEqual(Delivery.objects.filter(status='pending').count(), 1)
        self.task.set_completed(True)
        run_once(self.now)
        self.assertFalse(Delivery.objects.filter(status='pending').exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_assignee_change_and_membership_revoke_cancel(self):
        run_once(self.now - timedelta(days=1))
        other = get_user_model().objects.create_user('new-owner')
        # Match normal membership constraints: move the new user into this workspace.
        other.memberships.update(workspace=self.workspace)
        NotificationPreferences.objects.create(user=other, email_enabled=True, email_address='other@example.com', timezone='America/New_York')
        self.task.assigned_to = other
        self.task.save()
        run_once(self.now)
        self.assertEqual(mail.outbox[0].to, ['other@example.com'])
        self.assertEqual(Delivery.objects.get(recipient=self.user).status, 'cancelled')

    def test_no_due_date_off_and_inactive(self):
        for changes in [{'due_date': None}, {'reminder_mode': 'off'}]:
            Task.objects.filter(pk=self.task.pk).update(**changes)
            run_once(self.now)
        self.assertFalse(Delivery.objects.exists())
        Task.objects.filter(pk=self.task.pk).update(due_date=date(2026, 11, 30), reminder_mode='default')
        self.user.is_active = False
        self.user.save()
        run_once(self.now)
        self.assertFalse(Delivery.objects.exists())

    def test_custom_and_absolute(self):
        self.task.reminder_mode = 'custom'
        self.task.reminder_days = 0
        self.assertEqual(schedule(self.task, self.preferences), self.now + timedelta(days=1))
        self.task.reminder_mode = 'at'
        self.task.reminder_at = self.now
        self.task.due_date = None
        self.assertEqual(schedule(self.task, self.preferences), self.now)

    def test_missed_and_catch_up(self):
        run_once(self.now + timedelta(days=2))
        self.assertEqual(Delivery.objects.get().status, 'missed')
        self.assertEqual(len(mail.outbox), 0)

    @patch('notifications.service.send')
    def test_channels_retry_independently(self, sender):
        self.preferences.pushover_enabled = True
        self.preferences.save()
        def deliver(channel, *args):
            if channel == 'email':
                raise DeliveryError('Temporary outage', retryable=True)
        sender.side_effect = deliver
        run_once(self.now)
        self.assertEqual(Delivery.objects.get(channel='pushover').status, 'sent')
        self.assertEqual(Delivery.objects.get(channel='email').status, 'pending')
        run_once(self.now + timedelta(minutes=1))
        self.assertEqual(sender.call_count, 2)
        run_once(self.now + timedelta(minutes=2))
        self.assertEqual(sender.call_count, 3)
        sender.side_effect = DeliveryError('Invalid credentials')
        run_once(self.now + timedelta(minutes=6))
        self.assertEqual(Delivery.objects.get(channel='email').status, 'failed')

    def test_crash_lease_recovered(self):
        run_once(self.now - timedelta(days=1))
        Delivery.objects.update(status='sending', next_attempt_at=self.now + timedelta(minutes=5))
        run_once(self.now)
        self.assertEqual(len(mail.outbox), 0)
        run_once(self.now + timedelta(minutes=5))
        self.assertEqual(len(mail.outbox), 1)

    def test_account_preferences_validation_test_send_and_scope(self):
        self.client.force_login(self.user)
        run_once(self.now)
        self.assertContains(self.client.get(reverse('accounts:detail')), 'Call Acme')
        data = dict(email_enabled='on', email_address='owner@example.com', timezone='America/New_York', reminder_days=1, reminder_time='09:00', action='test_email')
        self.assertEqual(self.client.post(reverse('accounts:detail'), data).status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        data['timezone'] = 'Invalid/Timezone'
        self.assertContains(self.client.post(reverse('accounts:detail'), data), 'Enter a valid timezone')
        other = get_user_model().objects.create_user('private-owner')
        self.client.force_login(other)
        self.assertNotContains(self.client.get(reverse('accounts:detail')), 'Call Acme')

    def test_task_form_requires_custom_inputs(self):
        for mode, field in [('custom', 'due_date'), ('at', 'reminder_at')]:
            form = TaskForm(data={'title': 'Test', 'reminder_mode': mode}, user=self.user, workspace=self.workspace)
            self.assertFalse(form.is_valid())
            self.assertIn(field, form.errors)

    @override_settings(PUSHOVER_APP_TOKEN='test-token')
    @patch('notifications.channels.urlopen')
    def test_pushover_request_and_permanent_failure(self, opener):
        import io
        from urllib.error import HTTPError
        self.preferences.pushover_enabled = True
        self.preferences.pushover_user_key = 'test-key'
        opener.return_value.__enter__.return_value = io.StringIO('{"status":1}')
        send('pushover', self.preferences, 'Task', 'Due tomorrow', self.task.get_absolute_url())
        self.assertIn(b'priority=0', opener.call_args.args[0].data)
        self.assertEqual(opener.call_args.kwargs['timeout'], 15)
        opener.side_effect = HTTPError('https://api.pushover.net', 400, 'Bad request', {}, None)
        with self.assertRaises(DeliveryError) as caught:
            send('pushover', self.preferences, 'Task', 'Message')
        self.assertFalse(caught.exception.retryable)


class NotificationUpgradeTests(TransactionTestCase):
    def test_existing_tasks_are_opted_out_but_new_tasks_use_defaults(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            # Keep the historical account model and database schema aligned.
            targets = [('tasks', '0001_initial'), ('accounts', '0001_initial')]
            executor.migrate(targets)
            apps = executor.loader.project_state(targets).apps
            user = apps.get_model('accounts', 'User').objects.create(username='legacy-owner')
            workspace = apps.get_model('core', 'Workspace').objects.create(name='Legacy')
            task = apps.get_model('tasks', 'Task').objects.create(workspace=workspace, assigned_to=user, title='Legacy task')
            executor = MigrationExecutor(connection)
            executor.migrate(latest)
            self.assertEqual(Task.objects.get(pk=task.pk).reminder_mode, 'off')
            self.assertEqual(Task(workspace_id=workspace.pk, assigned_to_id=user.pk).reminder_mode, 'default')
        finally:
            MigrationExecutor(connection).migrate(latest)
