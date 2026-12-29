import json
from smtplib import SMTPResponseException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.mail import send_mail


class DeliveryError(Exception):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def send(channel, preferences, title, message, path=''):
    url = settings.APP_BASE_URL.rstrip('/') + path if settings.APP_BASE_URL else ''
    if channel == 'email':
        if not preferences.email_enabled or not preferences.email_address:
            raise DeliveryError('Email is disabled or missing an address.')
        try:
            accepted = send_mail(title, message + (f'\n\nOpen task: {url}' if url else ''), settings.DEFAULT_FROM_EMAIL,
                      [preferences.email_address], fail_silently=False)
            if accepted != 1:
                raise DeliveryError('Email provider did not accept the message.', retryable=True)
        except SMTPResponseException as exc:
            raise DeliveryError(f'Email provider returned SMTP {exc.smtp_code}.', retryable=400 <= exc.smtp_code < 500)
        except DeliveryError:
            raise
        except Exception:
            # Do not persist provider responses: they can contain credentials or personal data.
            raise DeliveryError('Email provider rejected or could not accept the message.', retryable=True)
    elif channel == 'pushover':
        if not preferences.pushover_enabled or not preferences.pushover_user_key or not settings.PUSHOVER_APP_TOKEN:
            raise DeliveryError('Pushover is disabled or missing credentials.')
        data = dict(token=settings.PUSHOVER_APP_TOKEN, user=preferences.pushover_user_key,
                    title=title[:250], message=message[:1024], priority=0)
        if url:
            data.update(url=url, url_title='Open task')
        request = Request('https://api.pushover.net/1/messages.json', data=urlencode(data).encode())
        try:
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
            if result.get('status') != 1:
                raise DeliveryError('Pushover rejected the message. Check credentials and quota.')
        except HTTPError as exc:
            raise DeliveryError(f'Pushover returned HTTP {exc.code}.', retryable=exc.code >= 500)
        except (URLError, TimeoutError, OSError, ValueError):
            raise DeliveryError('Pushover connection failed.', retryable=True)
    else:
        raise DeliveryError('Unknown notification channel.')
