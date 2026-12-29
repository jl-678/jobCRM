import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity as Job
from activities.models import Activity
from tasks.models import Task
from activities.forms import ActivityForm, ActivityCreateForm
from tasks.forms import TaskForm


class EngagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('engagementowner')
        cls.other = get_user_model().objects.create_user('engagementother')
        cls.ws = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.ws, name='Acme')
        cls.other_company = Company.objects.create(workspace=cls.foreign, name='Private')
        cls.job = Job.objects.create(workspace=cls.ws, title='Engineer', company=cls.company)
        cls.other_job = Job.objects.create(workspace=cls.foreign, title='Private job')
        cls.contact = Contact.objects.create(workspace=cls.ws, first_name='Alice')
        cls.second = Contact.objects.create(workspace=cls.ws, first_name='Bob')
        cls.other_contact = Contact.objects.create(workspace=cls.foreign, first_name='Private')

    def setUp(self):
        self.client.force_login(self.user)

    def activity_data(self, **extra):
        return dict(activity_type='meeting', occurred_at='2026-11-22T12:30', subject='Discussion', **extra)

    def create_activity(self, **extra):
        return Activity.objects.create(workspace=self.ws, created_by=self.user, subject='Conversation', **extra)

    def create_task(self, **extra):
        return Task.objects.create(workspace=self.ws, assigned_to=self.user, title='Follow up', **extra)

    def test_activity_task_choices_include_company_context_and_follow_job(self):
        direct = self.create_task(company=self.company)
        via_job = self.create_task(job=self.job)
        unrelated = self.create_task()
        completed = self.create_task(company=self.company)
        completed.set_completed(True)
        foreign = Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Private task')
        response = self.client.get(reverse('activities:create'), {'company': self.company.pk})
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual(set(form.fields['completed_task'].queryset), {direct, via_job, unrelated})
        html = str(form['completed_task'])
        self.assertIn(f'data-company="{self.company.pk}"', html)
        for task in (direct, via_job):
            self.assertRegex(html, rf'value="{task.pk}"[^>]*data-company="{self.company.pk}"')
        self.assertNotIn(str(completed.pk), html)
        self.assertNotIn(str(foreign.pk), html)
        fields = list(form.fields)
        self.assertLess(fields.index('company'), fields.index('job'))
        self.assertEqual(fields.index('completed_task'), fields.index('job') + 1)

    def test_log_activity_from_task_and_carry_networking_to_next_task(self):
        task = self.create_task(task_type=Task.Type.HIRING_TEAM_OUTREACH, company=self.company, job=self.job)
        task.contacts.add(self.contact)
        response = self.client.get(reverse('activities:create'), {'task': task.pk})
        form = response.context['form']
        self.assertEqual(form['completed_task'].value(), task.pk)
        self.assertEqual(form['networking_type'].value(), task.task_type)
        self.assertEqual(form.initial['contacts'], [self.contact.pk])
        self.assertEqual(form.initial['job'], self.job.pk)
        self.assertEqual(form.initial['subject'], task.title)
        self.assertContains(response, 'Cold outreach stage')
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.OPEN)
        response = self.client.post(reverse('activities:create'), self.activity_data(
            completed_task=task.pk, company=self.company.pk, job=self.job.pk,
            contacts=[self.contact.pk], action='follow_up'))
        activity = Activity.objects.get()
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.COMPLETED)
        self.assertIsNotNone(task.completed_at)
        self.assertEqual(activity.completed_task, task)
        self.assertEqual(activity.networking_type, Task.Type.HIRING_TEAM_OUTREACH)
        self.assertEqual(task.completion_activity, activity)
        self.assertRedirects(response, reverse('tasks:create') + f'?activity={activity.pk}')
        response = self.client.get(response.url)
        self.assertEqual(response.context['form']['task_type'].value(), task.task_type)
        response = self.client.post(reverse('tasks:create') + f'?activity={activity.pk}', {'title': 'Next call'})
        self.assertEqual(Task.objects.get(title='Next call').task_type, task.task_type)
        self.assertContains(self.client.get(task.get_absolute_url()), activity.get_absolute_url())
        self.assertContains(self.client.get(activity.get_absolute_url()), task.get_absolute_url())

    def test_activity_task_completion_is_idempotent_and_networking_can_be_overridden(self):
        task = self.create_task(task_type=Task.Type.JOB_NETWORKING)
        token = str(uuid.uuid4())
        data = self.activity_data(completed_task=task.pk, submission_token=token,
                                  networking_type=Task.Type.GENERAL_NETWORKING)
        for _ in range(2):
            response = self.client.post(reverse('activities:create') + f'?task={task.pk}', data)
            self.assertEqual(response.status_code, 302)
        self.assertEqual(Activity.objects.count(), 1)
        activity = Activity.objects.get()
        self.assertEqual(activity.networking_type, Task.Type.GENERAL_NETWORKING)
        task.refresh_from_db()
        self.assertEqual(task.task_type, Task.Type.JOB_NETWORKING)
        completed_at = task.completed_at
        response = self.client.post(reverse('activities:create'), {**data, 'submission_token': str(uuid.uuid4())})
        self.assertIn('completed_task', response.context['form'].errors)
        self.assertEqual(Activity.objects.count(), 1)
        task.refresh_from_db()
        self.assertEqual(task.completed_at, completed_at)

    def test_invalid_activity_and_failed_save_leave_task_open(self):
        task = self.create_task()
        response = self.client.post(reverse('activities:create'), self.activity_data(
            completed_task=task.pk, networking_type='invalid'))
        self.assertIn('networking_type', response.context['form'].errors)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.OPEN)
        with patch('outreach.services.ensure_sequences', side_effect=RuntimeError('save failed')):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('activities:create'), self.activity_data(completed_task=task.pk))
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.OPEN)
        self.assertIsNone(task.completed_at)
        self.assertFalse(Activity.objects.exists())

    def test_activity_cannot_complete_foreign_or_unavailable_task(self):
        foreign_task = Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Private')
        cancelled = self.create_task()
        cancelled.set_status(Task.Status.CANCELLED)
        for task in (foreign_task, cancelled):
            self.assertEqual(self.client.get(reverse('activities:create'), {'task': task.pk}).status_code, 404)
            response = self.client.post(reverse('activities:create'), self.activity_data(completed_task=task.pk))
            self.assertIn('completed_task', response.context['form'].errors)
        self.assertFalse(Activity.objects.exists())
        activity = Activity(workspace=self.ws, created_by=self.user, completed_task=foreign_task)
        with self.assertRaises(ValidationError):
            activity.clean()

    def test_task_closed_while_logging_activity_is_not_completed_again(self):
        task = self.create_task()
        original = ActivityCreateForm.is_valid

        def cancel_while_validating(form):
            valid = original(form)
            if valid:
                task.set_status(Task.Status.CANCELLED)
            return valid

        with patch.object(ActivityCreateForm, 'is_valid', cancel_while_validating):
            response = self.client.post(reverse('activities:create'), self.activity_data(completed_task=task.pk))
        self.assertIn('completed_task', response.context['form'].errors)
        self.assertFalse(Activity.objects.exists())
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.CANCELLED)

    def test_activity_edit_keeps_completion_link_and_delete_preserves_task_status(self):
        task = self.create_task()
        self.client.post(reverse('activities:create'), self.activity_data(completed_task=task.pk))
        activity = Activity.objects.get()
        other_task = self.create_task()
        self.client.post(reverse('activities:update', args=[activity.pk]), self.activity_data(
            completed_task=other_task.pk, networking_type=Task.Type.JOB_FOLLOW_UP))
        activity.refresh_from_db()
        self.assertEqual(activity.completed_task, task)
        self.assertEqual(activity.networking_type, Task.Type.JOB_FOLLOW_UP)
        other_task.refresh_from_db()
        self.assertEqual(other_task.status, Task.Status.OPEN)
        self.client.post(reverse('activities:delete', args=[activity.pk]))
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.COMPLETED)

    def test_activity_networking_defaults_filter_and_task_deletion(self):
        self.client.post(reverse('activities:create'), self.activity_data())
        self.assertEqual(Activity.objects.get().networking_type, Task.Type.GENERAL_NETWORKING)
        task = self.create_task(task_type=Task.Type.JOB_NETWORKING)
        self.client.post(reverse('activities:create'), self.activity_data(completed_task=task.pk))
        response = self.client.get(reverse('activities:list'), {'networking_type': Task.Type.JOB_NETWORKING})
        self.assertEqual(response.context['paginator'].count, 1)
        activity = response.context['object_list'][0]
        task.delete()
        activity.refresh_from_db()
        self.assertIsNone(activity.completed_task_id)
        self.assertEqual(activity.networking_type, Task.Type.JOB_NETWORKING)

    def test_task_types_create_edit_and_validate(self):
        response = self.client.get(reverse('tasks:create'))
        self.assertEqual(response.context['form']['task_type'].value(), Task.Type.GENERAL_NETWORKING)
        self.assertEqual(self.create_task().task_type, Task.Type.GENERAL_NETWORKING)
        for value, label in Task.Type.choices:
            with self.subTest(task_type=value):
                response = self.client.post(reverse('tasks:create'), {'title': label, 'task_type': value})
                task = Task.objects.get(title=label)
                self.assertRedirects(response, task.get_absolute_url())
                self.assertEqual(task.task_type, value)
                self.assertContains(self.client.get(task.get_absolute_url()), label)
                edit_url = reverse('tasks:update', args=[task.pk])
                self.assertEqual(self.client.get(edit_url).context['form']['task_type'].value(), value)
                # Older or partial submissions must preserve the saved type.
                self.assertEqual(self.client.post(edit_url, {'title': label}).status_code, 302)
                task.refresh_from_db()
                self.assertEqual(task.task_type, value)
        task = Task.objects.get(title='General networking')
        self.client.post(reverse('tasks:update', args=[task.pk]), {'title': task.title, 'task_type': Task.Type.JOB_FOLLOW_UP})
        task.refresh_from_db()
        self.assertEqual(task.task_type, Task.Type.JOB_FOLLOW_UP)
        response = self.client.post(reverse('tasks:create'), {'title': 'Invalid type', 'task_type': 'other'})
        self.assertIn('task_type', response.context['form'].errors)
        self.assertFalse(Task.objects.filter(title='Invalid type').exists())

    def test_task_type_filter_is_remembered_and_reset(self):
        general = self.create_task()
        networking = self.create_task(task_type=Task.Type.JOB_NETWORKING)
        self.create_task(task_type=Task.Type.JOB_FOLLOW_UP)
        Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Private', task_type=Task.Type.JOB_NETWORKING)
        url = reverse('tasks:list')
        response = self.client.get(url, {'task_type': Task.Type.JOB_NETWORKING})
        self.assertEqual(list(response.context['object_list']), [networking])
        self.assertContains(response, 'Job/company networking')
        response = self.client.get(url, follow=True)
        self.assertEqual(list(response.context['object_list']), [networking])
        response = self.client.get(url, {'reset': '1'}, follow=True)
        self.assertEqual(response.context['paginator'].count, 3)
        self.assertIn(general, response.context['object_list'])

    def test_activity_crud_without_associations(self):
        self.assertEqual(self.client.get(reverse('activities:create')).status_code, 200)
        response = self.client.post(reverse('activities:create'), self.activity_data(workspace=self.foreign.pk, created_by=self.other.pk))
        self.assertEqual(response.status_code, 302)
        activity = Activity.objects.get()
        self.assertEqual(activity.workspace, self.ws)
        self.assertEqual(activity.created_by, self.user)
        self.assertIsNone(activity.job)
        self.assertIsNone(activity.company)
        self.assertFalse(activity.contacts.exists())
        self.assertEqual(Task.objects.count(), 0)
        self.assertContains(self.client.get(activity.get_absolute_url()), 'Discussion')
        url = reverse('activities:update', args=[activity.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, self.activity_data(notes='Edited')).status_code, 302)
        activity.refresh_from_db()
        self.assertEqual(activity.notes, 'Edited')
        url = reverse('activities:delete', args=[activity.pk])
        self.assertContains(self.client.get(url), 'Confirm delete')
        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(Activity.objects.exists())

    def test_text_activity_can_be_logged_edited_and_filtered(self):
        existing = self.create_activity(activity_type='other')
        response = self.client.get(reverse('activities:create'))
        self.assertContains(response, '<option value="text">Text</option>', html=True)
        data = {**self.activity_data(), 'activity_type': 'text', 'subject': ''}
        response = self.client.post(reverse('activities:create'), data)
        activity = Activity.objects.get(activity_type='text')
        self.assertRedirects(response, activity.get_absolute_url())
        self.assertEqual(activity.subject, 'Text')
        self.assertEqual(activity.get_activity_type_display(), 'Text')
        response = self.client.post(reverse('activities:update', args=[activity.pk]),
                                    {**data, 'notes': 'Text message follow-up'})
        self.assertRedirects(response, activity.get_absolute_url())
        activity.refresh_from_db()
        self.assertEqual(activity.notes, 'Text message follow-up')
        response = self.client.get(reverse('activities:list'), {'activity_type': 'text'})
        self.assertEqual(list(response.context['object_list']), [activity])
        existing.refresh_from_db()
        self.assertEqual(existing.activity_type, 'other')

    def test_activity_subject_is_optional_on_create_and_edit(self):
        response = self.client.get(reverse('activities:create'))
        self.assertFalse(response.context['form'].fields['subject'].required)
        data = self.activity_data()
        del data['subject']
        response = self.client.post(reverse('activities:create'), data)
        activity = Activity.objects.get()
        self.assertRedirects(response, activity.get_absolute_url())
        self.assertEqual(activity.subject, 'Meeting')
        follow_up = self.client.get(reverse('tasks:create'), {'activity': activity.pk})
        self.assertEqual(follow_up.context['form'].initial['title'], 'Follow up: Meeting')

        url = reverse('activities:update', args=[activity.pk])
        self.assertFalse(self.client.get(url).context['form'].fields['subject'].required)
        for subject in ['', '   ']:
            with self.subTest(subject=subject):
                response = self.client.post(url, {**data, 'subject': subject, 'activity_type': 'phone_call'})
                self.assertRedirects(response, activity.get_absolute_url())
                activity.refresh_from_db()
                self.assertEqual(activity.subject, 'Phone Call')

    def test_task_crud_minimal_and_company_only(self):
        response = self.client.post(reverse('tasks:create'), {'title': 'Call company', 'company': self.company.pk, 'workspace': self.foreign.pk})
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get()
        self.assertEqual(task.workspace, self.ws)
        self.assertEqual(task.assigned_to, self.user)
        self.assertEqual(task.company, self.company)
        self.assertEqual(task.status, 'open')
        self.assertEqual(task.priority, 'medium')
        self.assertIsNone(task.due_date)
        self.assertContains(self.client.get(task.get_absolute_url()), 'Call company')
        url = reverse('tasks:update', args=[task.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'title': 'Updated', 'priority': 'high', 'due_date': '2026-12-01'}).status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.title, 'Updated')
        url = reverse('tasks:delete', args=[task.pk])
        self.assertContains(self.client.get(url), 'Confirm delete')
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(Task.objects.exists())

    def test_multiple_contacts_and_company_job_combinations(self):
        for app, data in [('activities', self.activity_data()), ('tasks', {'title': 'Follow up'})]:
            for associations in [{}, {'company': self.company.pk}, {'job': self.job.pk}, {'company': self.company.pk, 'job': self.job.pk, 'contacts': [self.contact.pk, self.second.pk]}]:
                response = self.client.post(reverse(app + ':create'), {**data, **associations})
                self.assertEqual(response.status_code, 302)
            model = Activity if app == 'activities' else Task
            self.assertEqual(model.objects.count(), 4)
            record = model.objects.get(company=self.company, job=self.job)
            self.assertEqual(set(record.contacts.all()), {self.contact, self.second})
        self.assertEqual(self.contact.activities.count(), 1)
        self.assertEqual(self.contact.tasks.count(), 1)

    def test_company_job_mismatch_and_companyless_job(self):
        company = Company.objects.create(workspace=self.ws, name='Different')
        no_company = Job.objects.create(workspace=self.ws, title='Independent')
        for form_type, data in [(ActivityForm, self.activity_data()), (TaskForm, {'title': 'Action'})]:
            for job, co in [(self.job, company), (no_company, self.company)]:
                form = form_type({**data, 'company': co.pk, 'job': job.pk}, workspace=self.ws, user=self.user)
                self.assertFalse(form.is_valid())
                self.assertIn('company', form.errors)
            form = form_type({**data, 'job': no_company.pk}, workspace=self.ws, user=self.user)
            self.assertTrue(form.is_valid(), form.errors)

    def test_related_record_prepopulation_and_foreign_ids(self):
        for app in ['activities', 'tasks']:
            url = reverse(app + ':create')
            for field, obj in [('company', self.company), ('job', self.job), ('contact', self.contact)]:
                response = self.client.get(url, {field: obj.pk})
                self.assertEqual(response.status_code, 200)
                initial = response.context['form'].initial
                self.assertEqual(initial['contacts' if field == 'contact' else field], [obj.pk] if field == 'contact' else obj.pk)
                if field == 'job': self.assertEqual(initial['company'], self.company.pk)
                if field in ['contact', 'company']: self.assertNotIn('job', initial)
            for field, obj in [('company', self.other_company), ('job', self.other_job), ('contact', self.other_contact)]:
                self.assertEqual(self.client.get(url, {field: obj.pk}).status_code, 404)
            self.assertEqual(self.client.get(url, {'company': 'invalid'}).status_code, 404)

    def test_histories_and_no_company_duplicates(self):
        direct = self.create_activity(company=self.company)
        job_only = self.create_activity(job=self.job)
        both = self.create_activity(company=self.company, job=self.job)
        contact_only = self.create_activity()
        both.contacts.add(self.contact, self.second)
        contact_only.contacts.add(self.contact)
        task = self.create_task(company=self.company)
        response = self.client.get(self.company.get_absolute_url())
        self.assertEqual(set(response.context['related_activities']), {direct, job_only, both})
        self.assertEqual(len(response.context['related_activities']), 3)
        self.assertContains(response, task.get_absolute_url())
        self.assertEqual(set(self.client.get(self.job.get_absolute_url()).context['related_activities']), {job_only, both})
        self.assertEqual(set(self.client.get(self.contact.get_absolute_url()).context['related_activities']), {both, contact_only})
        for obj, kind in [(self.company, 'company'), (self.contact, 'contact'), (self.job, 'job')]:
            response = self.client.get(obj.get_absolute_url())
            self.assertContains(response, reverse('activities:create') + f'?{kind}={obj.pk}')
            self.assertContains(response, reverse('tasks:create') + f'?{kind}={obj.pk}')

    def test_delete_related_records_preserves_history_and_tasks(self):
        activity = self.create_activity(company=self.company, job=self.job, notes='Historical notes')
        task = self.create_task(company=self.company, job=self.job)
        activity.contacts.add(self.contact)
        task.contacts.add(self.contact)
        self.contact.delete(); self.company.delete(); self.job.delete()
        for record in [activity, task]:
            record.refresh_from_db()
            self.assertIsNone(record.company)
            self.assertIsNone(record.job)
            self.assertFalse(record.contacts.exists())
        self.assertEqual(activity.notes, 'Historical notes')

    def test_completion_reopen_idempotent_and_no_activity(self):
        task = self.create_task()
        url = reverse('tasks:complete', args=[task.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 302)
        task.refresh_from_db()
        completed = task.completed_at
        self.assertEqual(task.status, 'completed')
        self.assertIsNotNone(completed.utcoffset())
        self.client.post(url)
        task.refresh_from_db()
        self.assertEqual(task.completed_at, completed)
        self.assertEqual(Activity.objects.count(), 0)
        self.assertNotIn(task, self.client.get(reverse('tasks:list')).context['object_list'])
        self.assertIn(task, self.client.get(reverse('tasks:list'), {'view': 'completed'}).context['object_list'])
        self.client.post(reverse('tasks:reopen', args=[task.pk]))
        task.refresh_from_db()
        self.assertEqual(task.status, 'open')
        self.assertIsNone(task.completed_at)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Task.objects.filter(pk=task.pk).update(status='completed')

    @override_settings(TIME_ZONE='America/New_York')
    def test_local_due_date_categories(self):
        # UTC is already tomorrow, while New York is still November 22.
        now = datetime(2026, 11, 23, 2, tzinfo=dt_timezone.utc)
        tasks = [self.create_task(due_date=value) for value in [datetime(2026,11,21).date(), datetime(2026,11,22).date(), datetime(2026,11,23).date(), None]]
        with patch('django.utils.timezone.now', return_value=now):
            for category, task in zip(['overdue', 'today', 'upcoming', 'unscheduled'], tasks):
                response = self.client.get(reverse('tasks:list'), {'view': category})
                self.assertEqual(list(response.context['object_list']), [task])

    def test_follow_up_flow_and_cancellation(self):
        response = self.client.post(reverse('activities:create'), self.activity_data(company=self.company.pk, job=self.job.pk, contacts=[self.contact.pk,self.second.pk], action='follow_up'))
        activity = Activity.objects.get()
        self.assertEqual(response.url, reverse('tasks:create') + f'?activity={activity.pk}')
        self.assertFalse(Task.objects.exists())
        initial = self.client.get(response.url).context['form'].initial
        self.assertEqual(initial['company'], self.company.pk)
        self.assertEqual(initial['job'], self.job.pk)
        self.assertEqual(set(initial['contacts']), {self.contact.pk,self.second.pk})
        self.assertIn(activity.subject, initial['title'])
        self.client.get(reverse('tasks:list'))  # Cancel: no write.
        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())
        self.assertFalse(Task.objects.exists())
        data = {**initial, 'due_date': '2026-12-01', 'priority': 'high'}
        self.assertEqual(self.client.post(response.url, data).status_code, 302)
        self.assertEqual(Task.objects.get().contacts.count(), 2)

    def test_cross_workspace_crud_and_all_related_choices(self):
        foreign_activity = Activity.objects.create(workspace=self.foreign, created_by=self.other, subject='Private')
        foreign_task = Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Private')
        for admin in [False, True]:
            self.user.is_superuser = admin; self.user.save()
            for app, obj in [('activities', foreign_activity), ('tasks', foreign_task)]:
                for action in ['detail','update','delete'] + (['complete','reopen'] if app == 'tasks' else []):
                    response = self.client.post(reverse(app+':'+action, args=[obj.pk]))
                    self.assertEqual(response.status_code, 405 if action == 'detail' else 404)
                self.assertNotContains(self.client.get(reverse(app+':list')), 'Private')
        for app, data in [('activities',self.activity_data()),('tasks',{'title':'Forged'})]:
            for field, obj in [('company',self.other_company),('job',self.other_job),('contacts',self.other_contact)] + ([('assigned_to',self.other)] if app=='tasks' else []):
                value = [obj.pk] if field == 'contacts' else obj.pk
                response = self.client.post(reverse(app+':create'), {**data, field:value})
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['form'].errors)
        self.assertEqual(self.client.get(reverse('tasks:create'), {'activity': foreign_activity.pk}).status_code, 404)

    def test_search_sort_filters_pagination(self):
        for i in range(30):
            Activity.objects.create(workspace=self.ws, created_by=self.user, subject=f'Page {i:02}', company=self.company, activity_type='meeting')
            Task.objects.create(workspace=self.ws, assigned_to=self.user, title=f'Page {i:02}', priority='high')
        for app, params in [('activities', {'q':'Page','company':self.company.pk,'activity_type':'meeting','sort':'subject'}), ('tasks',{'q':'Page','priority':'high','sort':'title'})]:
            response = self.client.get(reverse(app+':list'), params)
            self.assertEqual(len(response.context['object_list']),25)
            self.assertEqual(response.context['paginator'].count,30)
            self.assertContains(response,'page=2')
            self.assertContains(response,'q=Page')
            self.assertEqual(len(self.client.get(reverse(app+':list'),{**params,'page':2}).context['object_list']),5)
            for bad in [{'contact':'invalid'},{'company':self.other_company.pk},{'date_from':'bad'}]:
                self.assertEqual(self.client.get(reverse(app+':list'),bad).context['paginator'].count,0)
            self.assertEqual(self.client.get(reverse(app+':list'),{'sort':'invalid'}).status_code,200)
        self.assertEqual(self.client.get(reverse('activities:list'),{'activity_type':'email'}).context['paginator'].count,0)
        self.assertEqual(self.client.get(reverse('tasks:list'),{'priority':'low'}).context['paginator'].count,0)

    def test_dates_and_all_relationship_filters(self):
        activity = self.create_activity(company=self.company, job=self.job)
        task = self.create_task(company=self.company, job=self.job)
        activity.contacts.add(self.contact);task.contacts.add(self.contact)
        for app, obj in [('activities',activity),('tasks',task)]:
            for field, parent in [('company',self.company),('job',self.job),('contact',self.contact)]:
                self.assertEqual(list(self.client.get(reverse(app+':list'),{field:parent.pk}).context['object_list']),[obj])
        tomorrow = (timezone.localdate()+timedelta(days=1)).isoformat()
        self.assertEqual(self.client.get(reverse('activities:list'),{'date_from':tomorrow}).context['paginator'].count,0)

    def test_no_open_redirect(self):
        task=self.create_task()
        response=self.client.post(reverse('tasks:complete',args=[task.pk]),{'next':'https://evil.example/'})
        self.assertEqual(response.url,task.get_absolute_url())

    def test_login_csrf_and_deletion_requires_post(self):
        activity=self.create_activity();task=self.create_task()
        secure=Client(enforce_csrf_checks=True);secure.force_login(self.user)
        for app,obj in [('activities',activity),('tasks',task)]:
            for action in ['update','delete'] + (['complete','reopen'] if app=='tasks' else []):
                url=reverse(app+':'+action,args=[obj.pk])
                self.assertEqual(secure.post(url).status_code,403)
                self.assertEqual(self.client.delete(url).status_code,405)
            self.assertEqual(secure.post(reverse(app+':create')).status_code,403)
        self.client.logout()
        for app,obj in [('activities',activity),('tasks',task)]:
            for url in [reverse(app+':list'),reverse(app+':create'),obj.get_absolute_url()]:
                self.assertEqual(self.client.get(url).status_code,302)

    def test_application_date_status_consent_and_timezone(self):
        data=self.activity_data(job=self.job.pk)
        data.update(activity_type='application_submitted',occurred_at='2026-11-22T23:30')
        with timezone.override('America/New_York'):
            self.assertEqual(self.client.post(reverse('activities:create'),data).status_code,302)
        self.job.refresh_from_db()
        self.assertIsNone(self.job.date_applied)
        self.assertEqual(self.job.status,'identified')
        activity=Activity.objects.get()
        data.update(populate_date_applied='on', mark_job_applied='on')
        with timezone.override('America/New_York'):
            self.assertEqual(self.client.post(reverse('activities:update',args=[activity.pk]),data).status_code,302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.date_applied.isoformat(),'2026-11-22')
        self.assertEqual(self.job.status,'applied')
        data['occurred_at']='2026-12-10T12:00'
        self.client.post(reverse('activities:update',args=[activity.pk]),data)
        self.job.refresh_from_db()
        self.assertEqual(self.job.date_applied.isoformat(),'2026-11-22')

    def test_application_duplicate_confirmation_and_create_idempotency(self):
        token=str(uuid.uuid4())
        data=self.activity_data(job=self.job.pk,submission_token=token)
        data['activity_type']='application_submitted'
        url=reverse('activities:create')
        self.assertEqual(self.client.post(url,data).status_code,302)
        self.assertEqual(self.client.post(url,data).status_code,302)
        self.assertEqual(Activity.objects.count(),1)
        data['submission_token']=str(uuid.uuid4())
        self.assertEqual(self.client.post(url,data).status_code,200)
        self.assertEqual(Activity.objects.count(),1)
        data['confirm_additional_submission']='on'
        self.assertEqual(self.client.post(url,data).status_code,302)
        self.assertEqual(Activity.objects.count(),2)
        response=self.client.get(reverse('activities:create'),{'job':self.job.pk,'application':'1'})
        self.assertEqual(response.context['form'].initial['activity_type'],'application_submitted')

    def test_applied_job_prompt_does_not_create_activity(self):
        url=reverse('jobs:status',args=[self.job.pk])
        for status in ['applied']:
            response=self.client.post(url,{'status':status,'interest':'medium','record_application':'on'})
            self.assertEqual(response.url,reverse('activities:create')+f'?job={self.job.pk}&application=1')
            self.assertFalse(Activity.objects.exists())
            self.job.refresh_from_db()
            self.assertIsNone(self.job.date_applied)
            response=self.client.post(url,{'status':status,'interest':'medium'})
            self.assertEqual(response.url,self.job.get_absolute_url())

    def test_task_create_token_is_idempotent_and_invalid_fields(self):
        token=str(uuid.uuid4())
        for i in range(2):
            self.assertEqual(self.client.post(reverse('tasks:create'),{'title':'Task','submission_token':token}).status_code,302)
        self.assertEqual(Task.objects.count(),1)
        for app,data in [('tasks',{'title':'Bad','due_date':'invalid'}),('activities',self.activity_data())]:
            if app=='activities':data['occurred_at']='invalid'
            response=self.client.post(reverse(app+':create'),data)
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.context['form'].errors)

    def test_htmx_quick_completion_refreshes_scoped_content_and_keeps_filters(self):
        task = self.create_task()
        target = reverse('tasks:list') + '?view=open&q=Follow'
        response = self.client.post(reverse('tasks:complete', args=[task.pk]), {'next': target}, HTTP_HX_REQUEST='true', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="main-content"')
        self.assertEqual(response.context['paginator'].count, 0)
        response = self.client.post(reverse('tasks:reopen', args=[task.pk]), {'next': task.get_absolute_url()}, HTTP_HX_REQUEST='true', follow=True)
        self.assertContains(response, 'hx-post=')
        task.refresh_from_db()
        self.assertEqual(task.status, 'open')
        self.assertIsNone(task.completed_at)

    def test_model_validation_and_task_assignment_in_shared_workspace(self):
        activity = self.create_activity(company=self.other_company)
        with self.assertRaises(ValidationError): activity.full_clean()
        task = self.create_task()
        task.assigned_to = self.other
        with self.assertRaises(ValidationError): task.full_clean()
        membership = self.other.memberships.get()
        membership.workspace = self.ws; membership.save()
        response = self.client.post(reverse('tasks:create'), {'title': 'Shared', 'assigned_to': self.other.pk})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Task.objects.get(title='Shared').assigned_to, self.other)

    def test_contact_calculations_and_completed_tasks_exclusion(self):
        first = self.create_activity(occurred_at=timezone.now()-timedelta(days=2))
        latest = self.create_activity()
        first.contacts.add(self.contact); latest.contacts.add(self.contact)
        task = self.create_task(); task.contacts.add(self.contact)
        response = self.client.get(reverse('contacts:list'), {'sort': '-last_interaction'})
        row = next(record for record in response.context['object_list'] if record.pk == self.contact.pk)
        self.assertEqual(row.last_interaction, latest.occurred_at)
        self.assertEqual(row.open_task_count, 1)
        task.set_completed(True)
        response = self.client.get(self.contact.get_absolute_url())
        self.assertEqual(list(response.context['related_tasks']), [])

    def test_application_save_and_date_change_roll_back_together(self):
        with patch('django.db.models.query.QuerySet.update', side_effect=RuntimeError('simulated write failure')):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('activities:create'), {
                    **self.activity_data(job=self.job.pk, populate_date_applied='on'),
                    'activity_type': 'application_submitted',
                })
        self.assertFalse(Activity.objects.exists())
        self.job.refresh_from_db()
        self.assertIsNone(self.job.date_applied)

    def test_cancel_pause_edit_status_and_completion_timestamps(self):
        task = self.create_task(due_date=timezone.localdate() - timedelta(days=1))
        for status in ['cancelled', 'paused', 'completed', 'open']:
            response = self.client.post(reverse('tasks:update', args=[task.pk]),
                {'title': task.title, 'status': status, 'due_date': task.due_date.isoformat()})
            self.assertEqual(response.status_code, 302)
            task.refresh_from_db()
            self.assertEqual(task.status, status)
            self.assertEqual(task.completed_at is not None, status == 'completed')
            task.full_clean()
            tasks = self.client.get(reverse('tasks:list'), {'view': 'overdue'}).context['object_list']
            self.assertEqual(task in tasks, status == 'open')
            tasks = self.client.get(reverse('tasks:list'), {'view': status}).context['object_list']
            self.assertIn(task, tasks)
        self.assertEqual(self.client.get(reverse('tasks:cancel', args=[task.pk])).status_code, 405)
        self.client.post(reverse('tasks:cancel', args=[task.pk]))
        task.refresh_from_db()
        self.assertEqual(task.status, 'cancelled')
        self.assertIsNone(task.completed_at)
        self.assertFalse(Activity.objects.exists())
        foreign = Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Private')
        self.assertEqual(self.client.post(reverse('tasks:cancel', args=[foreign.pk])).status_code, 404)

    def test_stale_task_edit_preserves_concurrent_status_change(self):
        task = self.create_task()
        form = self.client.get(reverse('tasks:update', args=[task.pk])).context['form']
        original = form.initial['original_status']
        task.set_completed(True)
        completed_at = task.completed_at
        response = self.client.post(reverse('tasks:update', args=[task.pk]),
            {'title': 'Edited after completion', 'status': 'open', 'original_status': original})
        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.status, 'completed')
        self.assertEqual(task.completed_at, completed_at)
        self.assertEqual(task.title, 'Edited after completion')
