import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.recovery import RecoveryError


class RecoveryViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser('restore-admin', password='test-password')
        cls.other = get_user_model().objects.create_user('ordinary-owner', is_staff=True)
        cls.identifier = uuid.uuid4()

    def setUp(self):
        self.client.force_login(self.admin)
        self.pending = {'id': str(self.identifier), 'metadata': {'created_at': '2026-12-07', 'application_version': 'test', 'record_counts': {}}, 'administrators': ['restored-admin']}

    def test_recovery_requires_administrator_and_csrf(self):
        self.client.force_login(self.other)
        for name in ('accounts:recovery_upload', 'accounts:recovery_confirm'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        for name in ('accounts:recovery_upload', 'accounts:recovery_confirm'):
            with patch('accounts.recovery_views.stage_upload') as stage, patch('accounts.recovery_views.apply_upload') as apply:
                self.assertEqual(client.post(reverse(name)).status_code, 403)
                stage.assert_not_called()
                apply.assert_not_called()
        self.client.logout()
        self.assertEqual(self.client.get(reverse('accounts:recovery_upload')).status_code, 302)

    def test_upload_only_previews_and_does_not_restore(self):
        upload = SimpleUploadedFile('backup.tar.gz', b'archive handled by mocked validator')
        with patch('accounts.recovery_views.stage_upload', return_value=self.pending) as stage, patch('accounts.recovery_views.apply_upload') as apply:
            response = self.client.post(reverse('accounts:recovery_upload'), {'backup': upload})
            self.assertRedirects(response, reverse('accounts:recovery_review', args=[self.identifier]), fetch_redirect_response=False)
            stage.assert_called_once()
            apply.assert_not_called()
        with patch('accounts.recovery_views.load_upload', return_value=(None, self.pending)):
            self.assertContains(self.client.get(reverse('accounts:recovery_review', args=[self.identifier])), 'Restore this backup')

    def test_confirmation_needs_current_password_and_explicit_checkbox(self):
        for data in ({'password': 'wrong', 'confirm_restore': 'on'}, {'password': 'test-password'}):
            with patch('accounts.recovery_views.load_upload', return_value=(None, self.pending)), patch('accounts.recovery_views.apply_upload') as apply:
                response = self.client.post(reverse('accounts:recovery_confirm'), {'recovery_id': self.identifier, **data})
                self.assertEqual(response.status_code, 200)
                apply.assert_not_called()
        self.assertEqual(self.client.get(reverse('accounts:recovery_confirm')).status_code, 405)

    def test_success_logs_out_and_expired_or_unowned_upload_cannot_apply(self):
        with patch('accounts.recovery_views.load_upload', return_value=(None, self.pending)), patch('accounts.recovery_views.apply_upload', return_value=str(self.identifier)):
            response = self.client.post(reverse('accounts:recovery_confirm'), {'recovery_id': self.identifier, 'password': 'test-password', 'confirm_restore': 'on'})
        self.assertRedirects(response, reverse('accounts:login'))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.client.force_login(self.admin)
        with patch('accounts.recovery_views.load_upload', side_effect=RecoveryError('Upload expired.')), patch('accounts.recovery_views.apply_upload') as apply:
            self.assertEqual(self.client.post(reverse('accounts:recovery_confirm'), {'recovery_id': self.identifier}).status_code, 302)
            apply.assert_not_called()

    @override_settings(BACKUP_UPLOAD_MAX_BYTES=3)
    def test_oversized_upload_is_rejected_before_staging(self):
        with patch('accounts.recovery_views.stage_upload') as stage:
            response = self.client.post(reverse('accounts:recovery_upload'), {'backup': SimpleUploadedFile('large.tar.gz', b'1234')})
        self.assertContains(response, 'exceeds the configured upload size limit')
        stage.assert_not_called()
