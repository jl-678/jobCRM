from django.core.management.base import BaseCommand

from outbound_email.models import OutboundEmail
from outbound_email.services import recover_interrupted, reconcile_activity


class Command(BaseCommand):
    help = 'Mark stale attempts Unknown and reconcile accepted emails. Never sends email.'

    def add_arguments(self, parser):
        parser.add_argument('--workspace', help='Limit recovery to a workspace UUID.')

    def handle(self, *args, **options):
        records = OutboundEmail.objects.all()
        if options['workspace']:
            records = records.filter(workspace_id=options['workspace'])
        recovered = recover_interrupted(records)
        reconciled = 0
        for record in records.filter(status='accepted', purpose='outreach', activity__isnull=True).select_related('workspace'):
            reconcile_activity(record.pk, record.workspace)
            reconciled += 1
        self.stdout.write(f'Marked {recovered} interrupted attempts Unknown; reconciled {reconciled} activities. No email sent.')
