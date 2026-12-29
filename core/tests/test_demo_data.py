from datetime import datetime, timezone as dt_timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from activities.models import Activity
from companies.models import Company
from contacts.models import Contact
from core.management.commands.load_demo_data import ACTIVITIES, JOBS
from core.models import Workspace
from dashboard.queries import job_counts, task_counts
from jobs.models import JobOpportunity
from outreach.models import OutreachSequence


class DemoDataTests(TestCase):
    def load(self, **options):
        out = StringIO()
        call_command('load_demo_data', stdout=out, password='demo-test-password', **options)
        return get_user_model().objects.get(username=options.get('username', 'demo'))

    def test_demo_is_separate_and_sends_nothing(self):
        owner = get_user_model().objects.create_user('owner')
        Company.objects.create(workspace=owner.memberships.get().workspace, name='Quillfern Software')
        demo = self.load()
        self.assertFalse(demo.is_staff or demo.is_superuser)
        self.assertEqual(Company.objects.filter(workspace=owner.memberships.get().workspace).count(), 1)
        self.assertEqual(mail.outbox, [])
        for address in Contact.objects.filter(workspace=demo.memberships.get().workspace).values_list('email', flat=True):
            self.assertTrue(address.endswith(('.example', '@example.com')), address)

    def test_every_page_shows_content_on_any_weekday(self):
        for day in range(4, 11):
            with self.subTest(day=day), patch('django.utils.timezone.now', return_value=datetime(2027, 1, day, 15, tzinfo=dt_timezone.utc)):
                demo = self.load(replace=True)
                workspace = demo.memberships.get().workspace
                tasks, jobs = task_counts(workspace, today=timezone.localdate()), job_counts(workspace)
                self.assertEqual((tasks['overdue'], tasks['due_today']), (1, 3))
                self.assertGreater(tasks['upcoming'], 0)
                self.assertEqual((jobs['active'], jobs['inactive']), (6, 1))
                self.assertFalse(Activity.objects.filter(workspace=workspace, occurred_at__gt=timezone.now()).exists())
                for job in JobOpportunity.objects.filter(workspace=workspace):
                    told = [row[8] for row in ACTIVITIES if row[6] and JOBS[row[6]][1] == job.title]
                    happened = list(job.activities.order_by('occurred_at').values_list('subject', flat=True))
                    self.assertEqual(happened, told)
                self.assertEqual(sorted(OutreachSequence.objects.filter(workspace=workspace).values_list('status', flat=True)), ['active', 'responded'])
        self.client.force_login(demo)
        for name in ('dashboard:today', 'jobs:list', 'contacts:list', 'companies:list', 'activities:list', 'tasks:list', 'exploring:list', 'exploring_contacts:list'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_replace_only_rebuilds_a_demo_account(self):
        self.load()
        with self.assertRaisesMessage(CommandError, 'already exists'):
            self.load()
        self.load(replace=True)
        self.assertEqual(Workspace.objects.count(), 1)
        real = get_user_model().objects.create_user('real')
        Company.objects.create(workspace=real.memberships.get().workspace, name='Keep me')
        with self.assertRaisesMessage(CommandError, 'not a demo account'):
            self.load(username='real', replace=True)
        self.assertTrue(Company.objects.filter(name='Keep me').exists())
