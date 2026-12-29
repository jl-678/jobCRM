from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import DetailView, FormView, TemplateView, View

from contacts.models import Contact
from jobs.models import JobOpportunity
from tasks.models import Task
from core.crud import RecordListView, WorkspaceQuerysetMixin
from core.engagements import scoped_object
from core.mixins import WorkspaceRequiredMixin
from .forms import DraftForm, ResolutionForm, TestEmailForm
from .models import OutboundEmail
from . import services


def error_message(request, error):
    messages.error(request, ' '.join(error.messages) if isinstance(error, ValidationError)
                   else 'The email record could not be updated. Reload before continuing; do not repeat an uncertain send.')


class EmailListView(RecordListView):
    model = OutboundEmail
    remembered_filters = ('status', 'contact', 'job')
    template_name = 'outbound_email/list.html'
    paginate_by = 25
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = super().get_queryset().select_related('contact', 'job')
        status = self.request.GET.get('status')
        if status:
            queryset = queryset.filter(status=status)
        for field, model in [('contact', Contact), ('job', JobOpportunity)]:
            if self.request.GET.get(field):
                queryset = queryset.filter(**{field: scoped_object(model, self.request.GET[field], self.workspace)})
        return queryset

    def get_context_data(self, **kwargs):
        return super().get_context_data(statuses=OutboundEmail.Status.choices, **kwargs)


class ComposeView(WorkspaceRequiredMixin, FormView):
    template_name = 'outbound_email/compose.html'
    form_class = DraftForm
    http_method_names = ['get', 'post', 'head', 'options']

    def get_record(self):
        if not hasattr(self, 'record'):
            if self.kwargs.get('pk'):
                self.record = get_object_or_404(OutboundEmail, pk=self.kwargs['pk'], workspace=self.workspace,
                                               status='draft', purpose='outreach')
                self.contact = self.record.contact
                if self.contact is None:
                    raise Http404('The contact was deleted. The draft remains available in Email records.')
            else:
                self.contact = scoped_object(Contact, self.kwargs['contact_pk'], self.workspace)
                self.record = OutboundEmail(workspace=self.workspace, contact=self.contact, **services.sender_snapshot())
        return self.record

    def get_initial(self):
        record = self.get_record()
        initial = super().get_initial()
        initial['revision'] = record.revision
        if record._state.adding:
            from outreach.choices import Stage
            stage = self.request.GET.get('outreach_stage')
            if stage in (Stage.TOUCH_2, Stage.TOUCH_3):
                initial['outreach_stage'] = stage
            initial.update(recipient=self.contact.email, creation_token=services.creation_token(
                user=self.request.user, workspace=self.workspace, contact=self.contact, identifier=record.pk))
            jobs = self.contact.jobs.filter(workspace=self.workspace)
            if self.request.GET.get('job'):
                job = scoped_object(jobs.model, self.request.GET['job'], self.workspace)
                if not jobs.filter(pk=job.pk).exists():
                    raise Http404('Choose an opportunity associated with this contact.')
                initial['job'] = job.pk
            elif 'job' not in self.request.GET and jobs.count() == 1:
                initial['job'] = jobs.first().pk
            if self.request.GET.get('task'):
                task = scoped_object(Task, self.request.GET['task'], self.workspace)
                if services.task_is_completable(task):
                    initial['completed_task'] = task.pk
                    if 'job' not in self.request.GET and task.job_id and jobs.filter(pk=task.job_id).exists():
                        initial['job'] = task.job_id
                    follow_up = getattr(task, 'outreach_follow_up', None)
                    if follow_up and 'outreach_stage' not in initial:
                        initial['outreach_stage'] = follow_up.stage
        return initial

    def get_form_kwargs(self):
        record = self.get_record()
        return {**super().get_form_kwargs(), 'workspace': self.workspace, 'contact': self.contact,
                'instance': record, 'complete': self.request.POST.get('action') in ('preview', 'send')}

    def get_context_data(self, **kwargs):
        self.get_record()
        return super().get_context_data(contact=self.contact, record=self.record,
                                       record_saved=not self.record._state.adding,
                                       **services.configuration_context(), **kwargs)

    def form_valid(self, form):
        try:
            record = services.save_draft(user=self.request.user, workspace=self.workspace, contact=self.contact,
                                         data=form.cleaned_data, identifier=self.kwargs.get('pk'))
        except (ValidationError, DatabaseError) as exc:
            form.add_error(None, ' '.join(exc.messages) if isinstance(exc, ValidationError) else 'This draft could not be saved. Reload before trying again.')
            return self.form_invalid(form)
        if self.request.POST.get('action') in ('preview', 'send'):
            return redirect('outbound_email:preview', pk=record.pk)
        messages.success(self.request, 'Email draft saved. Nothing was sent.')
        return redirect(record)


class EmailDetailView(WorkspaceQuerysetMixin, DetailView):
    model = OutboundEmail
    template_name = 'outbound_email/detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return super().get_queryset().select_related('contact', 'job', 'activity', 'completed_task', 'attempted_by', 'resolved_by')

    def get_context_data(self, **kwargs):
        from outreach.services import activity_sequences
        sequences = list(activity_sequences(self.object.activity)) if self.object.activity_id else []
        follow_up_actions = []
        if self.object.status == 'accepted' and self.object.purpose == 'outreach':
            for sequence in sequences:
                stage = sequence.next_stage
                if stage:
                    existing = sequence.follow_ups.filter(stage=stage).select_related('task').first()
                    follow_up_actions.append(dict(sequence=sequence, stage=stage, task=existing.task if existing else None))
        return super().get_context_data(resolution_form=ResolutionForm(),
                                       outreach_sequences=sequences, follow_up_actions=follow_up_actions,
                                       copy_token=services.creation_token(user=self.request.user, workspace=self.workspace, contact=self.object.contact),
                                       is_stale=self.object.status == 'sending' and bool(self.object.attempted_at) and self.object.attempted_at < services.stale_cutoff(), **kwargs)


class PreviewView(EmailDetailView):
    template_name = 'outbound_email/preview.html'

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.status != 'draft':
            return redirect(self.object)
        if not self.object.recipient or not self.object.subject.strip() or not self.object.body.strip():
            messages.error(request, 'Complete the recipient, subject, and message before previewing.')
            return redirect(self.object)
        return self.render_to_response(self.get_context_data())

    def get_context_data(self, **kwargs):
        task = self.object.completed_task if self.object.completed_task_id and self.object.completed_task.workspace_id == self.workspace.pk else None
        return super().get_context_data(
            confirmation=services.confirm_token(self.object),
            completed_task_will_close=services.task_is_completable(task),
            **services.configuration_context(), **kwargs,
        )


class EmailActionView(WorkspaceRequiredMixin, View):
    http_method_names = ['post']

    def post(self, request, pk, action):
        record = get_object_or_404(OutboundEmail, pk=pk, workspace=self.workspace)
        try:
            if action == 'send':
                record = services.send_email(identifier=pk, workspace=self.workspace, user=request.user,
                                             token=request.POST.get('confirmation', ''))
                if record.status == 'accepted':
                    text = 'Development message simulated; no SMTP delivery occurred.' if record.is_simulated else 'SMTP provider accepted the message. This does not confirm inbox delivery.'
                    if record.purpose == 'outreach' and not record.activity_id:
                        text += ' Activity logging needs attention; use Create Missing Activity without resending.'
                    elif record.activity_id and record.activity.completed_task_id:
                        text += ' Linked task marked completed.'
                    messages.success(request, text)
                elif record.status == 'sending':
                    messages.info(request, 'This message is already being attempted. Do not submit it again.')
                else:
                    messages.error(request, record.error)
            elif action == 'reconcile':
                services.reconcile_activity(pk, self.workspace)
                messages.success(request, 'Activity reconciliation complete. No email was sent.')
            elif action == 'recover':
                services.authorize(request.user, self.workspace, sending=True)
                services.recover_interrupted(OutboundEmail.objects.filter(pk=pk, workspace=self.workspace))
                messages.info(request, 'Recovery checked. An interrupted attempt must be investigated before resending.')
            elif action == 'resolve':
                services.authorize(request.user, self.workspace, sending=True)
                form = ResolutionForm(request.POST)
                if not form.is_valid():
                    raise ValidationError('Select a verified outcome and provide investigation evidence.')
                services.resolve_unknown(identifier=pk, workspace=self.workspace, user=request.user,
                                         outcome=form.cleaned_data['outcome'], note=form.cleaned_data['note'])
                messages.success(request, 'Investigation outcome recorded. No email was sent.')
            elif action == 'copy':
                if record.status != 'failed' or record.purpose != 'outreach' or not record.contact_id:
                    raise ValidationError('Only a confirmed failed outreach message with an existing contact can be copied.')
                job = record.job if record.job_id and record.job.contacts.filter(pk=record.contact_id).exists() else None
                task = record.completed_task if record.completed_task_id and services.task_is_completable(record.completed_task) else None
                if task and job and task.job_id and task.job_id != job.pk:
                    task = None
                new = services.save_draft(user=request.user, workspace=self.workspace, contact=record.contact,
                    data=dict(recipient=record.recipient, subject=record.subject, body=record.body, job=job,
                              completed_task=task, outreach_stage=record.outreach_stage,
                              creation_token=request.POST.get('creation_token')))
                return redirect('outbound_email:edit', pk=new.pk)
        except (ValidationError, DatabaseError) as exc:
            error_message(request, exc)
        return redirect(record)


class EmailDeleteView(WorkspaceRequiredMixin, TemplateView):
    template_name = 'outbound_email/confirm_delete.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def get_context_data(self, **kwargs):
        record = get_object_or_404(OutboundEmail, pk=self.kwargs['pk'], workspace=self.workspace)
        return super().get_context_data(object=record, **kwargs)

    def post(self, request, pk):
        with transaction.atomic():
            # Claim the record with a write before reading, including on SQLite.
            records = OutboundEmail.objects.filter(pk=pk, workspace=self.workspace)
            records.update(revision=F('revision'))
            record = get_object_or_404(records)
            if record.status == OutboundEmail.Status.SENDING:
                messages.error(request, 'This email is currently being sent. Delete it after sending finishes.')
                return redirect(record)
            record.delete()
        messages.success(request, 'Email record deleted. Any linked activity has been kept.')
        return redirect('outbound_email:list')


class TestEmailView(WorkspaceRequiredMixin, FormView):
    template_name = 'outbound_email/test.html'
    form_class = TestEmailForm
    http_method_names = ['get', 'post', 'head', 'options']

    def get_initial(self):
        return {'recipient': self.request.user.email, 'creation_token': services.creation_token(
            user=self.request.user, workspace=self.workspace, purpose='test')}

    def get_context_data(self, **kwargs):
        services.authorize(self.request.user, self.workspace, sending=True)
        return super().get_context_data(**services.configuration_context(), **kwargs)

    def form_valid(self, form):
        services.authorize(self.request.user, self.workspace, sending=True)
        try:
            record = services.save_draft(user=self.request.user, workspace=self.workspace, contact=None, purpose='test',
                data=dict(form.cleaned_data, subject='[JobCRM TEST] Outbound email configuration',
                          body='This is a test of the JobCRM outbound email configuration.\nIt is not contact outreach.', job=None))
        except (ValidationError, DatabaseError) as exc:
            error_message(self.request, exc)
            return redirect('outbound_email:test')
        return redirect('outbound_email:preview', pk=record.pk)
