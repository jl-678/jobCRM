import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator, URLValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone


class JobOpportunity(models.Model):
    class Status(models.TextChoices):
        IDENTIFIED = 'identified', 'Identified'
        APPLIED = 'applied', 'Applied'
        INTERVIEWING = 'interviewing', 'Interviewing'
        OFFER = 'offer', 'Offer'
        ON_HOLD = 'on_hold', 'On Hold'
        CLOSED = 'closed', 'Closed'

    class Interest(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'

    class OutreachPlan(models.TextChoices):
        NOT_SET = 'not_set', 'Not set'
        WARM_INTRO_FIRST = 'warm_intro_first', 'Warm intro first'
        FULL_SEQUENCE = 'full_sequence', 'Full sequence'
        QUALIFY_FIRST = 'qualify_first', 'Qualify first'
        APPLY_ONLY = 'apply_only', 'Apply only'

    class NetworkingStatus(models.TextChoices):
        NOT_ASSESSED = 'not_assessed', 'Not assessed'
        COLD = 'cold', 'Cold / no connection'
        OUTREACH_UNDERWAY = 'outreach_underway', 'Outreach underway'
        WARM_CONNECTION = 'warm_connection', 'Warm connection'
        REFERRAL_SECURED = 'referral_secured', 'Referral secured'
        ENGAGED = 'engaged', 'Engaged'

    class RemoteType(models.TextChoices):
        REMOTE = 'remote', 'Remote'
        HYBRID = 'hybrid', 'Hybrid'
        ONSITE = 'onsite', 'Onsite'
        UNKNOWN = 'unknown', 'Unknown'

    ACTIVE_STATUSES = ('identified', 'applied', 'interviewing', 'offer')
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='jobs')
    company = models.ForeignKey('companies.Company', on_delete=models.SET_NULL, null=True, blank=True, related_name='jobs')
    title = models.CharField(max_length=255)
    job_url = models.URLField(blank=True, validators=[URLValidator(schemes=['http', 'https'])])
    location = models.CharField(max_length=255, blank=True)
    remote_type = models.CharField(max_length=10, choices=RemoteType.choices, blank=True, default=RemoteType.UNKNOWN)
    salary_min = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    salary_max = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    currency = models.CharField(max_length=3, default='USD', validators=[RegexValidator(r'^[A-Z]{3}$', 'Use a three-letter uppercase currency code.')])
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IDENTIFIED, db_index=True, help_text='Where is the application in the hiring process?')
    interest = models.CharField(max_length=10, choices=Interest.choices, default=Interest.MEDIUM, db_index=True, help_text='How much do you want this job?')
    outreach_plan = models.CharField(max_length=20, choices=OutreachPlan.choices, default=OutreachPlan.NOT_SET, db_index=True, help_text='Which outreach will you run with the hiring team?')
    networking_status = models.CharField(
        max_length=20, choices=NetworkingStatus.choices,
        default=NetworkingStatus.NOT_ASSESSED, db_index=True,
        help_text='How far has outreach through your network progressed?',
    )
    date_discovered = models.DateField(default=timezone.localdate)
    date_applied = models.DateField(null=True, blank=True)
    job_description = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    contacts = models.ManyToManyField('contacts.Contact', through='JobContact', related_name='jobs', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', 'id']
        constraints = [
            models.CheckConstraint(condition=models.Q(salary_min__isnull=True) | models.Q(salary_min__gte=0), name='job_salary_min_nonnegative'),
            models.CheckConstraint(condition=models.Q(salary_max__isnull=True) | models.Q(salary_max__gte=0), name='job_salary_max_nonnegative'),
            models.CheckConstraint(condition=models.Q(salary_min__isnull=True) | models.Q(salary_max__isnull=True) | models.Q(salary_max__gte=models.F('salary_min')), name='job_salary_range'),
        ]

    def clean(self):
        super().clean()
        if self.company_id and self.workspace_id and self.company.workspace_id != self.workspace_id:
            raise ValidationError({'company': 'Select a company in your workspace.'})
        if self.salary_min is not None and self.salary_max is not None and self.salary_max < self.salary_min:
            raise ValidationError({'salary_max': 'Maximum salary must be at least minimum salary.'})

    @property
    def salary_display(self):
        """Readable pay range, such as "$118,000 – $136,000" or "EUR 90,000 or more"."""
        def money(amount):
            number = f'{amount:,.2f}'.removesuffix('.00')
            return f'${number}' if self.currency == 'USD' else f'{self.currency} {number}'

        low, high = self.salary_min, self.salary_max
        if low is None and high is None:
            return ''
        if high is None:
            return f'{money(low)} or more'
        if low is None:
            return f'Up to {money(high)}'
        return money(low) if low == high else f'{money(low)} – {money(high)}'

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('jobs:detail', args=[self.pk])


class JobContact(models.Model):
    class Role(models.TextChoices):
        RECRUITER = 'recruiter', 'Recruiter'
        HIRING_MANAGER = 'hiring_manager', 'Hiring Manager'
        REFERRAL = 'referral', 'Referral'
        INTERVIEWER = 'interviewer', 'Interviewer'
        INTERNAL_CONTACT = 'internal_contact', 'Internal Contact'
        OTHER = 'other', 'Other'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job = models.ForeignKey(JobOpportunity, on_delete=models.CASCADE, related_name='contact_links')
    contact = models.ForeignKey('contacts.Contact', on_delete=models.CASCADE, related_name='job_links')
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.OTHER)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at', 'id']
        constraints = [models.UniqueConstraint(fields=['job', 'contact'], name='unique_job_contact')]

    def clean(self):
        super().clean()
        if self.job_id and self.contact_id and self.job.workspace_id != self.contact.workspace_id:
            raise ValidationError({'contact': 'Select a contact in this job’s workspace.'})

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)


def document_path(instance, filename):
    return f'workspaces/{instance.workspace_id}/jobs/{instance.job_id}/{uuid.uuid4().hex}{Path(filename).suffix.lower()}'


class JobDocument(models.Model):
    class DocumentType(models.TextChoices):
        RESUME = 'resume', 'Resume'
        COVER_LETTER = 'cover_letter', 'Cover Letter'
        OTHER = 'other', 'Other'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('core.Workspace', on_delete=models.CASCADE, related_name='documents')
    job = models.ForeignKey(JobOpportunity, on_delete=models.CASCADE, related_name='documents')
    document_type = models.CharField(max_length=20, choices=DocumentType.choices, default=DocumentType.OTHER)
    file = models.FileField(upload_to=document_path, max_length=255)
    original_filename = models.CharField(max_length=255)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='job_documents')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at', 'id']

    def clean(self):
        super().clean()
        if self.job_id and self.workspace_id and self.job.workspace_id != self.workspace_id:
            raise ValidationError('Document and job must belong to the same workspace.')

    @property
    def is_pdf(self):
        return Path(self.file.name).suffix.lower() == ".pdf"

    def __str__(self):
        return self.original_filename

    def get_absolute_url(self):
        return self.job.get_absolute_url()

# Registered here so Django discovers the separate holding-zone model.
from .saved_models import SavedJob  # noqa: E402,F401
