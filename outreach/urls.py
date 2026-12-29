from django.urls import path
from . import views

app_name = 'outreach'
urlpatterns = [
    path('<uuid:pk>/', views.SequenceDetailView.as_view(), name='detail'),
    path('<uuid:pk>/status/', views.SequenceStatusView.as_view(), name='status'),
    path('<uuid:pk>/follow-up/<str:stage>/', views.FollowUpCreateView.as_view(), name='follow_up'),
]
