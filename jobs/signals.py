import logging
from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from .models import JobDocument

logger = logging.getLogger(__name__)


def delete_stored_file(storage, name):
    try:
        storage.delete(name)
    except OSError:
        logger.exception('Document file cleanup failed; administrative cleanup required: %s', name)


@receiver(post_delete, sender=JobDocument)
def cleanup_document(sender, instance, using, **kwargs):
    if instance.file.name:
        storage, name = instance.file.storage, instance.file.name
        transaction.on_commit(lambda: delete_stored_file(storage, name), using=using)
