from django.urls import path

from . import views

app_name = 'outbound_email'
urlpatterns = [
    path('', views.EmailListView.as_view(), name='list'),
    path('test/', views.TestEmailView.as_view(), name='test'),
    path('compose/<uuid:contact_pk>/', views.ComposeView.as_view(), name='compose'),
    path('<uuid:pk>/', views.EmailDetailView.as_view(), name='detail'),
    path('<uuid:pk>/edit/', views.ComposeView.as_view(), name='edit'),
    path('<uuid:pk>/preview/', views.PreviewView.as_view(), name='preview'),
    path('<uuid:pk>/delete/', views.EmailDeleteView.as_view(), name='delete'),
    *[path(f'<uuid:pk>/{action}/', views.EmailActionView.as_view(), {'action': action}, name=action)
      for action in ('send', 'reconcile', 'recover', 'resolve', 'copy')],
]
