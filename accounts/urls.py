from django.urls import path

from .views import AccountView, BackupDownloadView, SignInView, SignOutView
from .recovery_views import RecoveryCancelView, RecoveryConfirmView, RecoveryReviewView, RecoveryUploadView

app_name = "accounts"
urlpatterns = [
    path("login/", SignInView.as_view(), name="login"),
    path("logout/", SignOutView.as_view(), name="logout"),
    path("account/", AccountView.as_view(), name="detail"),
    path("account/backup/", BackupDownloadView.as_view(), name="backup"),
    path("account/recovery/", RecoveryUploadView.as_view(), name="recovery_upload"),
    path("account/recovery/review/<uuid:recovery_id>/", RecoveryReviewView.as_view(), name="recovery_review"),
    path("account/recovery/confirm/", RecoveryConfirmView.as_view(), name="recovery_confirm"),
    path("account/recovery/cancel/<uuid:recovery_id>/", RecoveryCancelView.as_view(), name="recovery_cancel"),
]
