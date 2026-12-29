from dataclasses import dataclass
from itertools import chain

from django.db.models import Q
from django.urls import reverse
from activities.models import Activity
from tasks.models import Task


def related_history(record, workspace, kind):
    if kind == 'company':
        lookup = Q(company=record) | Q(job__company=record)
    elif kind == 'contact':
        lookup = Q(contacts=record)
    else:
        lookup = Q(job=record)
    activities = Activity.objects.filter(lookup, workspace=workspace).select_related('job', 'company').prefetch_related('contacts').distinct()
    tasks = Task.objects.filter(lookup, workspace=workspace).select_related('job', 'company', 'completion_activity').distinct()
    return {
        'related_kind': kind,
        'related_activities': activities,
        'history_entries': merge_history(activities, tasks.filter(status=Task.Status.COMPLETED).prefetch_related('contacts')),
        'history_url': reverse(f'{record._meta.app_label}:activity_history', args=[record.pk]),
        'related_tasks': tasks.filter(status=Task.Status.OPEN),
    }


@dataclass
class CompletedTaskEntry:
    """Present a completed task alongside activities without creating duplicate records."""

    task: Task
    is_completed_task = True

    @property
    def subject(self):
        return self.task.title

    @property
    def notes(self):
        return self.task.description

    @property
    def occurred_at(self):
        return self.task.completed_at

    def get_activity_type_display(self):
        return 'Completed task'

    def __getattr__(self, name):
        return getattr(self.task, name)


def merge_history(activities, completed_tasks, limit=None):
    # Bound each source before merging when only the most recent entries are needed.
    if limit is not None:
        activities = activities.order_by('-occurred_at', 'id')[:limit]
        completed_tasks = completed_tasks.order_by('-completed_at', 'id')[:limit]
    entries = sorted(
        chain(activities, (CompletedTaskEntry(task) for task in completed_tasks)),
        key=lambda entry: (-entry.occurred_at.timestamp(), str(entry.pk), isinstance(entry, CompletedTaskEntry)),
    )
    return entries if limit is None else entries[:limit]


class RelatedActivityHistoryMixin:
    template_name = 'jobs/job_activity_history.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(related_history(self.object, self.workspace, self.history_kind))
        context['activities'] = context['history_entries']
        return context
