"""Exercise follow-up deduplication on an isolated file-backed SQLite database."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import django
django.setup()

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections

from activities.models import Activity
from contacts.models import Contact
from outreach.forms import FollowUpForm
from outreach.models import OutreachSequence, OutreachFollowUp
from outreach.services import ensure_sequences, create_follow_up
from tasks.models import Task


def main():
    call_command('migrate', verbosity=0, interactive=False)
    user = get_user_model().objects.create_user('concurrent-outreach-owner')
    workspace = user.memberships.get().workspace
    contact = Contact.objects.create(workspace=workspace, first_name='Alice')
    activity = Activity.objects.create(workspace=workspace, created_by=user, subject='LinkedIn introduction', outreach_stage='touch_1')
    activity.contacts.add(contact)
    ensure_sequences(activity)
    sequence = OutreachSequence.objects.get()
    ready = Barrier(2)

    def create():
        try:
            own_sequence = OutreachSequence.objects.get(pk=sequence.pk)
            form = FollowUpForm({'title': 'Warm follow-up', 'due_date': '2027-01-12', 'reminder_mode': 'off'},
                sequence=own_sequence, user=user, workspace=workspace)
            assert form.is_valid(), form.errors
            ready.wait(timeout=10)
            return create_follow_up(sequence_id=sequence.pk, workspace=workspace, user=user, stage='touch_2', form=form).pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(create), pool.submit(create)]
        ids = [future.result(timeout=15) for future in futures]
    assert ids[0] == ids[1]
    assert Task.objects.count() == 1
    assert OutreachFollowUp.objects.count() == 1
    assert Activity.objects.count() == 1
    connections.close_all()


if __name__ == '__main__':
    main()
