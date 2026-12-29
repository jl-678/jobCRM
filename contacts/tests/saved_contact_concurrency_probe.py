"""Exercise conversion using separate connections against an isolated SQLite file."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import django
django.setup()

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections

from companies.models import Company
from contacts.models import Contact
from contacts.saved_models import SavedContact
from contacts.saved_services import convert, save_entry


def main():
    call_command('migrate', verbosity=0, interactive=False)
    user = get_user_model().objects.create_user('conversion-race-owner')
    workspace = user.memberships.get().workspace
    entry = save_entry(workspace=workspace, data={'first_name': 'Concurrent', 'notes': 'Saved reasoning'})
    ready = Barrier(2)

    def run():
        try:
            ready.wait(timeout=10)
            result, created = convert(workspace=workspace, identifier=entry.pk,
                data={'new_company_name': 'One company'})
            return result.converted_contact_id, created
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run), pool.submit(run)]
        results = [future.result(timeout=15) for future in futures]
    assert results[0][0] == results[1][0]
    assert sorted(item[1] for item in results) == [False, True]
    assert Contact.objects.count() == Company.objects.count() == 1
    saved = SavedContact.objects.get()
    assert saved.status == 'converted' and saved.notes == 'Saved reasoning'
    connections.close_all()


if __name__ == '__main__':
    main()
