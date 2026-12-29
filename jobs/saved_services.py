from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from companies.models import Company
from .models import JobOpportunity
from .saved_models import SavedJob, normalized_url


def matching_jobs(workspace, url):
    key = normalized_url(url)
    ids = [job.pk for job in JobOpportunity.objects.filter(workspace=workspace).exclude(job_url='')
           if normalized_url(job.job_url) == key]
    return JobOpportunity.objects.filter(workspace=workspace, pk__in=ids).select_related('company')


@transaction.atomic
def promote(*, saved, data):
    # A conditional WRITE is the first query. This serializes promotion on SQLite
    # too, where select_for_update alone does not lock a saved entry.
    claimed = SavedJob.objects.filter(pk=saved.pk, workspace_id=saved.workspace_id, status='exploring').update(status=F('status'))
    current = SavedJob.objects.get(pk=saved.pk, workspace_id=saved.workspace_id)
    if not claimed:
        if current.status == 'promoted':
            return current
        raise ValidationError('Only Exploring entries can be pursued.')
    matches = matching_jobs(saved.workspace_id, data['url'])
    job = data.get('existing_job')
    if job:
        if not matches.filter(pk=job.pk).exists():
            raise ValidationError('The selected Job no longer matches this URL. Review and try again.')
    else:
        if matches.exists():
            raise ValidationError('A Job with this URL already exists. Select it below to link it.')
        company = data.get('company')
        if data.get('create_company'):
            company = Company(workspace_id=saved.workspace_id, name=data['company_name'])
            company.full_clean()
            company.save()
        if not company or company.workspace_id != saved.workspace_id:
            raise ValidationError('Select a Company in your workspace.')
        job = JobOpportunity(workspace_id=saved.workspace_id, company=company,
                             title=data['job_title'], job_url=data['url'], notes=data.get('notes', ''), status=JobOpportunity.Status.IDENTIFIED,
                             interest=current.interest, outreach_plan=data.get('outreach_plan') or 'not_set')
        job.full_clean()
        job.save()
    # Preserve the original saved metadata; review corrections apply to the Job.
    current.status = SavedJob.Status.PROMOTED
    current.promoted_job = job
    current.promoted_at = timezone.now()
    current.save()
    return current
