from django.contrib import messages
from django.contrib.auth import logout
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic import TemplateView

from accounts.forms import RecoveryConfirmForm, RecoveryUploadForm
from core.mixins import WorkspaceRequiredMixin
from core.backups import BackupError
from core.recovery import (RecoveryError, apply_upload, cancel_upload, load_upload, stage_upload)
from core.recovery_lock import RecoveryUnavailable


class RecoveryAdminMixin(WorkspaceRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and (not request.user.is_active or not request.user.is_superuser):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class RecoveryUploadView(RecoveryAdminMixin, TemplateView):
    template_name = 'accounts/recovery_upload.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault('form', RecoveryUploadForm())
        return context

    def post(self, request, *args, **kwargs):
        form = RecoveryUploadForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                pending = stage_upload(form.cleaned_data['backup'], user=request.user, workspace=self.workspace)
            except RecoveryError as error:
                form.add_error('backup', str(error))
            else:
                return redirect('accounts:recovery_review', recovery_id=pending['id'])
        return self.render_to_response(self.get_context_data(form=form))


class RecoveryReviewView(RecoveryAdminMixin, TemplateView):
    template_name = 'accounts/recovery_review.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        _, pending = load_upload(self.kwargs['recovery_id'], user=self.request.user, workspace=self.workspace)
        context['pending'] = pending
        context.setdefault('form', RecoveryConfirmForm(user=self.request.user, initial={'recovery_id': pending['id']}))
        return context

    def get(self, request, *args, **kwargs):
        try:
            return super().get(request, *args, **kwargs)
        except RecoveryError as error:
            messages.error(request, str(error))
            return redirect('accounts:recovery_upload')


class RecoveryConfirmView(RecoveryAdminMixin, View):
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        form = RecoveryConfirmForm(request.POST, user=request.user)
        # Resolve the server-side upload independently of password validation.
        try:
            _, pending = load_upload(request.POST.get('recovery_id', ''), user=request.user, workspace=self.workspace)
        except RecoveryError as error:
            messages.error(request, str(error))
            return redirect('accounts:recovery_upload')
        if form.is_valid():
            try:
                identifier = apply_upload(form.cleaned_data['recovery_id'], user=request.user, workspace=self.workspace)
            except BackupError as error:
                form.add_error(None, str(error))
            except RecoveryUnavailable as error:
                return HttpResponse(str(error), status=503, content_type='text/plain')
            except (OSError, ValueError, KeyError):
                form.add_error(None, 'Recovery could not be prepared. Upload the backup again or use the server recovery procedure.')
            else:
                logout(request)
                messages.success(request, f'Recovery complete. Sign in using an account from the backup. A safety backup was saved on the server (recovery ID {identifier}).')
                return redirect('accounts:login')
        return render(request, 'accounts/recovery_review.html', {'form': form, 'pending': pending})


class RecoveryCancelView(RecoveryAdminMixin, View):
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        try:
            cancel_upload(kwargs['recovery_id'], user=request.user, workspace=self.workspace)
        except RecoveryError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, 'Recovery upload removed. Current data was not changed.')
        return redirect('accounts:detail')
