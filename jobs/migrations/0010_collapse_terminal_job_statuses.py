"""Collapse retired terminal statuses (rejected, withdrawn) into closed."""
from zoneinfo import ZoneInfo

from django.db import migrations, models
from django.utils import timezone

RETIRED_TERMINAL = ('rejected', 'withdrawn')


def collapse_terminal_statuses(apps, schema_editor):
    Job = apps.get_model('jobs', 'JobOpportunity')
    today = timezone.localdate(timezone=ZoneInfo('America/New_York')).isoformat()
    queryset = Job.objects.using(schema_editor.connection.alias).filter(status__in=RETIRED_TERMINAL)
    for job in queryset.iterator():
        line = f"[{today}] Status migration: status was {job.status}; collapsed into closed."
        notes = '\n'.join(filter(None, [job.notes, line]))
        Job.objects.using(schema_editor.connection.alias).filter(pk=job.pk).update(
            status='closed', notes=notes,
        )


class Migration(migrations.Migration):
    atomic = True
    dependencies = [('jobs', '0009_job_fields')]
    operations = [
        migrations.RunPython(collapse_terminal_statuses),
        migrations.AlterField(
            model_name='jobopportunity',
            name='status',
            field=models.CharField(
                choices=[
                    ('identified', 'Identified'),
                    ('applied', 'Applied'),
                    ('interviewing', 'Interviewing'),
                    ('offer', 'Offer'),
                    ('on_hold', 'On Hold'),
                    ('closed', 'Closed'),
                ],
                db_index=True,
                default='identified',
                help_text='Where is the application in the hiring process?',
                max_length=20,
            ),
        ),
    ]
