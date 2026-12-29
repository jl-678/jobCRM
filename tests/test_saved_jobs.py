from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, close_old_connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from activities.models import Activity
from companies.models import Company
from jobs.models import JobOpportunity, SavedJob
from jobs.saved_services import promote
from tasks.models import Task


class SavedJobTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('saver')
        cls.workspace = cls.user.memberships.get().workspace
        cls.other = get_user_model().objects.create_user('other-saver')
        cls.foreign = cls.other.memberships.get().workspace
        cls.company = Company.objects.create(workspace=cls.workspace, name='Existing')
        cls.foreign_company = Company.objects.create(workspace=cls.foreign, name='Foreign')

    def setUp(self):
        self.client.force_login(self.user)
        self.saved = SavedJob.objects.create(workspace=self.workspace, url='https://example.com/jobs/1')

    def pursue_data(self, **overrides):
        return {'url': self.saved.url, 'job_title': 'Engineer', 'company_name': 'New company',
                'create_company': 'on', **overrides}

    def test_url_only_and_no_business_side_effects(self):
        counts = [model.objects.count() for model in [Company, JobOpportunity, Activity, Task]]
        response = self.client.post(reverse('exploring:create'), {'url': 'https://example.com/jobs/2', 'workspace': self.foreign.pk})
        saved = SavedJob.objects.get(url='https://example.com/jobs/2')
        self.assertRedirects(response, saved.get_absolute_url())
        self.assertEqual(saved.workspace, self.workspace)
        self.assertEqual(counts, [model.objects.count() for model in [Company, JobOpportunity, Activity, Task]])

    def test_edit_and_invalid_urls(self):
        for url in ['bad', 'ftp://example.com/a', 'javascript:alert(1)', 'https://example.com:bad/job']:
            response = self.client.post(reverse('exploring:create'), {'url': url})
            self.assertEqual(response.status_code, 200)
            self.assertIn('url', response.context['form'].errors)
        response = self.client.post(reverse('exploring:edit', args=[self.saved.pk]), {
            'url': 'https://example.com/edited', 'company_name': 'Acme', 'job_title': 'Developer'})
        self.assertEqual(response.status_code, 302)
        self.saved.refresh_from_db()
        self.assertEqual((self.saved.company_name, self.saved.job_title), ('Acme', 'Developer'))

    def test_duplicates_across_statuses_and_edits(self):
        for status in SavedJob.Status.values:
            self.saved.status = status
            self.saved.save()
            response = self.client.post(reverse('exploring:create'), {'url': 'https://EXAMPLE.com:443/jobs/1#details'})
            self.assertRedirects(response, self.saved.get_absolute_url())
        second = SavedJob.objects.create(workspace=self.workspace, url='https://example.com/jobs/2')
        response = self.client.post(reverse('exploring:edit', args=[second.pk]), {'url': self.saved.url})
        self.assertRedirects(response, self.saved.get_absolute_url())
        second.refresh_from_db()
        self.assertTrue(second.url.endswith('/2'))
        with self.assertRaises(IntegrityError), transaction.atomic():
            SavedJob.objects.create(workspace=self.workspace, url=self.saved.url)

    def test_query_parameters_remain_distinct_and_workspace_scoped(self):
        for url in ['https://example.com/jobs?id=1', 'https://example.com/jobs?id=2']:
            self.assertEqual(self.client.post(reverse('exploring:create'), {'url': url}).status_code, 302)
        self.client.force_login(self.other)
        self.client.post(reverse('exploring:create'), {'url': self.saved.url})
        self.assertTrue(SavedJob.objects.filter(workspace=self.foreign, url=self.saved.url).exists())

    def test_isolation_and_dismissal(self):
        self.client.force_login(self.other)
        for route in ['detail', 'edit', 'pursue', 'dismiss', 'restore']:
            url = reverse('exploring:' + route, args=[self.saved.pk])
            response = self.client.get(url) if route == 'detail' else self.client.post(url, self.pursue_data())
            self.assertEqual(response.status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('exploring:dismiss', args=[self.saved.pk])).status_code, 405)
        self.client.post(reverse('exploring:dismiss', args=[self.saved.pk]))
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'dismissed')
        self.assertEqual(Company.objects.count(), 2)
        self.assertFalse(JobOpportunity.objects.exists())
        self.assertNotContains(self.client.get(reverse('exploring:list')), self.saved.url)
        self.assertContains(self.client.get(reverse('exploring:list') + '?status=dismissed'), self.saved.url)

    def test_restore_dismissed_opportunity(self):
        self.client.post(reverse('exploring:dismiss', args=[self.saved.pk]))
        url = reverse('exploring:restore', args=[self.saved.pk])
        dismissed = self.client.get(reverse('exploring:list'), {'status': 'dismissed'})
        self.assertContains(dismissed, f'action="{url}"')
        self.assertContains(dismissed, 'Restore to Exploring')
        self.assertEqual(self.client.get(url).status_code, 405)
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'dismissed')
        response = self.client.post(url, follow=True)
        self.assertRedirects(response, reverse('exploring:list'))
        self.assertContains(response, 'Saved opportunity restored to Exploring.')
        self.assertEqual(response.context['status'], 'dismissed')
        self.assertNotContains(response, self.saved.url)
        self.assertContains(self.client.get(reverse('exploring:list'), {'status': 'exploring'}), self.saved.url)
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'exploring')
        self.assertNotContains(self.client.get(reverse('exploring:list'), {'status': 'dismissed'}), self.saved.url)
        self.assertEqual(Company.objects.count(), 2)
        for model in [JobOpportunity, Activity, Task]:
            self.assertFalse(model.objects.exists())

    def test_restore_does_not_change_other_statuses(self):
        url = reverse('exploring:restore', args=[self.saved.pk])
        for status in ['exploring', 'promoted']:
            SavedJob.objects.filter(pk=self.saved.pk).update(status=status)
            self.saved.refresh_from_db()
            updated_at = self.saved.updated_at
            response = self.client.post(url, follow=True)
            self.assertContains(response, 'Only dismissed opportunities can be restored.')
            self.saved.refresh_from_db()
            self.assertEqual(self.saved.status, status)
            self.assertEqual(self.saved.updated_at, updated_at)
            self.assertNotContains(self.client.get(reverse('exploring:list'), {'status': status}), f'action="{url}"')

    def test_restore_requires_login_and_csrf(self):
        from django.test import Client

        url = reverse('exploring:restore', args=[self.saved.pk])
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.user)
        self.assertEqual(secure.post(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(url).status_code, 302)

    def test_reporting_unchanged(self):
        response = self.client.get(reverse('dashboard:today'))
        self.assertEqual(response.context['active_job_count'], 0)
        self.assertNotContains(self.client.get(reverse('jobs:list')), self.saved.url)
        self.assertFalse(Activity.objects.exists())
        self.assertFalse(Task.objects.exists())

    def test_review_and_confirmation_with_existing_company(self):
        url = reverse('exploring:pursue', args=[self.saved.pk])
        response = self.client.get(url)
        self.assertContains(response, 'Existing')
        self.assertNotContains(response, '>Foreign<')
        self.assertFalse(JobOpportunity.objects.exists())
        response = self.client.post(url, self.pursue_data(create_company='', company=self.foreign_company.pk))
        self.assertEqual(response.status_code, 200)
        self.assertIn('company', response.context['form'].errors)
        response = self.client.post(url, self.pursue_data(create_company='', company=self.company.pk))
        job = JobOpportunity.objects.get()
        self.assertRedirects(response, job.get_absolute_url())
        self.assertEqual(job.company, self.company)
        self.assertEqual(Company.objects.count(), 2)

    def test_new_company_promotion_and_repeated_submission(self):
        url = reverse('exploring:pursue', args=[self.saved.pk])
        self.client.post(url, self.pursue_data())
        self.client.post(url, self.pursue_data())
        self.saved.refresh_from_db()
        job = JobOpportunity.objects.get()
        self.assertEqual(job.company.name, 'New company')
        self.assertEqual(job.status, 'identified')
        self.assertIsNone(job.date_applied)
        self.assertEqual(job.job_url, self.saved.url)
        self.assertEqual(self.saved.status, 'promoted')
        self.assertEqual(self.saved.promoted_job, job)
        self.assertIsNotNone(self.saved.promoted_at)
        self.assertEqual(self.saved.job_title, '')  # original metadata retained
        self.assertNotContains(self.client.get(reverse('exploring:list')), self.saved.url)
        self.assertFalse(Activity.objects.exists())
        self.assertFalse(Task.objects.exists())
        job.delete()
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'promoted')
        self.assertContains(self.client.get(self.saved.get_absolute_url()), 'Linked job deleted')

    def test_existing_job_requires_explicit_link_and_stays_unchanged(self):
        job = JobOpportunity.objects.create(workspace=self.workspace, company=self.company,
                                            title='Already applied', job_url=self.saved.url, status='applied')
        url = reverse('exploring:pursue', args=[self.saved.pk])
        response = self.client.post(url, self.pursue_data())
        self.assertContains(response, 'already exists')
        self.assertEqual(Company.objects.count(), 2)
        response = self.client.post(url, {'url': self.saved.url, 'existing_job': job.pk})
        self.assertRedirects(response, job.get_absolute_url())
        job.refresh_from_db()
        self.assertEqual((job.title, job.status), ('Already applied', 'applied'))
        self.assertEqual(JobOpportunity.objects.count(), 1)
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.promoted_job, job)

    def test_foreign_and_nonmatching_job_cannot_be_linked(self):
        for workspace, url in [(self.foreign, self.saved.url), (self.workspace, 'https://example.com/other')]:
            job = JobOpportunity.objects.create(workspace=workspace, title='No', job_url=url)
            response = self.client.post(reverse('exploring:pursue', args=[self.saved.pk]), self.pursue_data(existing_job=job.pk))
            self.assertIn('existing_job', response.context['form'].errors)
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'exploring')

    def test_missing_information_and_existing_company_name(self):
        url = reverse('exploring:pursue', args=[self.saved.pk])
        for data in [{'url': self.saved.url}, self.pursue_data(company_name='  existing  ')]:
            response = self.client.post(url, data)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
        self.assertFalse(JobOpportunity.objects.exists())
        self.assertEqual(Company.objects.count(), 2)

    def test_failed_promotion_rolls_back_and_can_retry(self):
        url = reverse('exploring:pursue', args=[self.saved.pk])
        with patch('jobs.models.JobOpportunity.save', side_effect=IntegrityError('failure')):
            response = self.client.post(url, self.pursue_data())
        self.assertEqual(response.status_code, 200)
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'exploring')
        self.assertFalse(Company.objects.filter(name='New company').exists())
        self.assertFalse(JobOpportunity.objects.exists())
        self.assertEqual(self.client.post(url, self.pursue_data()).status_code, 302)

    def test_stale_edit_cannot_undo_promotion(self):
        from jobs.saved_views import SavedFormMixin
        original = SavedFormMixin.form_valid

        def concurrent_promotion(view, form):
            promote(saved=self.saved, data={
                'url': self.saved.url, 'job_title': 'Engineer',
                'company_name': 'New company', 'create_company': True,
            })
            return original(view, form)

        with patch.object(SavedFormMixin, 'form_valid', concurrent_promotion):
            response = self.client.post(reverse('exploring:edit', args=[self.saved.pk]), {
                'url': 'https://example.com/stale', 'job_title': 'Stale edit',
            })
        self.assertRedirects(response, self.saved.get_absolute_url())
        self.saved.refresh_from_db()
        self.assertEqual(self.saved.status, 'promoted')
        self.assertEqual(self.saved.url, 'https://example.com/jobs/1')
        self.assertIsNotNone(self.saved.promoted_job_id)

    def test_authentication_and_csrf(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse('exploring:list')).status_code, 302)
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('exploring:create'), {'url': self.saved.url}).status_code, 403)


    def test_notes_create_edit_and_promote(self):
        self.client.post(reverse('exploring:create'), {
            'url': 'https://example.com/notes', 'notes': 'First line\nSecond line',
        })
        saved = SavedJob.objects.get(url='https://example.com/notes')
        self.assertEqual(saved.notes, 'First line\nSecond line')
        self.client.post(reverse('exploring:edit', args=[saved.pk]), {
            'url': saved.url, 'notes': 'Updated notes <script>alert(1)</script>',
        })
        saved.refresh_from_db()
        self.assertTrue(saved.notes.startswith('Updated notes'))
        self.assertContains(self.client.get(saved.get_absolute_url()), '&lt;script&gt;')
        self.assertContains(self.client.get(reverse('exploring:list')), '&lt;script&gt;')
        self.client.post(reverse('exploring:pursue', args=[saved.pk]), {
            'url': saved.url, 'job_title': 'Engineer', 'company': self.company.pk,
            'notes': 'Reviewed notes',
        })
        saved.refresh_from_db()
        self.assertEqual(saved.promoted_job.notes, 'Reviewed notes')
        self.assertTrue(saved.notes.startswith('Updated notes'))

    def test_link_preserves_existing_job_notes(self):
        job = JobOpportunity.objects.create(workspace=self.workspace, title='Existing',
                                            job_url=self.saved.url, notes='Original job notes')
        self.client.post(reverse('exploring:pursue', args=[self.saved.pk]), {
            'url': self.saved.url, 'existing_job': job.pk, 'notes': 'Saved notes',
        })
        job.refresh_from_db()
        self.assertEqual(job.notes, 'Original job notes')

    def test_sort_columns_and_directions(self):
        self.saved.company_name = 'zebra'
        self.saved.job_title = 'Zulu'
        self.saved.notes = 'Zulu'
        self.saved.save()
        first = SavedJob.objects.create(workspace=self.workspace, company_name='Alpha',
            job_title='Alpha', url='https://example.com/jobs/0', notes='Alpha')
        url = reverse('exploring:list')
        self.assertEqual(list(self.client.get(url).context['object_list']), [first, self.saved])
        for column in ['company', 'title', 'url', 'notes']:
            for descending in [False, True]:
                sort = ('-' if descending else '') + column
                response = self.client.get(url, {'sort': sort})
                expected = [self.saved, first] if descending else [first, self.saved]
                self.assertEqual(list(response.context['object_list']), expected)
                self.assertContains(response, 'aria-sort="descending"' if descending else 'aria-sort="ascending"')
                self.assertContains(response, '<table')
        self.assertEqual(list(self.client.get(url, {'sort': 'invalid'}).context['object_list']), [self.saved, first])

    def test_sort_persists_across_login_and_is_personal(self):
        url = reverse('exploring:list')
        self.client.get(url, {'sort': '-title'})
        self.client.logout()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).context['sort'], '-title')
        self.assertEqual(self.client.get(url, {'status': 'dismissed'}).context['sort'], '-title')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).context['sort'], 'company')

    def test_sort_links_preserve_status_and_pagination(self):
        for i in range(26):
            SavedJob.objects.create(workspace=self.workspace, url=f'https://example.com/p/{i}',
                                    company_name=f'Company {i:02}', status='dismissed')
        response = self.client.get(reverse('exploring:list'), {'sort': '-company', 'status': 'dismissed'})
        self.assertContains(response, '?status=dismissed&amp;sort=-company&amp;page=2')
        self.assertContains(response, '?status=dismissed&amp;sort=company')
        next_page = self.client.get(reverse('exploring:list'), {'page': 2, 'status': 'dismissed'})
        self.assertEqual(next_page.context['sort'], '-company')
        self.assertEqual(next_page.context['object_list'][0].company_name, 'Company 00')


    def test_exploring_interest_create_edit_and_promotion(self):
        self.assertEqual(self.saved.interest, 'medium')
        self.client.post(reverse('exploring:create'), {
            'url': 'https://example.com/interest', 'interest': 'high',
        })
        saved = SavedJob.objects.get(url='https://example.com/interest')
        self.assertEqual(saved.interest, 'high')
        self.client.post(reverse('exploring:edit', args=[saved.pk]), {
            'url': saved.url, 'interest': 'low',
        })
        saved.refresh_from_db()
        self.assertEqual(saved.interest, 'low')
        response = self.client.post(reverse('exploring:edit', args=[saved.pk]), {
            'url': saved.url, 'interest': 'urgent',
        })
        self.assertIn('interest', response.context['form'].errors)
        self.client.post(reverse('exploring:pursue', args=[saved.pk]), {
            'url': saved.url, 'job_title': 'Engineer', 'company': self.company.pk,
            'interest': 'high',
        })
        saved.refresh_from_db()
        self.assertEqual(saved.interest, 'low')
        self.assertEqual(saved.promoted_job.interest, 'low')

    def test_interest_sort_uses_rank_and_remembers_choice(self):
        high = SavedJob.objects.create(workspace=self.workspace, url='https://example.com/high', interest='high')
        low = SavedJob.objects.create(workspace=self.workspace, url='https://example.com/low', interest='low')
        url = reverse('exploring:list')
        response = self.client.get(url, {'sort': 'interest'})
        self.assertEqual(list(response.context['object_list']), [high, self.saved, low])
        self.assertContains(response, 'sort=-interest')
        self.assertEqual(list(self.client.get(url, {'sort': '-interest'}).context['object_list']), [low, self.saved, high])
        self.client.logout()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).context['sort'], '-interest')

    def test_listing_uses_short_link_label(self):
        response = self.client.get(reverse('exploring:list'))
        self.assertContains(response, f'href="{self.saved.url}" target="_blank" rel="noopener noreferrer">Link</a>', html=False)
        self.assertNotContains(response, f'>{self.saved.url}</a>')


class ConcurrentPromotionTests(TransactionTestCase):
    def test_simultaneous_promotion_and_retry_create_one_job(self):
        user = get_user_model().objects.create_user('concurrent-saver')
        workspace = user.memberships.get().workspace
        saved = SavedJob.objects.create(workspace=workspace, url='https://example.com/concurrent')
        data = {'url': saved.url, 'job_title': 'Engineer', 'company_name': 'Concurrent', 'create_company': True}

        barrier = Barrier(2)

        def attempt(_):
            close_old_connections()
            try:
                current = SavedJob.objects.get(pk=saved.pk)
                barrier.wait(timeout=10)
                return promote(saved=current, data=data).pk
            except OperationalError:
                return None  # SQLite can reject contention; the user can safely retry.
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(attempt, range(2)))
        # Retry after contention, including stale form submissions.
        promote(saved=saved, data=data)
        promote(saved=saved, data=data)
        self.assertEqual(JobOpportunity.objects.count(), 1)
        self.assertEqual(Company.objects.filter(name='Concurrent').count(), 1)
        saved.refresh_from_db()
        self.assertEqual(saved.promoted_job, JobOpportunity.objects.get())
