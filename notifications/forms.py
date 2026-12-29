from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import forms
from django.conf import settings
from .models import NotificationPreferences


class PreferencesForm(forms.ModelForm):
    class Meta:
        model = NotificationPreferences
        exclude = ['user']
        widgets = {
            'reminder_time': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'pushover_user_key': forms.PasswordInput(render_value=True),
        }
        labels = {'reminder_days': 'Default reminder (days before due date)', 'timezone': 'Timezone (e.g. America/New_York)'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-check-input' if isinstance(field.widget, forms.CheckboxInput) else 'form-control'
        self.fields['pushover_user_key'].help_text = 'Your personal user key from pushover.net. The server application token is configured separately.'

    def clean_timezone(self):
        value = self.cleaned_data['timezone']
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise forms.ValidationError('Enter a valid timezone, such as America/New_York.')
        return value

    def clean(self):
        data = super().clean()
        if data.get('email_enabled') and not data.get('email_address'):
            self.add_error('email_address', 'Enter an email address to enable email reminders.')
        if data.get('pushover_enabled'):
            if not data.get('pushover_user_key'):
                self.add_error('pushover_user_key', 'Enter your Pushover user key.')
            if not settings.PUSHOVER_APP_TOKEN:
                self.add_error('pushover_enabled', 'The server needs PUSHOVER_APP_TOKEN configured first.')
        return data
