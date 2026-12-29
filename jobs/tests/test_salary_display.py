from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from jobs.models import JobOpportunity


class SalaryDisplayTests(SimpleTestCase):
    def test_formats(self):
        for low, high, currency, expected in (
                ('118000', '136000', 'USD', '$118,000 – $136,000'), ('90000', None, 'EUR', 'EUR 90,000 or more'),
                (None, '80000', 'USD', 'Up to $80,000'), ('75000', '75000', 'USD', '$75,000'),
                ('45.50', '60', 'USD', '$45.50 – $60'), ('0', '10', 'USD', '$0 – $10'), (None, None, 'USD', '')):
            with self.subTest(expected=expected):
                job = JobOpportunity(currency=currency, salary_min=low and Decimal(low), salary_max=high and Decimal(high))
                self.assertEqual(job.salary_display, expected)


class SalaryPageTests(TestCase):
    def test_job_page(self):
        user = get_user_model().objects.create_user('pay')
        self.client.force_login(user)
        workspace = user.memberships.get().workspace
        paid = JobOpportunity.objects.create(workspace=workspace, title='Paid', salary_min=118000, salary_max=136000)
        self.assertContains(self.client.get(paid.get_absolute_url()), '$118,000 – $136,000')
        unknown = JobOpportunity.objects.create(workspace=workspace, title='Unknown pay')
        self.assertContains(self.client.get(unknown.get_absolute_url()), 'Annual base salary')
