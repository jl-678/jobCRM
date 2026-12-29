from pathlib import Path
from django.conf import settings
from django.core.checks import Error, register


@register()
def private_document_storage(app_configs, **kwargs):
    media = Path(settings.MEDIA_ROOT).resolve()
    public_roots = [settings.STATIC_ROOT]
    public_roots.extend(entry[1] if isinstance(entry, (tuple, list)) else entry for entry in settings.STATICFILES_DIRS)
    roots = [Path(root).resolve() for root in public_roots if root]
    errors = []
    if any(media.is_relative_to(root) or root.is_relative_to(media) for root in roots):
        errors.append(Error('MEDIA_ROOT and static directories must not overlap.', id='jobs.E001'))
    database = settings.DATABASES['default']
    if database['ENGINE'] == 'django.db.backends.sqlite3' and database['NAME'] != ':memory:':
        path = Path(database['NAME']).resolve()
        if any(path.is_relative_to(root) for root in roots):
            errors.append(Error('The SQLite database must be outside public static directories.', id='jobs.E002'))
    return errors
