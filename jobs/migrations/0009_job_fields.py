"""Preserve the old outreach decision before renaming priority to interest.

Use migrate_job_fields for a dry run, backup and before/after review report.
Data conversion is deliberately irreversible: restore the backup to roll back.
"""
from zoneinfo import ZoneInfo
from django.db import migrations, models
from django.utils import timezone

PRIORITY_PLANS = {'high': 'full_sequence', 'medium': 'qualify_first', 'low': 'apply_only'}
STATUS_MAP = {'applied_working': 'applied', 'networking': 'identified'}


def migrate_fields(apps, schema_editor):
    Job = apps.get_model('jobs', 'JobOpportunity')
    today = timezone.localdate(timezone=ZoneInfo('America/New_York')).isoformat()
    for job in Job.objects.using(schema_editor.connection.alias).all().iterator():
        mapped_plan = PRIORITY_PLANS[job.priority]
        plan = 'full_sequence' if job.status == 'applied_working' else mapped_plan
        values = {'outreach_plan': plan, 'status': STATUS_MAP.get(job.status, job.status)}
        if job.status in STATUS_MAP or plan != mapped_plan:
            line = f"[{today}] Field migration: status was {job.status}; priority was {job.priority}; outreach plan set to {plan}."
            values['notes'] = '\n'.join(filter(None, [job.notes, line]))
        # Historical models and queryset updates bypass task/sequence side effects,
        # and preserve updated_at and every existing networking status.
        Job.objects.using(schema_editor.connection.alias).filter(pk=job.pk).update(**values)


class Migration(migrations.Migration):
    atomic = True
    dependencies = [('jobs', '0008_jobcontact_updated_at')]
    operations = [
        migrations.AddField(model_name='jobopportunity', name='outreach_plan', field=models.CharField(choices=[('not_set', 'Not set'), ('warm_intro_first', 'Warm intro first'), ('full_sequence', 'Full sequence'), ('qualify_first', 'Qualify first'), ('apply_only', 'Apply only')], db_index=True, default='not_set', help_text='Which outreach will you run with the hiring team?', max_length=20)),
        migrations.RunPython(migrate_fields),
        migrations.RenameField(model_name='jobopportunity', old_name='priority', new_name='interest'),
        migrations.RenameField(model_name='savedjob', old_name='priority', new_name='interest'),
        migrations.AlterField(model_name='jobopportunity', name='interest', field=models.CharField(choices=[('low', 'Low'), ('medium', 'Medium'), ('high', 'High')], db_index=True, default='medium', help_text='How much do you want this job?', max_length=10)),
        migrations.AlterField(model_name='jobopportunity', name='networking_status', field=models.CharField(choices=[('not_assessed', 'Not assessed'), ('cold', 'Cold / no connection'), ('outreach_underway', 'Outreach underway'), ('warm_connection', 'Warm connection'), ('referral_secured', 'Referral secured'), ('engaged', 'Engaged')], db_index=True, default='not_assessed', help_text='How far has outreach through your network progressed?', max_length=20)),
        migrations.AlterField(model_name='jobopportunity', name='status', field=models.CharField(choices=[('identified', 'Identified'), ('applied', 'Applied'), ('interviewing', 'Interviewing'), ('offer', 'Offer'), ('on_hold', 'On Hold'), ('rejected', 'Rejected'), ('withdrawn', 'Withdrawn'), ('closed', 'Closed')], db_index=True, default='identified', help_text='Where is the application in the hiring process?', max_length=20)),
    ]
