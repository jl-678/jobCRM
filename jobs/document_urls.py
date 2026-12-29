from django.urls import path
from .views import DocumentDownloadView, DocumentDeleteView, DocumentPreviewView, DocumentUpdateView

app_name = 'documents'
urlpatterns = [
    path("<uuid:pk>/view/", DocumentPreviewView.as_view(), name="view"),
    path('<uuid:pk>/download/', DocumentDownloadView.as_view(), name='download'),
    path('<uuid:pk>/edit/', DocumentUpdateView.as_view(), name='update'),
    path('<uuid:pk>/delete/', DocumentDeleteView.as_view(), name='delete'),
]
