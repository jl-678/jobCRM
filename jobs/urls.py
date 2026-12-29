from django.urls import path
from . import views

app_name = 'jobs'
urlpatterns = [
    path('', views.JobListView.as_view(), name='list'),
    path('new/', views.JobCreateView.as_view(), name='create'),
    path('<uuid:pk>/', views.JobDetailView.as_view(), name='detail'),
    path('<uuid:pk>/activities/', views.JobActivityHistoryView.as_view(), name='activity_history'),
    path('<uuid:pk>/edit/', views.JobUpdateView.as_view(), name='update'),
    path('<uuid:pk>/delete/', views.JobDeleteView.as_view(), name='delete'),
    path('<uuid:pk>/status/', views.JobStatusView.as_view(), name='status'),
    path('<uuid:job_pk>/contacts/add/', views.JobContactCreateView.as_view(), name='contact_add'),
    path('<uuid:job_pk>/contacts/<uuid:pk>/edit/', views.JobContactUpdateView.as_view(), name='contact_update'),
    path('<uuid:job_pk>/contacts/<uuid:pk>/delete/', views.JobContactDeleteView.as_view(), name='contact_delete'),
    path('<uuid:job_pk>/documents/upload/', views.DocumentUploadView.as_view(), name='document_upload'),
]
