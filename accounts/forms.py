from django import forms
from django.conf import settings


class RecoveryUploadForm(forms.Form):
    backup = forms.FileField(label='Backup archive', help_text='Choose a .tar.gz file created by Download backup.',
                             widget=forms.ClearableFileInput(attrs={'accept': '.tar.gz,.tgz'}))

    def clean_backup(self):
        upload = self.cleaned_data['backup']
        if upload.size > settings.BACKUP_UPLOAD_MAX_BYTES:
            raise forms.ValidationError('The backup exceeds the configured upload size limit.')
        return upload


class RecoveryConfirmForm(forms.Form):
    recovery_id = forms.UUIDField(widget=forms.HiddenInput)
    password = forms.CharField(label='Your current administrator password', strip=False,
                               widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}))
    confirm_restore = forms.BooleanField(label='Replace all current accounts, workspaces, records, and uploaded files with this backup.')

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        value = self.cleaned_data['password']
        if not self.user.check_password(value):
            raise forms.ValidationError('Your current password could not be verified.')
        return value
