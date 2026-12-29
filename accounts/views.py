from django.contrib.auth.views import LoginView, LogoutView
from django.views.generic import TemplateView
from django.contrib import messages
from django.shortcuts import redirect
from django.core.exceptions import PermissionDenied
from django.http import FileResponse
from django.views import View
from django.utils import timezone
import tempfile

from core.backups import BackupError, build_archive, download_available

from notifications.forms import PreferencesForm
from notifications.models import Delivery, NotificationPreferences
from notifications.channels import send, DeliveryError

from core.mixins import WorkspaceRequiredMixin
from outbound_email.services import configuration_context


class SignInView(LoginView):
    template_name = "registration/login.html"


class SignOutView(LogoutView):
    pass


class AccountView(WorkspaceRequiredMixin, TemplateView):
    template_name = "accounts/detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        preferences = NotificationPreferences.objects.filter(user=self.request.user).first()
        if 'notification_form' not in context:
            context['notification_form'] = PreferencesForm(instance=preferences or NotificationPreferences(
                user=self.request.user, email_address=self.request.user.email))
        context['deliveries'] = Delivery.objects.filter(recipient=self.request.user, task__workspace=self.workspace).select_related('task').order_by('-scheduled_at')[:20]
        context.update(configuration_context())
        context['backup_download_available'] = download_available()
        return context

    def post(self, request, *args, **kwargs):
        preferences = NotificationPreferences.objects.filter(user=request.user).first() or NotificationPreferences(user=request.user)
        form = PreferencesForm(request.POST, instance=preferences)
        if form.is_valid():
            preferences = form.save()
            action = request.POST.get('action', 'save')
            if action in ['test_email', 'test_pushover']:
                try:
                    send(action.removeprefix('test_'), preferences, 'JobCRM test notification', 'Your task notification channel is working.')
                except DeliveryError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, 'Test notification accepted by the provider.')
            else:
                messages.success(request, 'Notification preferences saved.')
            return redirect('accounts:detail')
        return self.render_to_response(self.get_context_data(notification_form=form))


class BackupDownloadView(WorkspaceRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        # Full database archives contain every workspace and credential hashes.
        if not request.user.is_active or not request.user.is_superuser:
            raise PermissionDenied
        archive = None
        try:
            archive = tempfile.TemporaryFile(mode='w+b', prefix='jobcrm-download-')
            build_archive(archive, online=True)
            archive.seek(0)
            stamp = timezone.now().strftime('%Y%m%dT%H%M%SZ')
            response = FileResponse(archive, as_attachment=True,
                filename=f'jobcrm-backup-{stamp}.tar.gz', content_type='application/gzip')
            response['Cache-Control'] = 'private, no-store'
            return response
        except (BackupError, OSError) as error:
            if archive is not None:
                archive.close()
            message = str(error) if isinstance(error, BackupError) else 'The backup download could not be created. Check temporary storage and try again.'
            messages.error(request, message)
            return redirect('accounts:detail')
        except Exception:
            if archive is not None:
                archive.close()
            raise
