from django.urls import path
from . import views

app_name = 'activities'
urlpatterns = [
    path('', views.ActivityListView.as_view(), name='list'),
    path('new/', views.ActivityCreateView.as_view(), name='create'),
    path('<uuid:pk>/', views.ActivityDetailView.as_view(), name='detail'),
    path('<uuid:pk>/edit/', views.ActivityUpdateView.as_view(), name='update'),
    path('<uuid:pk>/delete/', views.ActivityDeleteView.as_view(), name='delete'),
]
