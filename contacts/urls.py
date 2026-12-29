from django.urls import path
from . import views

app_name = "contacts"
urlpatterns = [
    path("", views.ContactListView.as_view(), name="list"),
    path("new/", views.ContactCreateView.as_view(), name="create"),
    path("<uuid:pk>/", views.ContactDetailView.as_view(), name="detail"),
    path("<uuid:pk>/activities/", views.ContactActivityHistoryView.as_view(), name="activity_history"),
    path("<uuid:pk>/edit/", views.ContactUpdateView.as_view(), name="update"),
    path("<uuid:pk>/delete/", views.ContactDeleteView.as_view(), name="delete"),
]
