import hashlib
import io
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities.models import Activity
from api.models import ApiToken
from api.resources import RESOURCES, fields_for
from api.schema import build_schema
from companies.models import Company
from contacts.models import Contact
from core.models import WorkspaceMembership
from jobs.models import JobContact, JobDocument, JobOpportunity
from outreach.models import OutreachSequence
from tasks.models import Task


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class ApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('api-owner', password='test-only-password', is_superuser=True)
        cls.other = get_user_model().objects.create_user('api-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign_workspace = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Example', notes='Company private notes')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, company=cls.company, title='Engineer', salary_min='100000.00', notes='Job private notes')
        cls.contact = Contact.objects.create(workspace=cls.workspace, company=cls.company, first_name='Alice', email='alice@example.test', notes='Contact private notes')
        cls.link = JobContact.objects.create(job=cls.job, contact=cls.contact, role='referral', notes='Referrer context')
        cls.activity = Activity.objects.create(workspace=cls.workspace, job=cls.job, created_by=cls.user, subject='Interview', notes='Full\nprivate history', activity_type='interview')
        cls.activity.contacts.add(cls.contact)
        cls.task = Task.objects.create(workspace=cls.workspace, job=cls.job, assigned_to=cls.user, title='Follow up', description='Private task detail', due_date=timezone.localdate())
        cls.task.contacts.add(cls.contact)
        cls.document = JobDocument.objects.create(workspace=cls.workspace, job=cls.job, uploaded_by=cls.user, file='private-do-not-read.pdf', original_filename='resume.pdf')
        cls.foreign_company = Company.objects.create(workspace=cls.foreign_workspace, name='Other workspace')
        cls.foreign_job = JobOpportunity.objects.create(workspace=cls.foreign_workspace, company=cls.foreign_company, title='Private foreign job')
        cls.foreign_contact = Contact.objects.create(workspace=cls.foreign_workspace, first_name='Foreign')
        cls.foreign_link = JobContact.objects.create(job=cls.foreign_job, contact=cls.foreign_contact)
        cls.foreign_activity = Activity.objects.create(workspace=cls.foreign_workspace, job=cls.foreign_job, created_by=cls.other, subject='Foreign activity')
        cls.foreign_task = Task.objects.create(workspace=cls.foreign_workspace, assigned_to=cls.other, title='Foreign task')
        cls.token, cls.secret = ApiToken.issue(user=cls.user, name='Test integration')

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + self.secret

    def get(self, path, params=None):
        return self.client.get('/api/v1/' + path, params or {})

    def test_activity_networking_type_and_task_link(self):
        self.activity.networking_type = Task.Type.HIRING_TEAM_OUTREACH
        self.activity.completed_task = self.task
        self.activity.save()
        response = self.get('activities/', {'networking_type': Task.Type.HIRING_TEAM_OUTREACH})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(response.json()['results'][0]['networking_type'], Task.Type.HIRING_TEAM_OUTREACH)
        self.assertEqual(response.json()['results'][0]['completed_task_id'], str(self.task.pk))
        self.assertEqual(self.get('activities/', {'networking_type': 'invalid'}).status_code, 400)
        # Fail closed if a privileged write bypassed the model/form workspace validation.
        Activity.objects.filter(pk=self.activity.pk).update(completed_task=self.foreign_task)
        self.assertEqual(self.get(f'activities/{self.activity.pk}/').status_code, 404)

    def test_task_type_is_returned_and_filterable(self):
        self.assertEqual(self.get(f'tasks/{self.task.pk}/').json()['task_type'], Task.Type.GENERAL_NETWORKING)
        networking = Task.objects.create(workspace=self.workspace, assigned_to=self.user,
                                         title='Ask for referral', task_type=Task.Type.JOB_NETWORKING)
        response = self.get('tasks/', {'task_type': Task.Type.JOB_NETWORKING})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['id'] for item in response.json()['results']], [str(networking.pk)])
        self.assertEqual(response.json()['results'][0]['task_type'], Task.Type.JOB_NETWORKING)
        self.assertEqual(self.get('tasks/', {'task_type': 'other'}).status_code, 400)

    def test_missing_invalid_and_session_only_credentials(self):
        for value in ('', 'Basic invalid', 'Bearer invalid', 'Bearer jcrm_bad.secret', 'Bearer ' + self.secret + 'extra'):
            self.client.defaults['HTTP_AUTHORIZATION'] = value
            response = self.get('jobs/')
            self.assertEqual(response.status_code, 401)
            self.assertIn('Bearer', response['WWW-Authenticate'])
            self.assertEqual(response['Cache-Control'], 'no-store')
            self.assertEqual(response.json()['request_id'], response['X-Request-ID'])
        self.client.force_login(self.user)
        self.assertEqual(self.get('jobs/').status_code, 401)

    def test_token_storage_and_lifetimes(self):
        self.assertNotIn(self.secret, self.token.secret_digest)
        self.assertEqual(self.token.secret_digest, hashlib.sha256(self.secret.split('.')[1].encode()).hexdigest())
        for days in (0, -1, 366):
            with self.assertRaises(ValidationError):
                ApiToken.issue(user=self.user, name='test', days=days)
        for name in (' ', 'x' * 101):
            with self.assertRaises(ValidationError):
                ApiToken.issue(user=self.user, name=name)
        self.token.expires_at = timezone.now() - timedelta(seconds=1)
        self.token.save()
        self.assertEqual(self.get('jobs/').status_code, 401)

    def test_revocation_and_rotation(self):
        replacement, value = ApiToken.issue(user=self.user, name='Replacement')
        call_command('revoke_api_token', str(self.token.pk), stdout=io.StringIO())
        call_command('revoke_api_token', str(self.token.pk), stdout=io.StringIO())
        self.assertEqual(self.get('jobs/').status_code, 401)
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + value
        self.assertEqual(self.get('jobs/').status_code, 200)
        self.assertIsNone(replacement.revoked_at)

    def test_inactive_user_missing_membership_and_scope(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.get('jobs/').status_code, 403)
        self.user.is_active = True
        self.user.save()
        self.token.scope = 'crm:write'
        self.token.save()
        self.assertEqual(self.get('jobs/').status_code, 403)
        self.token.scope = 'crm:read'
        self.token.save()
        WorkspaceMembership.objects.filter(user=self.user).delete()
        self.assertEqual(self.get('jobs/').status_code, 403)

    def test_membership_reassignment_does_not_follow_user(self):
        WorkspaceMembership.objects.filter(user=self.user).update(workspace=self.foreign_workspace)
        self.assertEqual(self.get('jobs/').status_code, 403)

    def test_all_collection_and_detail_contracts(self):
        records = {'jobs': self.job, 'companies': self.company, 'contacts': self.contact,
            'activities': self.activity, 'tasks': self.task, 'job-contacts': self.link}
        for resource, record in records.items():
            with self.subTest(resource=resource):
                listing = self.get(f'{resource}/')
                self.assertEqual(listing.status_code, 200, listing.content)
                self.assertEqual(listing.json()['count'], 1)
                self.assertEqual(set(listing.json()['results'][0]), set(fields_for(resource)))
                detail = self.get(f'{resource}/{record.pk}/')
                self.assertEqual(detail.status_code, 200, detail.content)
                self.assertEqual(set(detail.json()), set(fields_for(resource, True)))
        self.assertEqual(self.get(f'jobs/{self.job.pk}/').json()['salary_min'], '100000.00')
        self.assertEqual(self.get(f'activities/{self.activity.pk}/').json()['notes'], 'Full\nprivate history')
        self.assertEqual(self.get(f'activities/{self.activity.pk}/').json()['contact_ids'], [str(self.contact.pk)])
        self.assertEqual(self.get(f'job-contacts/{self.link.pk}/').json()['notes'], 'Referrer context')

    def test_outreach_closure_is_visible_in_job_and_contact_details(self):
        self.activity.outreach_stage = 'touch_1'
        self.activity.save()
        sequence = OutreachSequence.objects.create(
            workspace=self.workspace, contact=self.contact, job=self.job)
        self.job.outreach_plan = 'full_sequence'
        self.job.networking_status = 'outreach_underway'
        self.job.status = 'closed'
        self.job.save()
        sequence.refresh_from_db()
        counts = (OutreachSequence.objects.count(), Activity.objects.count(), Task.objects.count())
        for resource, record in [('jobs', self.job), ('contacts', self.contact)]:
            with self.subTest(resource=resource):
                response = self.get(f'{resource}/{record.pk}/')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['outreach_sequences'], [{
                    'id': str(sequence.pk), 'contact_id': str(self.contact.pk), 'job_id': str(self.job.pk),
                    'status': 'closed', 'effective_status': 'closed', 'status_label': 'Opportunity closed',
                    'is_ended': True, 'status_note': sequence.status_note, 'touch_count': 1,
                    'next_stage': None, 'updated_at': sequence.updated_at.isoformat().replace('+00:00', 'Z'),
                    'web_url': sequence.get_absolute_url(),
                }])
                self.assertNotIn('outreach_sequences', self.get(f'{resource}/').json()['results'][0])
        job_data = self.get(f'jobs/{self.job.pk}/').json()
        self.assertEqual(job_data['outreach_plan'], 'full_sequence')
        self.assertEqual(job_data['networking_status'], 'outreach_underway')
        self.assertEqual(counts, (OutreachSequence.objects.count(), Activity.objects.count(), Task.objects.count()))

    def test_outreach_details_use_effective_status_for_pauses_and_automatic_endings(self):
        sequence = OutreachSequence.objects.create(
            workspace=self.workspace, contact=self.contact, job=self.job)
        self.activity.outreach_stage = 'touch_1'
        self.activity.save()
        for job_status, stage, outcome, expected, ended, next_stage in [
            ('identified', 'touch_1', 'active', 'active', False, 'touch_2'),
            ('on_hold', 'touch_1', 'active', 'paused', False, None),
            ('identified', 'touch_3', 'active', 'completed', True, None),
            ('closed', 'touch_1', 'active', 'closed', True, None),
            ('identified', 'touch_1', 'responded', 'responded', False, None),
            ('identified', 'touch_1', 'declined', 'declined', True, None),
            ('identified', 'touch_1', 'stopped', 'stopped', True, None),
        ]:
            with self.subTest(job=job_status, stage=stage, outcome=outcome):
                # Include legacy rows where stored and derived state differ.
                JobOpportunity.objects.filter(pk=self.job.pk).update(status=job_status)
                Activity.objects.filter(pk=self.activity.pk).update(outreach_stage=stage)
                OutreachSequence.objects.filter(pk=sequence.pk).update(status=outcome)
                data = self.get(f'jobs/{self.job.pk}/').json()['outreach_sequences'][0]
                self.assertEqual(data['status'], outcome)
                self.assertEqual(data['effective_status'], expected)
                self.assertEqual(data['is_ended'], ended)
                self.assertEqual(data['next_stage'], next_stage)

    def test_outreach_details_exclude_foreign_and_inconsistent_sequences(self):
        valid = OutreachSequence.objects.create(
            workspace=self.workspace, contact=self.contact, job=self.job)
        contact_only = OutreachSequence.objects.create(
            workspace=self.workspace, contact=self.contact)
        for workspace, contact, job in [
            (self.foreign_workspace, self.contact, self.job),
            (self.workspace, self.foreign_contact, self.job),
            (self.workspace, self.contact, self.foreign_job),
        ]:
            OutreachSequence.objects.create(workspace=workspace, contact=contact, job=job)
        job_data = self.get(f'jobs/{self.job.pk}/').json()['outreach_sequences']
        self.assertEqual([row['id'] for row in job_data], [str(valid.pk)])
        contact_data = self.get(f'contacts/{self.contact.pk}/').json()['outreach_sequences']
        self.assertEqual({row['id'] for row in contact_data}, {str(valid.pk), str(contact_only.pk)})
        self.assertIsNone(next(row for row in contact_data if row['id'] == str(contact_only.pk))['job_id'])
        valid.delete()
        self.assertEqual(self.get(f'jobs/{self.job.pk}/').json()['outreach_sequences'], [])

    def test_detail_and_filter_isolation_including_superusers(self):
        records = {'jobs': self.foreign_job, 'companies': self.foreign_company, 'contacts': self.foreign_contact,
            'activities': self.foreign_activity, 'tasks': self.foreign_task, 'job-contacts': self.foreign_link}
        for resource, record in records.items():
            for identifier in (record.pk, uuid4(), 'bad'):
                response = self.get(f'{resource}/{identifier}/')
                self.assertEqual(response.status_code, 404, response.content)
                self.assertEqual(response.json()['error']['code'], 'not_found')
        for resource in ('jobs', 'contacts', 'activities', 'tasks'):
            for identifier in (self.foreign_company.pk, uuid4()):
                self.assertEqual(self.get(f'{resource}/', {'company_id': identifier}).status_code, 404)
        self.assertEqual(self.get('tasks/', {'assigned_to_id': self.other.pk}).status_code, 404)
        self.assertEqual(self.get('jobs/', {'company_id': 'bad'}).status_code, 400)
        self.assertEqual(self.get(f'jobs/{self.foreign_job.pk}/documents/').status_code, 404)

    def test_unvalidated_inconsistent_relationships_fail_closed(self):
        JobOpportunity.objects.filter(pk=self.job.pk).update(company=self.foreign_company)
        self.assertEqual(self.get(f'jobs/{self.job.pk}/').status_code, 404)
        # Corrupt related contacts are never returned even when ORM bypasses guards.
        Contact.objects.filter(pk=self.contact.pk).update(workspace=self.foreign_workspace)
        self.assertEqual(self.get('job-contacts/').json()['count'], 0)
        self.assertEqual(self.get(f'activities/{self.activity.pk}/').json()['contact_ids'], [])

    def test_document_metadata_does_not_expose_storage(self):
        response = self.get(f'jobs/{self.job.pk}/documents/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['count'], 1)
        self.assertNotIn('private-do-not-read', response.content.decode())
        self.assertNotIn('uploaded_by', response.content.decode())
        self.assertEqual(response.json()['results'][0]['original_filename'], 'resume.pdf')

    def test_api_writes_and_browser_writes_are_rejected(self):
        before = (Activity.objects.count(), Task.objects.count(), self.job.updated_at)
        for method in ('post', 'put', 'delete', 'options', 'trace'):
            response = getattr(self.client, method)(f'/api/v1/jobs/{self.job.pk}/', data={}, content_type='application/json')
            self.assertEqual(response.status_code, 405, response.content)
            self.assertEqual(response['Allow'], 'GET, HEAD, PATCH')
        self.assertEqual(self.client.patch(f'/api/v1/jobs/{self.job.pk}/', data={}, content_type='application/json').status_code, 403)
        response = self.client.post(f'/tasks/{self.task.pk}/complete/')
        self.assertIn(response.status_code, (302, 403))
        self.task.refresh_from_db()
        self.job.refresh_from_db()
        self.assertEqual(self.task.status, 'open')
        self.assertEqual(before, (Activity.objects.count(), Task.objects.count(), self.job.updated_at))

    def test_head_unknown_routes_and_unexpected_error_redaction(self):
        response = self.client.head('/api/v1/jobs/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'')
        self.assertEqual(self.get('not-a-route/').status_code, 404)
        with patch('api.views.collection', side_effect=RuntimeError('private SQL and secrets')):
            response = self.get('jobs/')
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('private SQL', response.content.decode())

    def test_validation_and_pagination(self):
        invalid = ({'workspace_id': str(self.workspace.pk)}, {'page': 0}, {'page': 'bad'},
            {'page_size': 101}, {'page_size': 0}, {'active': 'yes'}, {'status': 'bad'}, {'status': ''},
            {'ordering': 'salary_min'}, {'q': 'x' * 201})
        for params in invalid:
            self.assertEqual(self.get('jobs/', params).status_code, 400, params)
        self.assertEqual(self.client.get('/api/v1/jobs/?page=1&page=2').status_code, 400)
        self.assertEqual(self.get(f'jobs/{self.job.pk}/', {'q': 'x'}).status_code, 400)
        self.assertEqual(self.get('jobs/', {'page': 2}).status_code, 404)
        self.assertEqual(self.get('jobs/', {'q': 'no-match'}).json()['results'], [])
        JobOpportunity.objects.create(workspace=self.workspace, title='Engineer two')
        response = self.get('jobs/', {'page_size': 1, 'q': 'Engineer'}).json()
        self.assertEqual(response['count'], 2)
        second = self.client.get(response['next']).json()
        self.assertNotEqual(second['results'][0]['id'], response['results'][0]['id'])
        self.assertIn('q=Engineer', second['previous'])
        self.assertEqual(second['page'], 2)

    def test_search_relationships_and_all_vs_active(self):
        closed = JobOpportunity.objects.create(workspace=self.workspace, title='Closed engineer', status='closed')
        self.assertEqual(self.get('jobs/').json()['count'], 2)
        self.assertEqual(self.get('jobs/', {'active': 'true'}).json()['count'], 1)
        self.assertEqual(self.get('jobs/', {'active': 'true', 'status': 'closed'}).json()['count'], 0)
        self.assertEqual(self.get('jobs/', {'active': 'false'}).json()['results'][0]['id'], str(closed.pk))
        self.assertEqual(self.get('jobs/', {'q': 'Example Engineer'}).json()['count'], 1)
        self.assertEqual(self.get('contacts/', {'job_id': self.job.pk}).json()['count'], 1)
        self.assertEqual(self.get('jobs/', {'contact_id': self.contact.pk}).json()['count'], 1)
        self.assertEqual(self.get('contacts/', {'relationship_type': ''}).json()['count'], 1)
        self.assertEqual(self.get('activities/', {'company_id': self.company.pk}).json()['count'], 1)
        self.activity.company = self.company
        self.activity.save()
        self.assertEqual(self.get('activities/', {'company_id': self.company.pk}).json()['count'], 1)

    def test_task_views_and_summary_counts_history(self):
        today = timezone.localdate()
        Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Overdue', due_date=today - timedelta(days=1))
        Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Upcoming', due_date=today + timedelta(days=7))
        Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Too far', due_date=today + timedelta(days=8))
        Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Unscheduled')
        Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Paused', status='paused', due_date=today)
        for view, count in [('open', 5), ('today', 1), ('overdue', 1), ('upcoming', 1), ('unscheduled', 1)]:
            response = self.get('tasks/', {'view': view})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['count'], count, view)
        self.task.set_completed(True)
        response = self.get('summary/')
        self.assertEqual(response.status_code, 200, response.content)
        summary = response.json()
        self.assertEqual({k: v for k, v in summary['counts'].items() if not k.startswith('jobs_by_')}, {'active_jobs': 1, 'inactive_jobs': 0, 'overdue_tasks': 1, 'due_today_tasks': 0, 'upcoming_tasks': 1, 'unscheduled_open_tasks': 1})
        self.assertEqual({entry['source_type'] for entry in summary['recent_history']}, {'activity', 'completed_task'})
        self.assertEqual(Activity.objects.filter(workspace=self.workspace).count(), 1)
        for index in range(12):
            Activity.objects.create(workspace=self.workspace, created_by=self.user, subject=f'Note {index}')
        response = self.get('summary/').json()
        self.assertEqual(len(response['recent_history']), 10)
        self.assertTrue(response['recent_history_has_more'])

    @override_settings(TIME_ZONE='America/New_York')
    def test_local_activity_date_boundaries_and_dst(self):
        # DST start day has 23 hours: 05:00Z through next day's 04:00Z.
        moments = [datetime(2026, 3, 8, 4, 59, tzinfo=dt_timezone.utc),
            datetime(2026, 3, 8, 5, 0, tzinfo=dt_timezone.utc),
            datetime(2026, 3, 9, 3, 59, tzinfo=dt_timezone.utc),
            datetime(2026, 3, 9, 4, 0, tzinfo=dt_timezone.utc)]
        Activity.objects.all().delete()
        for moment in moments:
            Activity.objects.create(workspace=self.workspace, created_by=self.user, subject='DST note', occurred_at=moment)
        self.assertEqual(self.get('activities/', {'date_from': '2026-03-08', 'date_to': '2026-03-08'}).json()['count'], 2)
        for params in ({'date_from': 'bad'}, {'date_from': '2026-3-8'}, {'date_from': '2026-03-09', 'date_to': '2026-03-08'}):
            self.assertEqual(self.get('activities/', params).status_code, 400)

    @override_settings(JOB_INACTIVITY_DAYS=14)
    def test_inactivity_cutoff_and_completed_tasks_do_not_reset_it(self):
        now = timezone.now()
        self.activity.delete()
        JobOpportunity.objects.filter(pk=self.job.pk).update(created_at=now - timedelta(days=14))
        with patch('django.utils.timezone.now', return_value=now):
            self.assertFalse(self.get(f'jobs/{self.job.pk}/').json()['is_inactive'])
        JobOpportunity.objects.filter(pk=self.job.pk).update(created_at=now - timedelta(days=14, seconds=1))
        self.task.set_completed(True)
        Activity.objects.create(workspace=self.workspace, company=self.company, created_by=self.user, subject='Company only')
        with patch('django.utils.timezone.now', return_value=now):
            self.assertTrue(self.get(f'jobs/{self.job.pk}/').json()['is_inactive'])
            self.assertEqual(self.get('summary/').json()['counts']['inactive_jobs'], 1)

    def test_priority_and_null_date_ordering(self):
        self.task.due_date = None
        self.task.save()
        low = Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='Low', priority='low', due_date=timezone.localdate())
        high = Task.objects.create(workspace=self.workspace, assigned_to=self.user, title='High', priority='high', due_date=timezone.localdate())
        self.assertEqual(self.get('tasks/', {'ordering': 'priority'}).json()['results'][0]['id'], str(low.pk))
        self.assertEqual(self.get('tasks/', {'ordering': '-priority'}).json()['results'][0]['id'], str(high.pk))
        for ordering in ('due_date', '-due_date'):
            self.assertEqual(self.get('tasks/', {'ordering': ordering}).json()['results'][-1]['id'], str(self.task.pk))

    def test_list_query_count_does_not_grow_with_rows(self):
        with CaptureQueriesContext(connection) as one:
            self.assertEqual(self.get('activities/').status_code, 200)
        for index in range(8):
            activity = Activity.objects.create(workspace=self.workspace, created_by=self.user, job=self.job, subject=str(index))
            activity.contacts.add(self.contact)
        with CaptureQueriesContext(connection) as many:
            self.assertEqual(self.get('activities/').json()['count'], 9)
        self.assertEqual(len(one), len(many))

    def test_no_read_side_effects_and_redacted_access_log(self):
        before = list(Activity.objects.values()) + list(Task.objects.values()) + list(JobOpportunity.objects.values())
        with self.assertLogs('api.access', level='INFO') as logs:
            self.get('jobs/', {'q': 'sensitive-search'})
        output = '\n'.join(logs.output)
        self.assertNotIn(self.secret, output)
        self.assertNotIn('sensitive-search', output)
        self.assertIn(str(self.token.pk), output)
        for path in ('jobs/', 'activities/', 'tasks/', 'summary/'):
            self.assertEqual(self.get(path).status_code, 200)
        self.assertEqual(before, list(Activity.objects.values()) + list(Task.objects.values()) + list(JobOpportunity.objects.values()))

    def test_management_commands_and_schema_drift(self):
        output, notices = io.StringIO(), io.StringIO()
        call_command('create_api_token', user=self.user.username, name='CLI', days=1, stdout=output, stderr=notices)
        raw = output.getvalue().strip()
        self.client.defaults['HTTP_AUTHORIZATION'] = 'Bearer ' + raw
        self.assertEqual(self.get('jobs/').status_code, 200)
        listing = io.StringIO()
        call_command('list_api_tokens', user=self.user.username, stdout=listing)
        self.assertNotIn(raw, listing.getvalue())
        self.assertNotIn('secret_digest', listing.getvalue())
        with self.assertRaises(CommandError):
            call_command('create_api_token', user=self.user.username, name='bad', days=366, stdout=io.StringIO())
        self.assertEqual(json.loads((Path(settings.BASE_DIR) / 'docs/api-openapi.json').read_text()), build_schema())
        call_command('export_api_schema', check=True, stdout=io.StringIO())
        schema = build_schema()
        for resource in RESOURCES:
            if resource == 'documents':
                continue
            response = self.get(f'{resource}/').json()
            contract = schema['components']['schemas'][resource.replace('-', '_') + 'ListItem']
            for record in response['results']:
                self.assertEqual(set(record), set(contract['required']))

    def test_due_date_filters_cancelled_tasks_and_null_relationships(self):
        today = timezone.localdate()
        self.assertEqual(self.get('tasks/', {'due_from': today.isoformat(), 'due_to': today.isoformat()}).json()['count'], 1)
        self.assertEqual(self.get('tasks/', {'due_from': '2026-12-08', 'due_to': '2026-12-07'}).status_code, 400)
        self.task.set_status('cancelled')
        self.assertEqual(self.get('tasks/', {'view': 'open'}).json()['count'], 0)
        self.assertEqual(self.get('tasks/', {'status': 'cancelled'}).json()['count'], 1)
        self.job.delete()
        activity = self.get(f'activities/{self.activity.pk}/').json()
        task = self.get(f'tasks/{self.task.pk}/').json()
        self.assertIsNone(activity['job_id'])
        self.assertIsNone(task['job_id'])
        self.assertEqual(activity['notes'], 'Full\nprivate history')
        self.assertEqual(task['description'], 'Private task detail')

    def test_summary_counts_are_not_multiplied_by_activity_joins(self):
        for index in range(4):
            Activity.objects.create(workspace=self.workspace, created_by=self.user, job=self.job, subject=f'Interaction {index}')
        response = self.get('summary/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['counts']['active_jobs'], 1)
        self.assertEqual(response.json()['counts']['due_today_tasks'], 1)

    def test_full_response_values_match_openapi_types_and_enums(self):
        OutreachSequence.objects.create(workspace=self.workspace, contact=self.contact, job=self.job)
        OutreachSequence.objects.create(workspace=self.workspace, contact=self.contact, status='closed')
        schema = build_schema()

        def validate(value, contract):
            if '$ref' in contract:
                return validate(value, schema['components']['schemas'][contract['$ref'].rsplit('/', 1)[-1]])
            if value is None:
                self.assertTrue(contract.get('nullable'), contract)
                return
            kind = contract['type']
            types = {'object': dict, 'array': list, 'string': str, 'boolean': bool, 'integer': int}
            self.assertIsInstance(value, types[kind])
            if 'enum' in contract:
                self.assertIn(value, contract['enum'])
            if kind == 'object':
                self.assertTrue(set(contract.get('required', [])) <= set(value))
                if contract.get('additionalProperties') is False:
                    self.assertTrue(set(value) <= set(contract['properties']))
                for name, child in value.items():
                    if name in contract.get('properties', {}):
                        validate(child, contract['properties'][name])
            elif kind == 'array':
                for item in value:
                    validate(item, contract['items'])

        paths = ['summary/', f'jobs/{self.job.pk}/documents/']
        for resource, record in [('jobs', self.job), ('companies', self.company), ('contacts', self.contact),
            ('activities', self.activity), ('tasks', self.task), ('job-contacts', self.link)]:
            paths += [f'{resource}/', f'{resource}/{record.pk}/']
        for path in paths:
            template = '/' + path.replace(str(self.job.pk) + '/documents/', '{job_id}/documents/')
            for record in (self.job, self.company, self.contact, self.activity, self.task, self.link):
                template = template.replace(str(record.pk), '{id}')
            contract = schema['paths'][template]['get']['responses']['200']['content']['application/json']['schema']
            response = self.get(path)
            self.assertEqual(response.status_code, 200)
            validate(response.json(), contract)
