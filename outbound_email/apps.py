from django.apps import AppConfig


class OutboundEmailConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'outbound_email'
    verbose_name = 'Outbound email'
