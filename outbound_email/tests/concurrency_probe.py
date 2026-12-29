"""Run only against the temporary file-backed database supplied by test_concurrency."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Barrier, Event, Lock
from unittest.mock import patch

import django
django.setup()

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connections, transaction

from activities.models import Activity
from contacts.models import Contact
from outbound_email import services
from outbound_email.models import OutboundEmail


def main():
    call_command('migrate', verbosity=0, interactive=False)
    user = get_user_model().objects.create_superuser('concurrency-owner', email='owner@example.com', password=None)
    workspace = user.memberships.get().workspace
    contact = Contact.objects.create(workspace=workspace, first_name='Alice', email='alice@example.com')

    def draft(subject):
        return services.save_draft(user=user, workspace=workspace, contact=contact, data=dict(
            recipient=contact.email, subject=subject, body='Hello,\n\n    Keep  spacing.\n',
            creation_token=services.creation_token(user=user, workspace=workspace, contact=contact)))

    record = draft('Concurrent confirmation')
    confirmation = services.confirm_token(record)
    start = Barrier(2)
    entered = Event()
    release = Event()
    lock = Lock()
    calls = []
    claim_persisted = []

    class Backend:
        def open(self):
            pass

        def close(self):
            pass

        def send_messages(self, messages):
            assert not transaction.get_connection().in_atomic_block
            with lock:
                calls.extend(messages)
                claim_persisted.append(OutboundEmail.objects.get(pk=record.pk).status == 'sending')
            entered.set()
            assert release.wait(10), 'Concurrent request failed to finish during SMTP'
            return 1

    def send():
        try:
            start.wait(timeout=10)
            actor = get_user_model().objects.get(pk=user.pk)
            return services.send_email(identifier=record.pk, workspace=workspace, user=actor, token=confirmation).status
        finally:
            connections.close_all()

    with patch('outbound_email.services.get_connection', side_effect=lambda **kwargs: Backend()):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send), pool.submit(send)]
            try:
                assert entered.wait(10), 'No request reached the backend'
                done, _ = wait(futures, timeout=10, return_when=FIRST_COMPLETED)
                assert len(done) == 1
                assert next(iter(done)).result() == 'sending'
            finally:
                release.set()
            results = [future.result(timeout=10) for future in futures]
    assert sorted(results) == ['accepted', 'sending'], results
    assert len(calls) == 1
    assert claim_persisted == [True]
    assert Activity.objects.count() == 1
    record.refresh_from_db()
    assert record.status == 'accepted' and record.activity_id

    editable = draft('Draft survives process restart')
    edit_start = Barrier(2)

    def edit(subject):
        try:
            edit_start.wait(timeout=10)
            services.save_draft(user=user, workspace=workspace, contact=contact, identifier=editable.pk, data=dict(
                revision=editable.revision, recipient=editable.recipient, subject=subject, body=editable.body))
            return 'saved'
        except ValidationError:
            return 'conflict'
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(edit, 'Draft edit A')
        second = pool.submit(edit, 'Draft edit B')
        assert sorted([first.result(timeout=10), second.result(timeout=10)]) == ['conflict', 'saved']

    record.activity.delete()
    reconcile_start = Barrier(2)

    def reconcile():
        try:
            reconcile_start.wait(timeout=10)
            return services.reconcile_activity(record.pk, workspace).activity_id
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reconcile), pool.submit(reconcile)]
        identifiers = [future.result(timeout=10) for future in futures]
    assert identifiers[0] == identifiers[1]
    assert Activity.objects.count() == 1
    assert len(calls) == 1
    connections.close_all()
    print('Concurrent sending, editing, and reconciliation passed.')


if __name__ == '__main__':
    main()
