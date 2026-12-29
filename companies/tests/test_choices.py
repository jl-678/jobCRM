from django.contrib.auth import get_user_model
from django.test import TestCase

from activities.forms import ActivityCreateForm, ActivityForm
from companies.models import Company
from contacts.forms import ContactCreateForm, ContactForm
from core.engagements import RelationshipFilterForm
from jobs.forms import JobCreateForm, JobForm
from jobs.models import JobOpportunity, SavedJob
from jobs.saved_forms import PromotionForm
from tasks.forms import TaskForm


class CompanyChoiceOrderingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('company-choices-owner')
        cls.workspace = cls.user.memberships.get().workspace
        # Creation order and capitalization must not control dropdown order.
        cls.companies = [Company.objects.create(workspace=cls.workspace, name=name)
                         for name in ('zebra', 'alpha', 'Bravo', 'delta', 'CHARLIE')]
        other = get_user_model().objects.create_user('company-choices-other')
        cls.foreign_company = Company.objects.create(workspace=other.memberships.get().workspace, name='AAA private')

    def test_all_company_selectors_are_alphabetical_and_workspace_scoped(self):
        expected = ['alpha', 'Bravo', 'CHARLIE', 'delta', 'zebra']
        forms = [
            ContactForm(workspace=self.workspace), ContactCreateForm(workspace=self.workspace),
            JobForm(workspace=self.workspace), JobCreateForm(workspace=self.workspace),
            ActivityForm(workspace=self.workspace, user=self.user),
            ActivityCreateForm(workspace=self.workspace, user=self.user),
            TaskForm(workspace=self.workspace, user=self.user),
            RelationshipFilterForm(workspace=self.workspace),
            PromotionForm(workspace=self.workspace, matches=JobOpportunity.objects.none(),
                          instance=SavedJob(workspace=self.workspace, url='https://example.com/job')),
        ]
        for form in forms:
            with self.subTest(form=type(form).__name__):
                labels = [label for value, label in form.fields['company'].choices if value]
                self.assertEqual(labels, expected)
                self.assertNotIn(self.foreign_company.name, str(form['company']))
        # Editing a company must not move its name to the start of a dropdown.
        self.companies[0].notes = 'Recently edited'
        self.companies[0].save()
        form = ContactForm(workspace=self.workspace, initial={'company': self.companies[0].pk})
        self.assertEqual([label for value, label in form.fields['company'].choices if value], expected)
