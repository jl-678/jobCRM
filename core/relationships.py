from django.core.exceptions import ValidationError


def validate_relationships(record):
    errors = {}
    for name in ('company', 'job'):
        if getattr(record, f'{name}_id') and record.workspace_id:
            if getattr(record, name).workspace_id != record.workspace_id:
                errors[name] = 'Select a record in your workspace.'
    if record.company_id and record.job_id and record.company_id != record.job.company_id:
        errors['company'] = 'Company must match the selected job’s company. Leave company empty for a job without one.'
    if errors:
        raise ValidationError(errors)
