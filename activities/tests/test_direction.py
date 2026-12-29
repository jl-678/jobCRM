from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity, JobContact
from outreach.models import OutreachSequence
from outreach.services import ensure_sequences


class ActivityDirectionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('direction-user')
        self.workspace = self.user.memberships.get().workspace
        self.company = Company.objects.create(workspace=self.workspace, name='Direction company')
        self.job = JobOpportunity.objects.create(workspace=self.workspace, company=self.company, title='Role', networking_status='cold')
        self.contact = Contact.objects.create(workspace=self.workspace, company=self.company, first_name='Recruiter')
        JobContact.objects.create(job=self.job, contact=self.contact, role='recruiter')
        self.client.force_login(self.user)

    def test_unknown_survives_edit_and_inbound_never_engages(self):
        activity = Activity.objects.create(workspace=self.workspace, job=self.job, company=self.company,
            created_by=self.user, subject='Legacy', direction='unknown')
        activity.contacts.add(self.contact)
        path = reverse('activities:update', args=[activity.pk])
        payload = {'activity_type': 'email', 'occurred_at': '2026-12-14T10:00', 'subject': 'Corrected',
                   'job': self.job.pk, 'company': self.company.pk, 'contacts': [self.contact.pk]}
        response = self.client.post(path, payload)
        self.assertEqual(response.status_code, 302, response.context and response.context['form'].errors)
        activity.refresh_from_db()
        self.assertEqual(activity.direction, 'unknown')
        self.assertContains(self.client.get(activity.get_absolute_url()), 'Unknown')
        response = self.client.post(path, {**payload, 'direction': 'inbound'})
        self.assertEqual(response.status_code, 302)
        activity.refresh_from_db()
        self.assertEqual(activity.direction, 'inbound')
        self.job.refresh_from_db()
        self.assertEqual(self.job.networking_status, 'cold')
        response = self.client.get(reverse('activities:list'), {'direction': 'inbound'})
        self.assertEqual(list(response.context['object_list']), [activity])
        response = self.client.get(reverse('activities:create'))
        self.assertEqual(response.context['form']['direction'].value(), 'outbound')

    def test_inbound_does_not_count_as_a_sent_touch(self):
        inbound = Activity.objects.create(workspace=self.workspace, job=self.job, created_by=self.user,
            subject='Reply', direction='inbound', networking_type='hiring_team_outreach', outreach_stage='touch_2')
        inbound.contacts.add(self.contact)
        ensure_sequences(inbound)
        self.assertFalse(OutreachSequence.objects.exists())
        outbound = Activity.objects.create(workspace=self.workspace, job=self.job, created_by=self.user,
            subject='Legacy sent touch', direction='unknown', outreach_stage='touch_1')
        outbound.contacts.add(self.contact)
        ensure_sequences(outbound)
        sequence = OutreachSequence.objects.get()
        self.assertEqual(sequence.stages, {'touch_1'})
        self.assertEqual(sequence.next_stage, 'touch_2')
