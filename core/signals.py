from django.core.exceptions import ValidationError
from django.db.models.signals import m2m_changed


def validate_workspace_addition(sender, instance, action, model, pk_set, using, **kwargs):
    if action == 'pre_add' and pk_set:
        if model.objects.using(using).filter(pk__in=pk_set).exclude(workspace_id=instance.workspace_id).exists():
            raise ValidationError('Related records must belong to the same workspace.')


def register_relationship_guards():
    from activities.models import Activity
    from tasks.models import Task
    from jobs.models import JobOpportunity
    for model in (Activity, Task, JobOpportunity):
        m2m_changed.connect(validate_workspace_addition, sender=model.contacts.through,
                            dispatch_uid=f'workspace_guard_{model._meta.label}')
