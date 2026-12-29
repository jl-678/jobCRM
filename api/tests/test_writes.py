import json
from datetime import datetime, timezone as dt_timezone
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from activities.models import Activity
from api.models import ApiToken, ApiWriteAudit, CRM_WRITE_SCOPE, EMAIL_DRAFTS_WRITE_SCOPE, READ_SCOPE
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobContact, JobOpportunity
from jobs.saved_models import SavedJob
from tasks.models import Task


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', TIME_ZONE='America/New_York')
class CRMWriteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('write-owner', is_superuser=True)
        cls.other = get_user_model().objects.create_user('write-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign_workspace = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='ExampleCo')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, company=cls.company,
            title='Marketing leader', interest='high', notes='Original notes')
        cls.contact = Contact.objects.create(workspace=cls.workspace, company=cls.company,
            first_name='Riley', last_name='Sample', email='riley@example.test',
            linkedin_url='https://www.linkedin.com/in/riley-example/')
        cls.foreign_company = Company.objects.create(workspace=cls.foreign_workspace, name='Private')
        cls.foreign_job = JobOpportunity.objects.create(workspace=cls.foreign_workspace, company=cls.foreign_company, title='Private')
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign_workspace, first_name='Private')
        _, cls.secret = ApiToken.issue(user=cls.user, name='MCP test', scopes=(READ_SCOPE, CRM_WRITE_SCOPE))
        _, cls.read_secret = ApiToken.issue(user=cls.user, name='Read test')
        _, cls.draft_secret = ApiToken.issue(user=cls.user, name='Draft test', scopes=(READ_SCOPE, EMAIL_DRAFTS_WRITE_SCOPE))

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True, HTTP_AUTHORIZATION='Bearer ' + self.secret,
            HTTP_X_CRM_SOURCE='mcp')

    def write(self, path, data, method='post'):
        return getattr(self.client, method)('/api/v1/' + path, json.dumps(data), content_type='application/json')

    def task(self, **extra):
        return Task.objects.create(workspace=self.workspace, assigned_to=self.user,
            job=self.job, title='Touch 1', task_type='hiring_team_outreach', **extra)

    def assert_full(self, resource, data):
        response = self.client.get(f'/api/v1/{resource}/{data["id"]}/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), data)
        self.assertIn('updated_at', data)

    def test_job_partial_update_notes_applied_date_and_validation(self):
        fixed = datetime(2026, 12, 15, 2, 30, tzinfo=dt_timezone.utc)
        with patch('django.utils.timezone.now', return_value=fixed):
            resp = self.write(f'jobs/{self.job.pk}/', {'interest': 'low', 'notes': 'Apply only', 'status': 'applied'}, 'patch')
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assert_full('jobs', data)
        self.assertEqual(data['interest'], 'low')
        self.assertNotEqual(data['updated_at'], self.job.updated_at.isoformat())
        self.assertEqual(data['notes'], 'Original notes\n[2026-12-14] Apply only')
        self.assertEqual(data['date_applied'], '2026-12-14')
        self.assertEqual(data['title'], self.job.title)
        resp = self.write(f'jobs/{self.job.pk}/', {'notes': 'New', 'notes_mode': 'replace', 'date_applied': None}, 'patch')
        self.assertEqual(resp.json()['notes'], 'New')
        self.assertIsNone(resp.json()['date_applied'])
        for status in ('on_hold', 'interviewing', 'identified'):
            self.assertEqual(self.write(f'jobs/{self.job.pk}/', {'status': status}, 'patch').status_code, 200)
        bad = self.write(f'jobs/{self.job.pk}/', {'status': 'oops'}, 'patch')
        self.assertEqual(bad.status_code, 400)
        self.assertNotIn('applied_working', str(bad.json()['error']['fields']['status']))
        for invalid in ({'title': 'New'}, {'company_id': str(self.company.pk)}, {'salary_min': 200, 'salary_max': 100}, {'currency': 'ZZZ'}, {'salary_min': True}, {'salary_min': 1.5}, {'job_url': 'bad'}, {'date_applied': '12/14/2026'}, {'notes': None}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.write(f'jobs/{self.job.pk}/', invalid, 'patch').status_code, 400)
        self.assertEqual(ApiWriteAudit.objects.first().source, 'mcp')

    def test_salary_validation_against_stored_value_and_null(self):
        self.job.salary_max = 100
        self.job.save()
        bad = self.write(f'jobs/{self.job.pk}/', {'salary_min': 200}, 'patch')
        self.assertEqual(bad.status_code, 400)
        good = self.write(f'jobs/{self.job.pk}/', {'salary_max': None, 'salary_min': 200}, 'patch')
        self.assertEqual(good.status_code, 200, good.content)
        self.assertIsNone(good.json()['salary_max'])
        self.assertEqual(good.json()['salary_min'], '200.00')

    def test_activity_completes_task_and_job_activity_dates(self):
        task = self.task()
        resp = self.write('activities/', {'activity_type': 'email', 'subject': 'Touch 1 to Riley',
            'notes': 'Actual sent message', 'occurred_at': '2026-12-14T10:00:00-05:00',
            'job_id': str(self.job.pk), 'contact_ids': [str(self.contact.pk)],
            'networking_type': 'hiring_team_outreach', 'outreach_stage': 'touch_1', 'completed_task_id': str(task.pk)})
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.json()
        self.assert_full('activities', data['activity'])
        self.assert_full('tasks', data['completed_task'])
        self.assertEqual(data['completed_task']['status'], 'completed')
        self.assertEqual(data['completed_task']['completed_at'], data['activity']['occurred_at'])
        self.assertEqual(data['activity']['company_id'], str(self.company.pk))
        job = self.client.get(f'/api/v1/jobs/{self.job.pk}/').json()
        self.assertEqual(job['last_activity_at'], data['activity']['occurred_at'])
        self.assertEqual(job['last_relevant_at'], data['activity']['occurred_at'])
        self.assertTrue(ApiWriteAudit.objects.filter(action='task.complete', source='mcp').exists())
        replay = self.write('activities/', {'activity_type': 'email', 'subject': 'Again',
            'job_id': str(self.job.pk), 'completed_task_id': str(task.pk)})
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(Activity.objects.count(), 1)

    def test_activity_rules_and_rollback(self):
        task = self.task()
        base = {'activity_type': 'note', 'subject': 'Follow-up', 'job_id': str(self.job.pk), 'completed_task_id': str(task.pk)}
        for changes in ({'outreach_stage': 'touch_1'}, {'outreach_stage': 'other'}, {'contact_ids': [str(self.foreign_contact.pk)]}, {'occurred_at': '2026-12-14T10:00:00'}, {'company_id': str(self.foreign_company.pk)}):
            response = self.write('activities/', {**base, **changes})
            self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.write('activities/', {'activity_type': 'email', 'subject': 'Floating'}).status_code, 400)
        # Validation after the conditional task claim must roll back completion and audit.
        company = Company.objects.create(workspace=self.workspace, name='Other')
        bad = self.write('activities/', {**base, 'company_id': str(company.pk)})
        self.assertEqual(bad.status_code, 400)
        task.refresh_from_db()
        self.assertEqual(task.status, 'open')
        self.assertIsNone(task.completed_at)
        self.assertFalse(Activity.objects.exists())
        self.assertFalse(ApiWriteAudit.objects.exists())
        task.set_status('cancelled')
        self.assertEqual(self.write('activities/', base).status_code, 409)

    def test_default_activity_time_matches_task_completion_exactly(self):
        task = self.task()
        response = self.write('activities/', {'activity_type': 'note', 'subject': 'Done',
            'job_id': str(self.job.pk), 'completed_task_id': str(task.pk)})
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertEqual(data['activity']['occurred_at'], data['completed_task']['completed_at'])

    def test_task_defaults_dates_briefing_and_transitions(self):
        resp = self.write('tasks/', {'title': 'Touch 2: Riley', 'task_type': 'hiring_team_outreach',
            'job_id': str(self.job.pk), 'due_date': '2026-12-14', 'contact_ids': [str(self.contact.pk)]})
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.json()
        self.assert_full('tasks', data)
        self.assertEqual(data['status'], 'open')
        self.assertEqual(data['priority'], 'medium')
        self.assertEqual(data['assigned_to_id'], str(self.user.pk))
        with patch('django.utils.timezone.now', return_value=datetime(2026, 12, 14, 17, tzinfo=dt_timezone.utc)):
            self.assertEqual(self.client.get('/api/v1/summary/').json()['counts']['due_today_tasks'], 1)
            self.assertEqual(self.client.get('/api/v1/tasks/', {'view': 'today'}).json()['results'][0]['id'], data['id'])
        path = f'tasks/{data["id"]}/'
        done = self.write(path, {'status': 'completed'}, 'patch').json()
        self.assertIsNotNone(done['completed_at'])
        opened = self.write(path, {'status': 'open', 'due_date': None, 'contact_ids': []}, 'patch').json()
        self.assertIsNone(opened['completed_at'])
        self.assertIsNone(opened['due_date'])
        self.assertEqual(opened['contact_ids'], [])
        for status in ('paused', 'cancelled'):
            self.assertEqual(self.write(path, {'status': status}, 'patch').json()['status'], status)
        plain = self.write('tasks/', {'title': 'Unscheduled', 'task_type': 'general_networking'}).json()
        self.assertEqual(plain['priority'], 'medium')
        self.assertIsNone(plain['due_date'])
        self.assertEqual(self.write('tasks/', {'title': 'Invalid assignee', 'task_type': 'general_networking', 'assigned_to_id': str(self.other.pk)}).status_code, 400)

    def test_contact_duplicates_atomic_job_link_and_link_upsert(self):
        base = {'first_name': 'New', 'last_name': 'Person', 'company_id': str(self.company.pk)}
        for extra in ({'linkedin_url': self.contact.linkedin_url.rstrip('/')}, {'email': self.contact.email.upper()}, {'first_name': 'riley', 'last_name': 'sample'}):
            resp = self.write('contacts/', {**base, **extra})
            self.assertEqual(resp.status_code, 409, resp.content)
            self.assertIn(str(self.contact.pk), str(resp.json()))
        self.assertEqual(Contact.objects.count(), 2)
        self.assertEqual(self.write('contacts/', {**base, 'job_id': str(self.job.pk)}).status_code, 400)
        self.assertEqual(self.write('contacts/', {**base, 'job_id': str(self.foreign_job.pk), 'job_role': 'recruiter'}).status_code, 400)
        created = self.write('contacts/', {**base, 'job_id': str(self.job.pk), 'job_role': 'recruiter'})
        self.assertEqual(created.status_code, 201, created.content)
        self.assert_full('contacts', created.json())
        self.assertTrue(JobContact.objects.filter(job=self.job, contact_id=created.json()['id'], role='recruiter').exists())
        agency = Company.objects.create(workspace=self.workspace, name='Agency')
        Contact.objects.filter(pk=self.contact.pk).update(company=agency)
        payload = {'job_id': str(self.job.pk), 'contact_id': str(self.contact.pk), 'role': 'recruiter', 'notes': 'Agency recruiter'}
        first = self.write('job-contacts/', payload)
        second = self.write('job-contacts/', {**payload, 'role': 'internal_contact'})
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()['id'], second.json()['id'])
        self.assert_full('job-contacts', second.json())
        self.assertEqual(JobContact.objects.filter(job=self.job, contact=self.contact).count(), 1)

    def test_exploring_only_no_new_fields_or_crm_records(self):
        payload = {'title': 'Chief Marketing Officer', 'company_name': 'New Company LLC',
            'job_url': 'https://example.test/careers/cmo', 'notes': 'Fit assessment',
            'job_description': 'Full posting', 'salary_min': 200000, 'salary_max': 250000,
            'location': 'Boston', 'remote_type': 'hybrid'}
        before = (Company.objects.count(), JobOpportunity.objects.count())
        for extra in ({'status': 'applied'}, {'status': 'identified'}, {'date_applied': '2026-12-14'}, {'company_id': str(self.company.pk)}):
            self.assertEqual(self.write('saved-jobs/', {**payload, **extra}).status_code, 400)
        resp = self.write('saved-jobs/', payload)
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.json()
        self.assert_full('saved-jobs', data)
        self.assertEqual(data['status'], 'exploring')
        self.assertEqual(data['company_name'], payload['company_name'])
        self.assertIn('Full posting', data['notes'])
        self.assertIn('USD', data['notes'])
        self.assertIn('200000', data['notes'])
        self.assertIn('Boston', data['notes'])
        self.assertEqual(before, (Company.objects.count(), JobOpportunity.objects.count()))
        self.assertEqual(SavedJob.objects.count(), 1)
        for duplicate_payload in (payload, {**payload, 'job_url': 'https://example.test/another'}):
            duplicate = self.write('saved-jobs/', duplicate_payload)
            self.assertEqual(duplicate.status_code, 409)
            self.assertIn(data['id'], str(duplicate.json()))
        self.job.job_url = 'https://example.test/existing'
        self.job.save()
        duplicate = self.write('saved-jobs/', {**payload, 'title': 'Different role', 'job_url': self.job.job_url})
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn(str(self.job.pk), str(duplicate.json()))

    def test_every_write_requires_scope_and_workspace_isolation(self):
        task = self.task()
        calls = [('jobs/' + str(self.job.pk) + '/', {'interest': 'low'}, 'patch'),
            ('tasks/' + str(task.pk) + '/', {'status': 'paused'}, 'patch'),
            ('activities/', {'activity_type': 'note', 'subject': 'Hello', 'job_id': str(self.job.pk)}, 'post'),
            ('tasks/', {'title': 'Follow up', 'task_type': 'job_follow_up'}, 'post'),
            ('contacts/', {'first_name': 'A', 'last_name': 'B', 'company_id': str(self.company.pk)}, 'post'),
            ('job-contacts/', {'job_id': str(self.job.pk), 'contact_id': str(self.contact.pk), 'role': 'recruiter'}, 'post'),
            ('saved-jobs/', {'title': 'A', 'company_name': 'B', 'job_url': 'https://example.test/job'}, 'post')]
        for secret in (self.read_secret, self.draft_secret):
            self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + secret
            for path, data, method in calls:
                self.assertEqual(self.write(path, data, method).status_code, 403)
        self.assertFalse(ApiWriteAudit.objects.exists())
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + self.secret
        for identifier in (self.foreign_job.pk, uuid4()):
            self.assertEqual(self.write(f'jobs/{identifier}/', {'interest': 'low'}, 'patch').status_code, 404)
        for data in ({'job_id': str(self.foreign_job.pk)}, {'contact_ids': [str(self.foreign_contact.pk)]}, {'job_id': 'invalid'}):
            response = self.write('tasks/', {'title': 'Private', 'task_type': 'job_follow_up', **data})
            self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.client.delete(f'/api/v1/jobs/{self.job.pk}/').status_code, 405)
        self.assertEqual(self.client.post('/api/v1/jobs/', '{}', content_type='application/json').status_code, 405)
        self.assertEqual(self.client.patch(f'/api/v1/saved-jobs/{uuid4()}/', '{}', content_type='application/json').status_code, 405)

    def test_company_search_regression(self):
        response = self.client.get('/api/v1/jobs/', {'q': 'ExampleCo'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([job['id'] for job in response.json()['results']], [str(self.job.pk)])
        self.assertEqual(self.client.get('/api/v1/jobs/', {'q': 'exampleco leader'}).json()['count'], 1)

    def test_four_independent_job_fields_and_stale_client_errors(self):
        path = f'jobs/{self.job.pk}/'
        for status in JobOpportunity.Status.values:
            response = self.write(path, {'status': status, 'interest': 'medium',
                'outreach_plan': 'full_sequence', 'networking_status': 'cold'}, 'patch')
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['networking_status'], 'cold')
            self.assertEqual(response.json()['interest'], 'medium')
            self.assertEqual(response.json()['outreach_plan'], 'full_sequence')
        for payload, word in [({'priority': 'high'}, 'interest'),
                              ({'status': 'networking'}, 'identified'),
                              ({'status': 'applied_working'}, 'full_sequence'),
                              ({'status': 'rejected'}, 'closed'),
                              ({'status': 'withdrawn'}, 'closed')]:
            response = self.write(path, payload, 'patch')
            self.assertEqual(response.status_code, 400)
            self.assertIn(word, str(response.json()['error']['fields']))
        response = self.client.get('/api/v1/jobs/', {'interest': 'medium', 'outreach_plan': 'full_sequence', 'ordering': '-interest'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertNotIn('priority', response.json()['results'][0])
        for query, expected in [({'priority': 'high'}, 'interest'), ({'ordering': '-priority'}, 'interest'),
                                ({'status': 'applied_working'}, 'full_sequence'),
                                ({'status': 'rejected'}, 'closed'), ({'status': 'withdrawn'}, 'closed')]:
            response = self.client.get('/api/v1/jobs/', query)
            self.assertEqual(response.status_code, 400)
            self.assertIn(expected, str(response.json()))
        counts = self.client.get('/api/v1/summary/').json()['counts']
        self.assertEqual(counts['jobs_by_interest']['medium'], 1)
        self.assertEqual(counts['jobs_by_outreach_plan']['full_sequence'], 1)
        self.assertEqual(counts['jobs_by_networking_status']['cold'], 1)

    def test_activity_cleanup_keeps_tasks_and_job_fields_manual(self):
        JobContact.objects.create(job=self.job, contact=self.contact, role='recruiter')
        task = self.task()
        result = self.write('activities/', {'activity_type': 'email', 'subject': 'Reply',
            'direction': 'inbound', 'job_id': str(self.job.pk), 'contact_ids': [str(self.contact.pk)]})
        self.assertEqual(result.status_code, 201, result.content)
        activity = result.json()['activity']
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'not_assessed')
        self.assertEqual(self.job.notes, 'Original notes')
        path = f'activities/{activity["id"]}/'
        changed = self.write(path, {'subject': 'Corrected reply', 'direction': 'unknown', 'notes': 'Corrected text'}, 'patch')
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assert_full('activities', changed.json())
        self.assertEqual(changed.json()['notes'], 'Corrected text')
        self.assertEqual(changed.json()['direction'], 'unknown')
        task.refresh_from_db()
        self.assertEqual(task.status, 'open')
        for direction, count in [('inbound', 0), ('unknown', 1), ('outbound', 0)]:
            response = self.client.get('/api/v1/activities/', {'direction': direction})
            self.assertEqual(response.json()['count'], count)
        for payload in ({'completed_task_id': str(task.pk)}, {'created_by': str(self.user.pk)},
                        {'contact_ids': [str(self.foreign_contact.pk)]}, {'job_id': str(self.foreign_job.pk)},
                        {'occurred_at': '2026-12-14T10:00:00'}, {'direction': 'bad'}):
            self.assertEqual(self.write(path, payload, 'patch').status_code, 400)
        self.assertTrue(ApiWriteAudit.objects.filter(action='activity.update').exists())
        self.assertEqual(self.write(path, {'job_id': None, 'company_id': None, 'contact_ids': []}, 'patch').status_code, 400)
        self.assertEqual(self.write(path, {'job_id': None, 'company_id': None}, 'patch').status_code, 200)
        self.assertEqual(self.write(path, {'contact_ids': []}, 'patch').status_code, 400)

    def test_activity_update_permission_and_completion_are_preserved(self):
        task = self.task()
        response = self.write('activities/', {'activity_type': 'email', 'subject': 'Sent',
            'job_id': str(self.job.pk), 'completed_task_id': str(task.pk)})
        activity = response.json()['activity']
        self.assertEqual(activity['direction'], 'outbound')
        task.refresh_from_db()
        before = (task.status, task.completed_at, task.updated_at)
        path = f'activities/{activity["id"]}/'
        self.assertEqual(self.write(path, {'direction': 'inbound', 'occurred_at': '2026-12-12T10:00:00-05:00'}, 'patch').status_code, 200)
        task.refresh_from_db()
        self.assertEqual((task.status, task.completed_at, task.updated_at), before)
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + self.read_secret
        self.assertEqual(self.write(path, {'notes': 'Unauthorized'}, 'patch').status_code, 403)
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + self.secret
        private = Activity.objects.create(workspace=self.foreign_workspace, job=self.foreign_job, created_by=self.other, subject='Private')
        self.assertEqual(self.write(f'activities/{private.pk}/', {'notes': 'Unauthorized'}, 'patch').status_code, 404)
