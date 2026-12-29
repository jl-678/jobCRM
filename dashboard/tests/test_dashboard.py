from datetime import datetime, timedelta, timezone as utc
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity as Job
from tasks.models import Task


class TodayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('dashboard-owner')
        cls.other = get_user_model().objects.create_user('dashboard-other')
        cls.ws = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.now = datetime(2026, 11, 23, 2, tzinfo=utc.utc)

    def setUp(self):
        self.client.force_login(self.user)
        self.clock = patch('django.utils.timezone.now', return_value=self.now)
        self.clock.start(); self.addCleanup(self.clock.stop)

    def task(self, title, **kwargs):
        return Task.objects.create(workspace=self.ws, assigned_to=self.user, title=title, **kwargs)

    def job(self, title, days=0, **kwargs):
        job = Job.objects.create(workspace=self.ws, title=title, **kwargs)
        Job.objects.filter(pk=job.pk).update(created_at=self.now-timedelta(days=days))
        job.refresh_from_db()
        return job

    def activity(self, job=None, days=0, **kwargs):
        return Activity.objects.create(workspace=self.ws, created_by=self.user, job=job, subject='Discussion', occurred_at=self.now-timedelta(days=days), **kwargs)

    @override_settings(TIME_ZONE='America/New_York')
    def test_local_task_groups_boundaries_and_metrics(self):
        today = timezone.localdate(self.now)
        overdue = self.task('Overdue', due_date=today-timedelta(days=1))
        due = self.task('Today', due_date=today)
        tomorrow = self.task('Tomorrow', due_date=today+timedelta(days=1))
        boundary = self.task('Seventh day', due_date=today+timedelta(days=7))
        distant = self.task('Later', due_date=today+timedelta(days=8))
        unscheduled = self.task('Unscheduled')
        completed = self.task('Done', due_date=today-timedelta(days=1))
        completed.set_completed(True)
        response = self.client.get('/')
        self.assertEqual(response.context['today'].isoformat(), '2026-11-22')
        self.assertEqual(response.context['overdue_count'], 1)
        self.assertEqual(response.context['due_today_count'], 1)
        groups = response.context['task_groups']
        self.assertEqual(groups[0][1], [overdue])
        self.assertEqual(groups[1][1], [due])
        self.assertEqual(groups[2][1], [tomorrow, boundary])
        self.assertNotContains(response, distant.get_absolute_url())
        self.assertContains(response, completed.get_absolute_url())
        self.assertNotContains(response, unscheduled.get_absolute_url())
        self.assertContains(response, '?view=overdue')
        self.assertContains(response, '?view=today')

    def test_inactivity_latest_activity_creation_fallback_and_active_statuses(self):
        old = self.job('Old', days=15)
        boundary = self.job('Boundary', days=14)
        recent = self.job('Recent', days=40)
        self.activity(recent, days=20); self.activity(recent, days=1)
        archived = [self.job(status, days=60, status=status) for status in ['closed', 'on_hold']]
        for status in ['applied', 'interviewing', 'offer']:
            self.job(status, days=1, status=status)
        response = self.client.get('/')
        jobs = {job.pk:job for job in response.context['active_jobs']}
        self.assertTrue(jobs[old.pk].is_inactive)
        self.assertFalse(jobs[boundary.pk].is_inactive)
        self.assertFalse(jobs[recent.pk].is_inactive)
        self.assertEqual(jobs[old.pk].last_relevant_at, self.now-timedelta(days=15))
        self.assertEqual(jobs[recent.pk].last_activity_at, self.now-timedelta(days=1))
        self.assertFalse(any(job.pk in jobs for job in archived))
        self.assertEqual(response.context['active_job_count'], 6)
        self.assertEqual(response.context['inactive_job_count'], 1)
        self.assertEqual(response.context['active_jobs'][0].pk, old.pk)

    @override_settings(JOB_INACTIVITY_DAYS=5)
    def test_configuration_and_shared_job_filter_and_detail_warning(self):
        old = self.job('Old', days=6)
        recent = self.job('New', days=4)
        response = self.client.get(reverse('jobs:list'), {'inactive':'1'})
        self.assertEqual(list(response.context['object_list']), [old])
        self.assertContains(self.client.get(old.get_absolute_url()), 'This opportunity may need attention')
        self.assertNotContains(self.client.get(recent.get_absolute_url()), 'This opportunity may need attention')
        self.assertEqual(self.client.get('/').context['inactive_job_count'], 1)

    def test_company_and_contact_only_activity_and_edits_do_not_reset_inactivity(self):
        company = Company.objects.create(workspace=self.ws, name='Acme')
        contact = Contact.objects.create(workspace=self.ws, first_name='Alice')
        job = self.job('Stalled', days=30, company=company)
        self.activity(company=company).contacts.add(contact)
        job.notes = 'Edited today'; job.save()
        for _ in range(2):
            self.client.get(job.get_absolute_url())
            self.assertEqual(self.client.get('/').context['inactive_job_count'], 1)

    def test_recent_activities_ten_distinct_and_next_open_task(self):
        job = self.job('Engineer')
        completed = self.task('Completed earlier', job=job, due_date=timezone.localdate()-timedelta(days=2))
        completed.set_completed(True)
        next_task = self.task('First open', job=job, due_date=timezone.localdate())
        self.task('Later', job=job, due_date=timezone.localdate()+timedelta(days=2))
        self.task('No date', job=job)
        for i in range(12): self.activity(job, days=i)
        response = self.client.get('/')
        recent = list(response.context['recent_activities'])
        self.assertEqual(len(recent), 10)
        self.assertEqual(len({activity.pk for activity in recent}), 10)
        self.assertEqual(recent[0].occurred_at, self.now)
        self.assertEqual(response.context['active_jobs'][0].next_task_id, next_task.pk)
        self.assertContains(response, next_task.get_absolute_url())

    def test_foreign_workspace_records_excluded_for_superusers_too(self):
        Job.objects.create(workspace=self.foreign, title='Private job')
        Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Private task', due_date=timezone.localdate()-timedelta(days=1))
        Activity.objects.create(workspace=self.foreign, created_by=self.other, subject='Private activity')
        for admin in [False, True]:
            self.user.is_superuser=admin; self.user.save()
            response = self.client.get('/', {'workspace': self.foreign.pk})
            self.assertNotContains(response, 'Private')
            self.assertEqual(response.context['active_job_count'], 0)
            self.assertEqual(response.context['overdue_count'], 0)
            self.assertFalse(list(response.context['recent_activities']))

    def test_dashboard_read_only_and_quick_completion_reopen(self):
        task = self.task('Due', due_date=timezone.localdate())
        self.job('Old', days=30)
        before = (list(Task.objects.values()), list(Job.objects.values()), list(Activity.objects.values()))
        self.client.get('/'); self.client.get('/')
        self.assertEqual(before, (list(Task.objects.values()), list(Job.objects.values()), list(Activity.objects.values())))
        response = self.client.post(reverse('tasks:complete', args=[task.pk]), {'next':'/'}, HTTP_HX_REQUEST='true', follow=True)
        self.assertEqual(response.context['due_today_count'], 0)
        self.assertContains(response, task.get_absolute_url())
        self.assertContains(response, 'Completed task')
        task.refresh_from_db(); self.assertIsNotNone(task.completed_at)
        self.client.post(reverse('tasks:reopen', args=[task.pk]))
        self.assertEqual(self.client.get('/').context['due_today_count'], 1)
        self.assertFalse(Activity.objects.exists())

    def test_query_count_does_not_grow_with_rows(self):
        job = self.job('One')
        self.activity(job)
        self.task('One task', job=job, due_date=timezone.localdate())
        with CaptureQueriesContext(connection) as small:
            self.client.get('/')
        for i in range(20):
            job = self.job(f'Job {i}')
            self.activity(job)
            self.task(f'Task {i}', job=job, due_date=timezone.localdate())
        with CaptureQueriesContext(connection) as large:
            self.client.get('/')
        self.assertEqual(len(large), len(small))
        self.assertLessEqual(len(large), 12)
