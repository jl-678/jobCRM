from datetime import timedelta
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import escape

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobContact, JobOpportunity


class JobActivityHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('history-owner')
        cls.other = get_user_model().objects.create_user('history-other')
        cls.workspace = cls.user.memberships.get().workspace
        cls.foreign_workspace = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Acme')
        cls.contact = Contact.objects.create(workspace=cls.workspace, first_name='Alice')
        cls.second_contact = Contact.objects.create(workspace=cls.workspace, first_name='Bob')
        cls.job = JobOpportunity.objects.create(
            workspace=cls.workspace, title='Engineer', company=cls.company,
        )
        cls.other_job = JobOpportunity.objects.create(
            workspace=cls.workspace, title='Another opportunity', company=cls.company,
        )
        cls.foreign_job = JobOpportunity.objects.create(
            workspace=cls.foreign_workspace, title='Private opportunity',
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.history_url = reverse('jobs:activity_history', args=[self.job.pk])

    def activity(self, **kwargs):
        return Activity.objects.create(**{
            'workspace': self.workspace, 'created_by': self.user,
            'job': self.job, 'subject': 'Interview discussion', **kwargs,
        })

    def test_histories_only_include_explicit_job_activities_without_duplicates(self):
        job_only = self.activity(subject='Job only')
        combined = self.activity(subject='Job and company', company=self.company)
        combined.contacts.add(self.contact, self.second_contact)
        shared_contact = self.activity(subject='Contact only', job=None)
        shared_contact.contacts.add(self.contact)
        self.activity(subject='Company only', job=None, company=self.company)
        self.activity(subject='Different job', job=self.other_job, company=self.company)
        self.activity(subject='Unassociated', job=None)
        JobContact.objects.create(job=self.job, contact=self.contact)

        for url, key in [(self.history_url, 'activities'), (self.job.get_absolute_url(), 'related_activities')]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertCountEqual(response.context[key], [job_only, combined])
                for subject in ['Contact only', 'Company only', 'Different job', 'Unassociated']:
                    self.assertNotContains(response, subject)

    def test_histories_order_by_event_date_descending_with_stable_ties(self):
        now = timezone.now()
        oldest = self.activity(subject='Oldest event', occurred_at=now - timedelta(days=2))
        newest = self.activity(subject='Newest event', occurred_at=now)
        second_tie = self.activity(
            subject='Second tied event', occurred_at=now - timedelta(days=1), id=uuid.UUID(int=2),
        )
        first_tie = self.activity(
            subject='First tied event', occurred_at=now - timedelta(days=1), id=uuid.UUID(int=1),
        )
        for url, key in [(self.history_url, 'activities'), (self.job.get_absolute_url(), 'related_activities')]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(list(response.context[key]), [newest, first_tie, second_tie, oldest])
                html = response.content.decode()
                positions = [html.index(activity.subject) for activity in [newest, first_tie, second_tie, oldest]]
                self.assertEqual(positions, sorted(positions))

    def test_full_notes_preserve_newlines_indentation_and_spacing(self):
        notes = 'Opening paragraph\n\n    Indented notes  with spacing\n' + 'Discussion. ' * 40 + 'Final detail.'
        activity = self.activity(notes=notes)
        response = self.client.get(self.history_url)
        self.assertContains(response, f'<div class="activity-notes text-break" style="white-space: pre-wrap;">{escape(notes)}</div>', html=False)
        self.assertContains(response, 'data-activity open')
        self.assertContains(response, 'Expand All')
        self.assertContains(response, 'Collapse All')
        self.assertContains(response, 'aria-controls="job-activity-list"', count=2)
        self.assertContains(response, 'js/job-activity-history.js')
        activity.refresh_from_db()
        self.assertEqual(activity.notes, notes)

    def test_full_notes_keep_numbered_points_and_paragraph_spacing_on_both_pages(self):
        notes = (
            '\nInterview notes\n\n'
            '1. Discuss the role.\n'
            '2. Review the team.\n'
            '    Follow-up: ask about  project ownership.\n\n\n'
            'Next steps\n\n'
            '3. Send a thank-you note.\n'
            '<script>alert("notes")</script>\n'
            '**Keep this as plain text.**\n\n'
        )
        activity = self.activity(notes=notes)
        for url in [self.history_url, activity.get_absolute_url()]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(
                    response,
                    '<div class="activity-notes text-break" style="white-space: pre-wrap;">'
                    f'{escape(notes)}</div>',
                    html=False,
                )
                self.assertNotContains(response, '<script>alert("notes")</script>')
                self.assertNotContains(response, '<ol>')
                self.assertNotContains(response, '<strong>Keep this as plain text.</strong>')
        activity.refresh_from_db()
        self.assertEqual(activity.notes, notes)

    def test_detail_notes_are_brief_previews(self):
        activity = self.activity(notes='Preview of discussion. ' + 'More details. ' * 40 + 'Hidden activity tail.')
        link = JobContact.objects.create(
            job=self.job, contact=self.contact, role='recruiter',
            notes='Preview of association. ' + 'More context. ' * 40 + 'Hidden association tail.',
        )
        response = self.client.get(self.job.get_absolute_url())
        self.assertContains(response, 'Preview of discussion.')
        self.assertContains(response, 'Preview of association.')
        self.assertContains(response, 'Recruiter')
        self.assertContains(response, activity.get_activity_type_display())
        self.assertContains(response, date_format(timezone.localtime(activity.occurred_at), 'DATETIME_FORMAT'))
        self.assertNotContains(response, 'Hidden activity tail.')
        self.assertNotContains(response, 'Hidden association tail.')
        self.assertNotContains(response, activity.notes)
        self.assertNotContains(response, link.notes)
        self.assertContains(response, self.contact.get_absolute_url())
        self.assertContains(response, reverse('jobs:contact_update', args=[self.job.pk, link.pk]))
        self.assertContains(response, reverse('jobs:contact_delete', args=[self.job.pk, link.pk]))

    def test_user_supplied_text_is_escaped_on_both_pages(self):
        self.job.title = '<img src=x onerror=alert(1)>'
        self.job.save()
        self.company.name = '<svg onload=alert(2)>'
        self.company.save()
        self.contact.first_name = '<b>Contact</b>'
        self.contact.save()
        activity = self.activity(
            subject='<script>subject()</script>',
            notes='<script>notes()</script>\n<b>Plain text</b>', company=self.company,
        )
        activity.contacts.add(self.contact)
        association_notes = '<script>association()</script>'
        JobContact.objects.create(job=self.job, contact=self.contact, notes=association_notes)

        for url in [self.history_url, self.job.get_absolute_url()]:
            with self.subTest(url=url):
                response = self.client.get(url)
                for value in [self.job.title, self.company.name, str(self.contact), activity.subject, activity.notes]:
                    self.assertContains(response, escape(value))
                    self.assertNotContains(response, value)
        response = self.client.get(self.job.get_absolute_url())
        self.assertContains(response, escape(association_notes))
        self.assertNotContains(response, association_notes)

    def test_workspace_isolation_also_applies_to_superusers_and_query_parameters(self):
        own_activity = self.activity(subject='Visible event')
        self.activity(
            workspace=self.foreign_workspace, created_by=self.other,
            job=self.foreign_job, subject='Foreign event', notes='Foreign notes',
        )
        # Even an inconsistent legacy activity cannot cross the activity workspace filter.
        self.activity(
            workspace=self.foreign_workspace, created_by=self.other,
            subject='Foreign activity referencing this job',
        )
        for superuser in [False, True]:
            self.user.is_superuser = superuser
            self.user.save()
            response = self.client.get(self.history_url, {'workspace': self.foreign_workspace.pk, 'job': self.foreign_job.pk})
            self.assertEqual(list(response.context['activities']), [own_activity])
            self.assertNotContains(response, 'Foreign')
            response = self.client.get(reverse('jobs:activity_history', args=[self.foreign_job.pk]))
            self.assertEqual(response.status_code, 404)
            self.assertNotContains(response, self.foreign_job.title, status_code=404)

    def test_login_missing_job_and_read_only_access(self):
        self.assertEqual(self.client.get(reverse('jobs:activity_history', args=[uuid.uuid4()])).status_code, 404)
        self.assertEqual(self.client.post(self.history_url, {'notes': 'Overwrite'}).status_code, 405)
        self.client.logout()
        self.assertRedirects(
            self.client.get(self.history_url), f'{reverse("accounts:login")}?next={self.history_url}',
        )

    def test_job_and_history_navigation_and_activity_actions(self):
        activity = self.activity()
        response = self.client.get(self.job.get_absolute_url())
        self.assertContains(response, f'href="{self.history_url}"')
        self.assertContains(response, 'View Full History')

        response = self.client.get(self.history_url)
        self.assertContains(response, f'href="{self.job.get_absolute_url()}"')
        self.assertContains(response, 'Back to job')
        create_url = reverse('activities:create') + f'?job={self.job.pk}'
        self.assertContains(response, f'href="{create_url}"')
        self.assertContains(response, f'href="{activity.get_absolute_url()}"')
        edit_url = reverse('activities:update', args=[activity.pk])
        self.assertContains(response, f'href="{edit_url}"')
        self.assertEqual(self.client.get(activity.get_absolute_url()).status_code, 200)
        self.assertEqual(self.client.get(edit_url).context['form'].instance, activity)
        form = self.client.get(create_url).context['form']
        self.assertEqual(form.initial['job'], self.job.pk)
        self.assertEqual(form.initial['company'], self.company.pk)

    def test_contact_links_are_in_headers_for_both_activity_layouts(self):
        for notes in ['', 'Discussion notes']:
            with self.subTest(notes=notes):
                activity = self.activity(company=self.company, notes=notes)
                activity.contacts.add(self.contact, self.second_contact)
                response = self.client.get(self.history_url)
                html = response.content.decode()
                if notes:
                    header = html.split('<summary', 1)[1].split('</summary>', 1)[0]
                    body = html.split('<div class="card-body">', 1)[1].split('</details>', 1)[0]
                    for contact in [self.contact, self.second_contact]:
                        self.assertNotIn(contact.get_absolute_url(), body)
                else:
                    header = html.split('<article', 1)[1].split('</article>', 1)[0]
                metadata = header.split('<span class="d-block small text-body-secondary mt-1">', 1)[1].split('</span>', 1)[0]
                for contact in [self.contact, self.second_contact]:
                    self.assertInHTML(f'<a href="{contact.get_absolute_url()}">{contact}</a>', metadata)
                    self.assertContains(response, f'href="{contact.get_absolute_url()}"', count=1)
                self.assertIn(
                    f'{escape(date_format(timezone.localtime(activity.occurred_at), "DATETIME_FORMAT"))}'
                    ' · Note · ', metadata,
                )
                self.assertIn('</a>, <a ', metadata)
                activity.delete()

    def test_empty_and_whitespace_only_notes_render_compact_cards(self):
        activities = [
            self.activity(subject=f'Compact activity {index}', notes=notes)
            for index, notes in enumerate(['', ' ', '\n\t\r\n  ', '\u00a0\u2003'])
        ]
        response = self.client.get(self.history_url)
        self.assertContains(response, 'data-compact-activity', count=4)
        self.assertNotContains(response, '<details')
        self.assertNotContains(response, '<summary')
        self.assertNotContains(response, 'class="card-body"')
        self.assertNotContains(response, 'class="activity-notes')
        self.assertNotContains(response, 'No notes.')
        for activity in activities:
            self.assertContains(response, activity.subject)
            self.assertContains(response, f'href="{activity.get_absolute_url()}"')
            self.assertContains(response, reverse('activities:update', args=[activity.pk]))
            notes = activity.notes
            activity.refresh_from_db()
            self.assertEqual(activity.notes, notes)

    def test_no_contacts_does_not_leave_an_empty_separator_in_either_header(self):
        for notes in ['', 'Discussion notes']:
            with self.subTest(notes=notes):
                activity = self.activity(notes=notes, activity_type='phone_call')
                response = self.client.get(self.history_url)
                self.assertContains(
                    response,
                    '<span class="d-block small text-body-secondary mt-1">'
                    f'{escape(date_format(timezone.localtime(activity.occurred_at), "DATETIME_FORMAT"))}'
                    ' · Phone Call</span>',
                    html=True,
                )
                activity.delete()

    def test_company_is_only_shown_at_page_top_and_associations_are_preserved(self):
        activities = [self.activity(company=self.company, notes=notes) for notes in ['', 'Discussion notes']]
        response = self.client.get(self.history_url)
        self.assertContains(response, f'href="{self.company.get_absolute_url()}"', count=1)
        self.assertContains(response, self.company.name, count=1)
        self.assertNotContains(response, 'Company:')
        self.assertNotIn(self.company.name, response.content.decode().split('<div id="job-activity-list">', 1)[1])
        for activity in activities:
            activity.refresh_from_db()
            self.assertEqual(activity.company, self.company)
            self.assertEqual(activity.job, self.job)
            self.assertContains(self.client.get(activity.get_absolute_url()), self.company.get_absolute_url())

    def test_only_activities_with_notes_are_expandable_in_a_mixed_history(self):
        compact = self.activity(subject='Empty notes event')
        whitespace = self.activity(subject='Whitespace notes event', notes='\n\t ')
        expanded = self.activity(subject='Event with notes', notes='\n  1. Actual notes.\n\n2. Next steps.\n')
        response = self.client.get(self.history_url)
        self.assertContains(response, '<details', count=1)
        self.assertContains(response, 'data-activity open', count=1)
        self.assertContains(response, 'data-compact-activity', count=2)
        self.assertContains(response, 'data-history-toggle="expand"', count=1)
        self.assertContains(response, 'data-history-toggle="collapse"', count=1)
        html = response.content.decode()
        details = html.split('<details', 1)[1].split('</details>', 1)[0]
        self.assertIn(expanded.subject, details)
        self.assertIn(escape(expanded.notes), details)
        for activity in [compact, whitespace]:
            self.assertNotIn(activity.subject, details)
        self.assertNotContains(response, 'No notes.')

    def test_history_includes_all_activities(self):
        for index in range(30):
            self.activity(subject=f'Event {index:02d}')
        response = self.client.get(self.history_url)
        self.assertEqual(len(response.context['activities']), 30)
        for index in range(30):
            self.assertContains(response, f'Event {index:02d}')

    def test_empty_history_and_activity_without_optional_associations(self):
        response = self.client.get(self.history_url)
        self.assertContains(response, 'No activities for this job yet.')
        self.assertContains(response, reverse('activities:create') + f'?job={self.job.pk}')
        self.assertContains(self.client.get(self.job.get_absolute_url()), self.history_url)
        self.job.company = None
        self.job.save()
        self.activity()
        response = self.client.get(self.history_url)
        self.assertContains(response, 'data-compact-activity')
        self.assertNotContains(response, 'No notes.')

    def test_association_notes_remain_intact_and_editable_without_creating_activities(self):
        notes = 'Original association notes.\n\n' + 'Long context. ' * 40 + '<b>Keep as text.</b>'
        link = JobContact.objects.create(job=self.job, contact=self.contact, role='recruiter', notes=notes)
        count = Activity.objects.count()
        self.client.get(self.job.get_absolute_url())
        self.client.get(self.history_url)
        edit_url = reverse('jobs:contact_update', args=[self.job.pk, link.pk])
        response = self.client.get(edit_url)
        self.assertEqual(response.context['form'].initial['notes'], notes)
        self.assertContains(response, escape(notes))
        self.assertRedirects(self.client.post(edit_url, {
            'contact': self.contact.pk, 'role': 'referral', 'notes': notes,
        }), self.job.get_absolute_url())
        link.refresh_from_db()
        self.assertEqual(link.notes, notes)
        self.assertEqual(link.role, 'referral')
        self.assertEqual(Activity.objects.count(), count)
        edited_notes = notes + '\nExplicitly edited.'
        self.assertRedirects(self.client.post(edit_url, {
            'contact': self.contact.pk, 'role': 'referral', 'notes': edited_notes,
        }), self.job.get_absolute_url())
        link.refresh_from_db()
        self.assertEqual(link.notes, edited_notes)
