from core.health import health
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("api/v1/", include("api.urls")),
    path("health/", health, name="health"),
    path("admin/", admin.site.urls),
    path("", include("accounts.urls")),
    path("", include("dashboard.urls")),
    path("companies/", include("companies.urls")),
    path("contacts/", include("contacts.urls")),
    path("documents/", include("jobs.document_urls")),
    path("exploring/contacts/", include("contacts.saved_urls")),
    path("exploring/", include("jobs.saved_urls")),
    path("jobs/", include("jobs.urls")),
    path("activities/", include("activities.urls")),
    path("tasks/", include("tasks.urls")),
    path("email/", include("outbound_email.urls")),
    path("outreach/", include("outreach.urls")),
]
