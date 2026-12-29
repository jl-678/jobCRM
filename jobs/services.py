from pathlib import Path

from django.db import transaction

from .models import JobDocument
from .signals import delete_stored_file


def save_documents(*, job, user, files, document_types):
    """Save a validated batch atomically and undo storage writes on failure."""
    documents = []
    try:
        with transaction.atomic(durable=True):
            for upload, kind in zip(files, document_types, strict=True):
                document = JobDocument(
                    job=job, workspace=job.workspace, uploaded_by=user,
                    file=upload, document_type=kind,
                    original_filename=''.join(c for c in Path(upload.name.replace(chr(92), '/')).name if ord(c) >= 32 and ord(c) != 127)[:255],
                )
                # Track before save so a failure after writing this file is covered.
                documents.append(document)
                document.save()
    except Exception:
        for document in documents:
            if document.file.name and document.file._committed:
                delete_stored_file(document.file.storage, document.file.name)
        raise
    return documents
