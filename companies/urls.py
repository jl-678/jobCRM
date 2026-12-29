from django.urls import path
from . import views

app_name = "companies"
urlpatterns = [
    path("", views.CompanyListView.as_view(), name="list"),
    path("new/", views.CompanyCreateView.as_view(), name="create"),
    path("<uuid:pk>/", views.CompanyDetailView.as_view(), name="detail"),
    path("<uuid:pk>/activities/", views.CompanyActivityHistoryView.as_view(), name="activity_history"),
    path("<uuid:pk>/edit/", views.CompanyUpdateView.as_view(), name="update"),
    path("<uuid:pk>/delete/", views.CompanyDeleteView.as_view(), name="delete"),
]
