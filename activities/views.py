from django.urls import reverse_lazy
from django.views.generic import CreateView, UpdateView, DetailView, DeleteView
from core.crud import WorkspaceQuerysetMixin, InlineRelatedFormMixin
from core.engagements import RelationshipListView, RelationshipEditMixin, scoped_object
from tasks.models import Task
from core.choices import NetworkingType
from django.http import Http404
from .models import Activity
from .forms import ActivityForm, ActivityCreateForm
from contacts.forms import QuickContactForm
from jobs.models import JobContact


class ActivityListView(RelationshipListView):
    model = Activity
    remembered_filters = (*RelationshipListView.remembered_filters, 'activity_type', 'networking_type', 'direction')
    search_fields = ('subject', 'notes')
    date_field = 'occurred_at__date'

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.GET.get('activity_type'):
            queryset = queryset.filter(activity_type=self.request.GET['activity_type'])
        if self.request.GET.get('direction'):
            queryset = queryset.filter(direction=self.request.GET['direction'])
        if self.request.GET.get('networking_type'):
            queryset = queryset.filter(networking_type=self.request.GET['networking_type'])
        sorts = {'date': ['occurred_at'], '-date': ['-occurred_at'], 'subject': ['subject'], '-subject': ['-subject'], 'type': ['activity_type']}
        return queryset.order_by(*sorts.get(self.request.GET.get('sort'), ['-occurred_at']), 'id')

    def get_context_data(self, **kwargs):
        return super().get_context_data(directions=Activity.Direction.choices, activity_types=Activity.Type.choices, networking_types=NetworkingType.choices, **kwargs)


class ActivityCreateView(WorkspaceQuerysetMixin, InlineRelatedFormMixin, RelationshipEditMixin, CreateView):
    model = Activity
    form_class = ActivityCreateForm
    inline_form_class = QuickContactForm
    inline_toggle = 'create_contact'
    extra_context = {'title': 'Log activity', 'cancel_url': reverse_lazy('activities:list')}

    def get_initial(self):
        initial = super().get_initial()
        if self.request.GET.get('task'):
            task = scoped_object(Task, self.request.GET['task'], self.workspace)
            if self.request.method != 'POST' and (task.status != Task.Status.OPEN or hasattr(task, 'completion_activity')):
                raise Http404('This task is no longer available to complete.')
            initial.update(completed_task=task.pk, subject=task.title, networking_type=task.task_type,
                           company=task.company_id, job=task.job_id,
                           contacts=list(task.contacts.filter(workspace=self.workspace).values_list('pk', flat=True)))
            follow_up = getattr(task, 'outreach_follow_up', None)
            if follow_up:
                initial['outreach_stage'] = follow_up.stage
        from outreach.choices import Stage
        stage = self.request.GET.get('outreach_stage')
        if stage in (Stage.TOUCH_2, Stage.TOUCH_3):
            initial.update(outreach_stage=stage, subject=Stage(stage).label)
        if self.request.GET.get('application') == '1' and initial.get('job'):
            initial.update(activity_type=Activity.Type.APPLICATION_SUBMITTED, subject='Application submitted')
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['task_networking_types'] = {
            str(task.pk): task.task_type for task in context['form'].fields['completed_task'].queryset
        }
        return context

    def save_related_records(self, form):
        super().save_related_records(form)
        if form.cleaned_data['create_contact']:
            contact = self.get_inline_form().save(commit=False)
            contact.company = self.object.company or (self.object.job.company if self.object.job else None)
            contact.save()
            self.object.contacts.add(contact)
            if self.object.job:
                JobContact.objects.create(job=self.object.job, contact=contact)


class ActivityUpdateView(WorkspaceQuerysetMixin, RelationshipEditMixin, UpdateView):
    model = Activity
    form_class = ActivityForm
    extra_context = {'title': 'Edit activity', 'cancel_url': reverse_lazy('activities:list')}


class ActivityDetailView(WorkspaceQuerysetMixin, DetailView):
    model = Activity

    def get_queryset(self):
        return super().get_queryset().select_related("company", "job", "created_by", "outbound_email", "completed_task").prefetch_related("contacts")

    def get_context_data(self, **kwargs):
        from outreach.services import activity_sequences
        return super().get_context_data(outreach_sequences=activity_sequences(self.object), **kwargs)


class ActivityDeleteView(WorkspaceQuerysetMixin, DeleteView):
    model = Activity
    template_name = 'core/engagement_confirm_delete.html'
    success_url = reverse_lazy('activities:list')
