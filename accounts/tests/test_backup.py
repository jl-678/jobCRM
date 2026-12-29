import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from api.models import ApiToken
from core.backups import BackupBusy, BackupError


class BackupDownloadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser('backup-admin', password='test-only-password')
        cls.user = get_user_model().objects.create_user('backup-user', is_staff=True)

    def test_account_button_is_administrative_and_post_only(self):
        self.client.force_login(self.admin)
        with patch('accounts.views.download_available', return_value=True):
            response = self.client.get(reverse('accounts:detail'))
        self.assertContains(response, 'Download backup')
        self.assertContains(response, 'Includes every account and workspace')
        self.assertContains(response, f'action="{reverse("accounts:backup")}"')
        with patch('accounts.views.build_archive') as build:
            self.assertEqual(self.client.get(reverse('accounts:backup')).status_code, 405)
            build.assert_not_called()
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse('accounts:detail')), 'Download backup')
        with patch('accounts.views.build_archive') as build:
            self.assertEqual(self.client.post(reverse('accounts:backup')).status_code, 403)
            build.assert_not_called()

    def test_login_membership_and_csrf_are_required(self):
        url = reverse('accounts:backup')
        self.assertRedirects(self.client.post(url), '/login/?next=' + url)
        _, credential = ApiToken.issue(user=self.admin, name='Read only')
        self.assertEqual(self.client.post(url, HTTP_AUTHORIZATION='Bearer ' + credential).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        with patch('accounts.views.build_archive') as build:
            self.assertEqual(client.post(url).status_code, 403)
            build.assert_not_called()
        client.get(reverse('accounts:detail'))
        with patch('accounts.views.build_archive', side_effect=BackupBusy('Please try again shortly.')):
            response = client.post(url, HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)
        self.assertEqual(response.status_code, 302)
        self.admin.memberships.all().delete()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_streamed_attachment_closes_temporary_file(self):
        self.client.force_login(self.admin)
        with tempfile.TemporaryFile(mode='w+b') as archive:
            with patch('accounts.views.tempfile.TemporaryFile', return_value=archive), patch(
                'accounts.views.build_archive', side_effect=lambda stream, **kwargs: stream.write(b'complete archive')) as build:
                response = self.client.post(reverse('accounts:backup'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Content-Type'], 'application/gzip')
            self.assertIn('attachment; filename="jobcrm-backup-', response['Content-Disposition'])
            self.assertIn('.tar.gz', response['Content-Disposition'])
            self.assertIn('no-store', response['Cache-Control'])
            build.assert_called_once_with(archive, online=True)
            self.assertEqual(b''.join(response.streaming_content), b'complete archive')
            response.close()
            self.assertTrue(archive.closed)

    def test_busy_or_failed_backup_returns_no_partial_download(self):
        self.client.force_login(self.admin)
        for error in (BackupBusy('The database is busy. Please try again shortly.'), BackupError('A document references a missing file.')):
            with tempfile.TemporaryFile(mode='w+b') as archive:
                with patch('accounts.views.tempfile.TemporaryFile', return_value=archive), patch('accounts.views.build_archive', side_effect=error):
                    response = self.client.post(reverse('accounts:backup'), follow=True)
                self.assertContains(response, str(error))
                self.assertNotIn('Content-Disposition', response)
                self.assertTrue(archive.closed)

    def test_unsupported_storage_has_no_button_and_fails_safely(self):
        self.client.force_login(self.admin)
        with patch('accounts.views.download_available', return_value=False):
            self.assertNotContains(self.client.get(reverse('accounts:detail')), 'Download backup')
        with patch('core.backups.download_available', return_value=False):
            response = self.client.post(reverse('accounts:backup'), follow=True)
        self.assertContains(response, 'Backup downloads require SQLite and local file storage.')
