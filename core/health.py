import logging
from django.db import DatabaseError, connection
from django.http import HttpResponse
from django.views.decorators.http import require_safe

logger = logging.getLogger(__name__)


@require_safe
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except DatabaseError:
        logger.warning('Health check database connection unavailable')
        response = HttpResponse('unavailable\n', status=503, content_type='text/plain')
    else:
        response = HttpResponse('ok\n', content_type='text/plain')
    response['Cache-Control'] = 'no-store'
    return response
