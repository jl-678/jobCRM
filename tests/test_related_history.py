from datetime import timedelta
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity
from tasks.models import Task


class RelatedHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('timeline-owner')
        cls.other = get_user_model().objects.create_user('timeline-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Timeline company')
        cls.contact = Contact.objects.create(workspace=cls.workspace, first_name='Timeline contact')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, company=cls.company, title='Timeline job')

    def setUp(self):
        self.client.force_login(self.user)

    def task(self, title, completed=True, **kwargs):
        task = Task.objects.create(workspace=self.workspace, assigned_to=self.user, title=title, **kwargs)
        if completed:
            task.set_completed(True)
        return task

    def activity(self, subject, **kwargs):
        return Activity.objects.create(workspace=self.workspace, created_by=self.user, subject=subject, **kwargs)

    def history_url(self, record):
        return reverse(f'{record._meta.app_label}:activity_history', args=[record.pk])

    def test_completed_tasks_and_activities_merge_on_all_detail_and_history_pages(self):
        activity = self.activity('Earlier discussion', job=self.job, occurred_at=timezone.now()-timedelta(days=1))
        activity.contacts.add(self.contact)
        completed = self.task('Finished follow-up', job=self.job, company=self.company)
        completed.contacts.add(self.contact)
        pending = self.task('Pending follow-up', completed=False, job=self.job, company=self.company)
        pending.contacts.add(self.contact)
        unrelated = self.task('Unrelated finished task')
        for record in [self.job, self.company, self.contact]:
            for url in [record.get_absolute_url(), self.history_url(record)]:
                with self.subTest(url=url):
                    response = self.client.get(url)
                    entries = response.context['history_entries']
                    self.assertEqual([entry.subject for entry in entries], [completed.title, activity.subject])
                    self.assertContains(response, completed.get_absolute_url())
                    self.assertContains(response, 'Completed task')
                    self.assertNotContains(response, unrelated.title)
                    self.assertLess(response.content.decode().index(completed.title), response.content.decode().index(activity.subject))
                    if url == record.get_absolute_url():
                        self.assertEqual(list(response.context['related_tasks']), [pending])
                        self.assertContains(response, f'href="{self.history_url(record)}"')
                        self.assertContains(response, 'View Full History')
                    else:
                        self.assertNotContains(response, pending.title)
                        self.assertContains(response, f'Back to {response.context["related_kind"]}')

    def test_company_history_includes_direct_and_job_links_but_contact_requires_explicit_link(self):
        direct = self.task('Company task', company=self.company)
        via_job = self.task('Job task', job=self.job)
        both = self.task('Both links', job=self.job, company=self.company)
        both.contacts.add(self.contact)
        company_activity = self.activity('Company discussion', company=self.company)
        job_activity = self.activity('Job discussion', job=self.job)
        company_response = self.client.get(self.history_url(self.company))
        self.assertCountEqual([entry.subject for entry in company_response.context['activities']],
                              [direct.title, via_job.title, both.title, company_activity.subject, job_activity.subject])
        contact_response = self.client.get(self.history_url(self.contact))
        self.assertEqual([entry.subject for entry in contact_response.context['activities']], [both.title])

    def test_full_history_preserves_task_notes_and_links_to_task_actions(self):
        notes = 'Finished work\n\n    1. Sent  follow-up.\n<script>unsafe()</script>'
        task = self.task('Completed <b>follow-up</b>', job=self.job, description=notes)
        for record in [self.job, self.company]:
            response = self.client.get(self.history_url(record))
            self.assertContains(response, escape(task.title))
            self.assertContains(response, escape(notes))
            self.assertNotContains(response, '<script>unsafe()</script>')
            self.assertContains(response, 'data-activity open')
            self.assertContains(response, task.get_absolute_url())
            self.assertContains(response, reverse('tasks:update', args=[task.pk]))
            self.assertNotContains(response, reverse('activities:update', args=[task.pk]))

    def test_completing_and_reopening_updates_timelines_without_creating_activities(self):
        task = self.task('Task lifecycle', completed=False, job=self.job)
        for completed in [True, False]:
            action = 'complete' if completed else 'reopen'
            self.client.post(reverse(f'tasks:{action}', args=[task.pk]))
            for url in ['/', self.job.get_absolute_url(), self.history_url(self.job)]:
                response = self.client.get(url)
                key = 'recent_activities' if url == '/' else 'history_entries'
                self.assertEqual(any(entry.subject == task.title for entry in response.context[key]), completed)
        self.assertFalse(Activity.objects.exists())

    def test_dashboard_merges_ten_latest_entries_by_completion_and_activity_dates(self):
        now = timezone.now()
        expected = []
        for index in range(12):
            when = now-timedelta(hours=index)
            if index % 2:
                task = self.task(f'Completed {index}', due_date=timezone.localdate()+timedelta(days=index))
                Task.objects.filter(pk=task.pk).update(completed_at=when)
                expected.append(task.title)
            else:
                expected.append(self.activity(f'Discussion {index}', occurred_at=when).subject)
        pending = self.task('Unscheduled open task', completed=False)
        response = self.client.get('/')
        self.assertEqual([entry.subject for entry in response.context['recent_activities']], expected[:10])
        self.assertNotContains(response, pending.title)
        for title in expected[10:]:
            self.assertNotContains(response, title)

    def test_foreign_completed_tasks_are_excluded_even_with_inconsistent_relationships(self):
        task = Task.objects.create(workspace=self.foreign, assigned_to=self.other, title='Foreign completed task',
                                   job=self.job, company=self.company, status='completed', completed_at=timezone.now())
        Task.contacts.through.objects.create(task=task, contact=self.contact)
        for admin in [False, True]:
            self.user.is_superuser = admin
            self.user.save()
            for url in ['/', self.job.get_absolute_url(), self.company.get_absolute_url(), self.contact.get_absolute_url(),
                        self.history_url(self.job), self.history_url(self.company), self.history_url(self.contact)]:
                self.assertNotContains(self.client.get(url, {'workspace': self.foreign.pk}), task.title)

    def test_company_and_contact_full_history_access_and_empty_states(self):
        for model, kwargs, record in [(Company, {'name': 'Private company'}, self.company),
                                      (Contact, {'first_name': 'Private contact'}, self.contact)]:
            foreign = model.objects.create(workspace=self.foreign, **kwargs)
            url = self.history_url(record)
            response = self.client.get(url)
            kind = response.context['related_kind']
            self.assertContains(response, f'No activities for this {kind} yet.')
            self.assertContains(response, f'?{kind}={record.pk}')
            self.assertEqual(self.client.post(url).status_code, 405)
            self.assertEqual(self.client.get(self.history_url(foreign)).status_code, 404)
            self.assertEqual(self.client.get(reverse(f'{record._meta.app_label}:activity_history', args=[uuid.uuid4()])).status_code, 404)
            self.client.logout()
            self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}')
            self.client.force_login(self.user)

    def test_company_and_contact_full_histories_include_all_entries_and_preserve_notes(self):
        notes = 'Discussion notes\n\n    Indented  details.'
        for index in range(30):
            activity = self.activity(f'Full history event {index:02d}', company=self.company, notes=notes)
            activity.contacts.add(self.contact)
        for record in [self.company, self.contact]:
            response = self.client.get(self.history_url(record))
            self.assertEqual(len(response.context['activities']), 30)
            self.assertContains(response, 'data-activity open', count=30)
            self.assertContains(response, escape(notes), count=30)
            self.assertContains(response, 'Expand All')
            self.assertContains(response, 'Collapse All')
