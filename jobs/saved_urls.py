from django.urls import path
from . import saved_views as views

app_name = 'exploring'
urlpatterns = [
    path('', views.ExploringList.as_view(), name='list'),
    path('new/', views.SavedCreate.as_view(), name='create'),
    path('<uuid:pk>/', views.SavedDetail.as_view(), name='detail'),
    path('<uuid:pk>/edit/', views.SavedEdit.as_view(), name='edit'),
    path('<uuid:pk>/dismiss/', views.SavedDismiss.as_view(), name='dismiss'),
    path('<uuid:pk>/restore/', views.SavedRestore.as_view(), name='restore'),
    path('<uuid:pk>/pursue/', views.SavedPursue.as_view(), name='pursue'),
]
