from django.db.models import Case, When, Value, IntegerField, F
from django.http import HttpResponseRedirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import CreateView, UpdateView, DetailView, DeleteView, View
from core.crud import WorkspaceQuerysetMixin
from core.engagements import RelationshipListView, RelationshipEditMixin, scoped_object
from activities.models import Activity
from .models import Task
from .forms import TaskForm


class TaskListView(RelationshipListView):
    model = Task
    remembered_filters = (*RelationshipListView.remembered_filters, 'view', 'priority', 'status', 'task_type')
    search_fields = ('title', 'description')
    date_field = 'due_date'

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = queryset.select_related('completion_activity')
        category = self.request.GET.get('view', self.request.GET.get('status', 'open'))
        today = timezone.localdate()
        if category in Task.Status.values:
            queryset = queryset.filter(status=category)
        elif category != 'all':
            queryset = queryset.filter(status='open')
            if category == 'overdue':
                queryset = queryset.filter(due_date__lt=today)
            elif category == 'today':
                queryset = queryset.filter(due_date=today)
            elif category == 'upcoming':
                queryset = queryset.filter(due_date__gt=today)
            elif category == 'unscheduled':
                queryset = queryset.filter(due_date__isnull=True)
        for field in ['priority', 'status', 'task_type']:
            if self.request.GET.get(field):
                queryset = queryset.filter(**{field: self.request.GET[field]})
        queryset = queryset.annotate(priority_rank=Case(When(priority='high', then=Value(3)), When(priority='medium', then=Value(2)), default=Value(1), output_field=IntegerField()))
        sorts = {'due': [F('due_date').asc(nulls_last=True)], '-due': [F('due_date').desc(nulls_last=True)], 'title': ['title'], '-title': ['-title'], 'priority': ['-priority_rank'], 'updated': ['-updated_at']}
        return queryset.order_by(*sorts.get(self.request.GET.get('sort'), [F('due_date').asc(nulls_last=True)]), 'id')

    def get_context_data(self, **kwargs):
        return super().get_context_data(categories=[('open', 'Open'), ('overdue', 'Overdue'), ('today', 'Due Today'), ('upcoming', 'Upcoming'), ('unscheduled', 'Unscheduled'), ('completed', 'Completed'), ('cancelled', 'Cancelled'), ('paused', 'Paused'), ('all', 'All')], priorities=Task.Priority.choices, task_types=Task.Type.choices, **kwargs)


class TaskCreateView(WorkspaceQuerysetMixin, RelationshipEditMixin, CreateView):
    model = Task
    form_class = TaskForm
    extra_context = {'title': 'Add task', 'cancel_url': reverse_lazy('tasks:list')}

    def get_initial(self):
        initial = super().get_initial()
        if self.request.GET.get('activity'):
            activity = scoped_object(Activity, self.request.GET['activity'], self.workspace)
            initial.update(title=f'Follow up: {activity.subject}'[:255], task_type=activity.networking_type, company=activity.company_id, job=activity.job_id, contacts=list(activity.contacts.filter(workspace=self.workspace).values_list('pk', flat=True)))
        return initial


class TaskUpdateView(WorkspaceQuerysetMixin, RelationshipEditMixin, UpdateView):
    model = Task
    form_class = TaskForm
    extra_context = {'title': 'Edit task', 'cancel_url': reverse_lazy('tasks:list')}


class TaskDetailView(WorkspaceQuerysetMixin, DetailView):
    model = Task

    def get_queryset(self):
        return super().get_queryset().select_related("company", "job", "assigned_to", "completion_activity").prefetch_related("contacts")


class TaskDeleteView(WorkspaceQuerysetMixin, DeleteView):
    model = Task
    template_name = 'core/engagement_confirm_delete.html'
    success_url = reverse_lazy('tasks:list')


class TaskTransitionView(WorkspaceQuerysetMixin, View):
    model = Task
    http_method_names = ['post']
    completed = True
    status = None

    def post(self, request, pk):
        task = scoped_object(Task, pk, self.workspace)
        task.set_status(self.status or (Task.Status.COMPLETED if self.completed else Task.Status.OPEN))
        target = request.POST.get('next', '')
        if not target.startswith('/') or not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            target = task.get_absolute_url()
        return HttpResponseRedirect(target or task.get_absolute_url())
