"""Workspace-scoped calculations shared by the website and read API."""
from datetime import timedelta

from django.db.models import Count, Prefetch, Q
from django.utils import timezone

from activities.models import Activity
from contacts.models import Contact
from core.history import merge_history
from jobs.models import JobOpportunity
from jobs.queries import with_inactivity
from tasks.models import Task


def task_counts(workspace, *, today=None):
    today = today or timezone.localdate()
    return Task.objects.filter(workspace=workspace, status='open').aggregate(
        overdue=Count('pk', filter=Q(due_date__lt=today)),
        due_today=Count('pk', filter=Q(due_date=today)),
        upcoming=Count('pk', filter=Q(due_date__gt=today, due_date__lte=today + timedelta(days=7))),
        unscheduled=Count('pk', filter=Q(due_date__isnull=True)),
    )


def job_counts(workspace):
    return with_inactivity(JobOpportunity.objects.filter(workspace=workspace,
        status__in=JobOpportunity.ACTIVE_STATUSES), workspace).aggregate(
            active=Count('pk'), inactive=Count('pk', filter=Q(is_inactive=True)))


def recent_history(workspace, *, limit=10):
    contacts = Prefetch('contacts', queryset=Contact.objects.filter(workspace=workspace))
    return merge_history(
        Activity.objects.filter(workspace=workspace).select_related('company', 'job').prefetch_related(contacts),
        Task.objects.filter(workspace=workspace, status=Task.Status.COMPLETED).select_related('company', 'job').prefetch_related(contacts),
        limit=limit,
    )
