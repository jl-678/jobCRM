from django.urls import path
from . import saved_views as views

app_name = 'exploring_contacts'
urlpatterns = [
    path('', views.ExploringContactsList.as_view(), name='list'),
    path('new/', views.SavedContactCreate.as_view(), name='create'),
    path('<uuid:pk>/', views.SavedContactDetail.as_view(), name='detail'),
    path('<uuid:pk>/edit/', views.SavedContactEdit.as_view(), name='edit'),
    path('<uuid:pk>/convert/', views.SavedContactConvert.as_view(), name='convert'),
    path('<uuid:pk>/dismiss/', views.SavedContactStatus.as_view(target_status='dismissed'), name='dismiss'),
    path('<uuid:pk>/restore/', views.SavedContactStatus.as_view(target_status='exploring'), name='restore'),
]
