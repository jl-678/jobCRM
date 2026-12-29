from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError
from django.db.models import Case, IntegerField, Q, Value, When
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import CreateView, DetailView, UpdateView, View

from core.crud import RecordListView, WorkspaceQuerysetMixin
from .saved_forms import ConversionForm, SavedContactForm
from .saved_models import SavedContact
from . import saved_services as services


class ExploringContactsList(RecordListView):
    model = SavedContact
    template_name = 'contacts/exploring_list.html'
    remembered_filters = ('q', 'sort', 'status', 'interest')

    def get_queryset(self):
        self.status = self.request.GET.get('status', 'exploring')
        if self.status not in SavedContact.Status.values:
            self.status = 'exploring'
        qs = super().get_queryset().filter(status=self.status).select_related('converted_contact')
        for term in self.request.GET.get('q', '').split():
            qs = qs.filter(Q(first_name__icontains=term) | Q(last_name__icontains=term) |
                Q(company_name__icontains=term) | Q(job_title__icontains=term) | Q(email__icontains=term) | Q(notes__icontains=term))
        interest = self.request.GET.get('interest', '')
        if interest in SavedContact.Interest.values:
            qs = qs.filter(interest=interest)
        self.sort = self.request.GET.get('sort', 'name')
        options = {'name': [Lower('first_name'), Lower('last_name')],
                   'company': [Lower('company_name')], 'created': ['created_at']}
        if self.sort.lstrip('-') == 'interest':
            qs = qs.annotate(interest_rank=Case(When(interest='high', then=Value(0)),
                When(interest='medium', then=Value(1)), default=Value(2), output_field=IntegerField()))
            return qs.order_by('-interest_rank' if self.sort.startswith('-') else 'interest_rank', 'first_name', 'id')
        if self.sort.lstrip('-') not in options:
            self.sort = 'name'
        fields = options[self.sort.lstrip('-')]
        if self.sort.startswith('-'):
            fields = [field.desc() if hasattr(field, 'desc') else '-' + field for field in fields]
        return qs.order_by(*fields, 'id')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(status=self.status, statuses=SavedContact.Status.choices, sort=self.sort,
            interests=SavedContact.Interest.choices, interest=self.request.GET.get('interest', ''),
            sort_headers=[{'label': label, 'next_sort': '-' + key if self.sort == key else key,
                'direction': 'descending' if self.sort == '-' + key else 'ascending' if self.sort == key else 'none'}
                for key, label in [('name', 'Person'), ('company', 'Company / role'), ('interest', 'Interest')]])
        return context


class SavedContactFormMixin:
    model = SavedContact
    form_class = SavedContactForm
    template_name = 'contacts/saved_form.html'

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workspace': self.workspace}

    def get_context_data(self, **kwargs):
        return super().get_context_data(cancel_url=self.object.get_absolute_url() if self.object else reverse('exploring_contacts:list'), **kwargs)

    def form_valid(self, form):
        try:
            self.object = services.save_entry(workspace=self.workspace, data=form.cleaned_data,
                identifier=self.object.pk if self.object else None)
        except services.DuplicateSavedContact as error:
            messages.info(self.request, 'This person is already saved. Opened the existing entry.')
            return redirect(error.record)
        except (ValidationError, IntegrityError, OperationalError) as error:
            form.add_error(None, ' '.join(error.messages) if isinstance(error, ValidationError)
                           else 'A conflicting update prevented saving. Review and try again.')
            return self.form_invalid(form)
        messages.success(self.request, 'Saved to Exploring contacts.')
        return redirect(self.object)


class SavedContactCreate(WorkspaceQuerysetMixin, SavedContactFormMixin, CreateView):
    extra_context = {'title': 'Save a person to Explore', 'save_label': 'Save to Explore'}


class SavedContactEdit(WorkspaceQuerysetMixin, SavedContactFormMixin, UpdateView):
    extra_context = {'title': 'Edit exploring contact', 'save_label': 'Save changes'}

    def get_queryset(self):
        return super().get_queryset().filter(status='exploring')


class SavedContactDetail(WorkspaceQuerysetMixin, DetailView):
    model = SavedContact
    template_name = 'contacts/saved_detail.html'

    def get_queryset(self):
        return super().get_queryset().select_related('converted_contact')


class SavedContactStatus(WorkspaceQuerysetMixin, View):
    model = SavedContact
    http_method_names = ['post']
    target_status = None

    def post(self, request, pk):
        entry = get_object_or_404(SavedContact, pk=pk, workspace=self.workspace)
        try:
            services.change_status(workspace=self.workspace, identifier=entry.pk, status=self.target_status)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
            return redirect(entry)
        messages.info(request, 'Saved contact updated.')
        return redirect('exploring_contacts:list')


class SavedContactConvert(WorkspaceQuerysetMixin, SavedContactFormMixin, UpdateView):
    form_class = ConversionForm
    extra_context = {'title': 'Convert to contact', 'save_label': 'Confirm conversion', 'conversion': True}

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.status != 'exploring':
            return redirect(self.object)
        return super().get(request, *args, **kwargs)

    def form_valid(self, form):
        data = {**form.cleaned_data, 'new_company_name': form.cleaned_data['company_name'] if form.cleaned_data['create_company'] else ''}
        try:
            result, _ = services.convert(workspace=self.workspace, identifier=self.object.pk, data=data)
        except (ValidationError, IntegrityError, OperationalError) as error:
            form.add_error(None, ' '.join(error.messages) if isinstance(error, ValidationError)
                           else 'A conflicting update prevented conversion. Review and try again.')
            return self.form_invalid(form)
        messages.success(self.request, 'Converted to a contact. Add a follow-up task when you are ready.')
        return redirect(result.converted_contact if result.converted_contact_id else result)
