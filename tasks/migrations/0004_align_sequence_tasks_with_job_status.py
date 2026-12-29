from django.db import migrations
from django.utils import timezone


def align_tasks(apps, schema_editor):
    Task = apps.get_model('tasks', 'Task')
    linked = Task.objects.using(schema_editor.connection.alias).filter(
        outreach_follow_up__isnull=False, status__in=['open', 'paused'])
    linked.filter(outreach_follow_up__sequence__job__status__in=['closed', 'rejected', 'withdrawn']).update(
        status='cancelled', completed_at=None, updated_at=timezone.now())
    linked.filter(status='open', outreach_follow_up__sequence__job__status='on_hold').update(
        status='paused', completed_at=None, updated_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ('tasks', '0003_remove_task_task_completion_consistent_and_more'),
        ('outreach', '0001_initial'),
    ]
    operations = [migrations.RunPython(align_tasks, migrations.RunPython.noop)]
