from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import DetailView, FormView, View

from core.crud import WorkspaceQuerysetMixin
from core.mixins import WorkspaceRequiredMixin
from .forms import FollowUpForm, SequenceStatusForm
from .models import OutreachSequence
from . import services


class SequenceDetailView(WorkspaceQuerysetMixin, DetailView):
    model = OutreachSequence
    template_name = 'outreach/detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return super().get_queryset().select_related('contact', 'job')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        proposed = services.suggestion(self.object)
        follow_ups = list(self.object.follow_ups.select_related('task'))
        existing = next((item for item in follow_ups if proposed and item.stage == proposed['stage']), None)
        if existing:
            proposed = None
        stage = self.object.next_stage
        context.update(next_touch_stage=stage, next_touch_number=stage[-1] if stage else None, proposed=proposed, follow_ups=follow_ups, status_form=SequenceStatusForm(),
                       next_follow_up_task=existing.task if existing else None,
                       can_compose=not self.object.job_id or self.object.job.contacts.filter(pk=self.object.contact_id).exists())
        return context


class SequenceStatusView(WorkspaceRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request, pk):
        sequence = get_object_or_404(OutreachSequence, pk=pk, workspace=self.workspace)
        form = SequenceStatusForm(request.POST)
        if form.is_valid():
            services.set_status(identifier=pk, workspace=self.workspace, user=request.user,
                                status=form.cleaned_data['status'], note=form.cleaned_data['note'])
            action = 'paused' if form.cleaned_data['status'] == 'responded' else 'cancelled'
            messages.success(request, f'Follow-ups stopped for this sequence. Unfinished sequence tasks are {action}. You can continue the conversation normally.')
        else:
            messages.error(request, 'Choose a reason and keep the note within 4,000 characters.')
        return redirect(sequence)


class FollowUpCreateView(WorkspaceRequiredMixin, FormView):
    form_class = FollowUpForm
    template_name = 'core/engagement_form.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def get_sequence(self):
        if not hasattr(self, 'sequence'):
            self.sequence = get_object_or_404(OutreachSequence.objects.select_related('contact', 'job'),
                                             pk=self.kwargs['pk'], workspace=self.workspace)
        return self.sequence

    def get_initial(self):
        sequence = self.get_sequence()
        proposed = services.suggestion(sequence)
        # A repeated POST may still return an existing task after progress changes.
        existing = sequence.follow_ups.filter(stage=self.kwargs['stage']).select_related('task').first()
        if existing:
            return dict(title=existing.task.title, due_date=existing.task.due_date, description=existing.task.description,
                        task_type=existing.task.task_type)
        if proposed is None or proposed['stage'] != self.kwargs['stage']:
            raise Http404('This follow-up is no longer suggested.')
        return dict(title=f'{proposed["label"]}: {sequence.contact}'[:255], due_date=proposed['due_date'],
                    description=proposed['description'], task_type=sequence.touches[0].networking_type)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'sequence': self.get_sequence(),
                'workspace': self.workspace, 'user': self.request.user}

    def get_context_data(self, **kwargs):
        return super().get_context_data(title='Create outreach follow-up task', is_activity=False,
            job_suggestions=[], cancel_url=self.get_sequence().get_absolute_url(),
            outreach_suggestion=services.suggestion(self.get_sequence()), **kwargs)

    def form_valid(self, form):
        try:
            task = services.create_follow_up(sequence_id=self.sequence.pk, workspace=self.workspace,
                user=self.request.user, stage=self.kwargs['stage'], form=form)
        except (ValidationError, DatabaseError) as exc:
            form.add_error(None, ' '.join(exc.messages) if isinstance(exc, ValidationError)
                           else 'The task could not be saved. Reload the sequence before trying again.')
            return self.form_invalid(form)
        messages.success(self.request, 'Outreach follow-up task saved. No email was sent.')
        return redirect(task)
