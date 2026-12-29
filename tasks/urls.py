from django.urls import path
from . import views

app_name = 'tasks'
urlpatterns = [
    path('', views.TaskListView.as_view(), name='list'),
    path('new/', views.TaskCreateView.as_view(), name='create'),
    path('<uuid:pk>/', views.TaskDetailView.as_view(), name='detail'),
    path('<uuid:pk>/edit/', views.TaskUpdateView.as_view(), name='update'),
    path('<uuid:pk>/delete/', views.TaskDeleteView.as_view(), name='delete'),
    path('<uuid:pk>/cancel/', views.TaskTransitionView.as_view(status='cancelled'), name='cancel'),
    path('<uuid:pk>/complete/', views.TaskTransitionView.as_view(completed=True), name='complete'),
    path('<uuid:pk>/reopen/', views.TaskTransitionView.as_view(completed=False), name='reopen'),
]
