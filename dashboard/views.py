from datetime import timedelta

from django.db.models import OuterRef, Prefetch, Subquery
from django.utils import timezone
from django.views.generic import TemplateView

from contacts.models import Contact
from core.mixins import WorkspaceRequiredMixin
from .queries import recent_history, task_counts
from jobs.models import JobOpportunity
from jobs.queries import with_inactivity
from tasks.models import Task


class TodayView(WorkspaceRequiredMixin, TemplateView):
    template_name = 'dashboard/today.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        upcoming_end = today + timedelta(days=7)
        contacts = Prefetch('contacts', queryset=Contact.objects.filter(workspace=self.workspace))
        open_tasks = Task.objects.filter(workspace=self.workspace, status='open')
        counts = task_counts(self.workspace, today=today)
        attention = open_tasks.filter(due_date__lte=upcoming_end).select_related('company', 'job', 'completion_activity').prefetch_related(contacts)
        groups = {'overdue': [], 'today': [], 'upcoming': []}
        for task in attention:
            group = 'overdue' if task.due_date < today else 'today' if task.due_date == today else 'upcoming'
            groups[group].append(task)
        next_tasks = open_tasks.filter(job_id=OuterRef('pk'))
        jobs = list(with_inactivity(
            JobOpportunity.objects.filter(workspace=self.workspace, status__in=JobOpportunity.ACTIVE_STATUSES), self.workspace,
        ).select_related('company').annotate(
            next_task_id=Subquery(next_tasks.values('pk')[:1]),
            next_task_title=Subquery(next_tasks.values('title')[:1]),
        ).order_by('-is_inactive', '-last_relevant_at', 'id'))
        recent = recent_history(self.workspace, limit=10)
        context.update(
            today=today, upcoming_end=upcoming_end,
            task_groups=[('Overdue', groups['overdue']), ('Due Today', groups['today']), ('Upcoming · next seven days', groups['upcoming'])],
            overdue_count=counts['overdue'], due_today_count=counts['due_today'],
            active_job_count=len(jobs), inactive_job_count=sum(job.is_inactive for job in jobs),
            active_jobs=jobs, recent_activities=recent,
        )
        return context
