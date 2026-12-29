from datetime import timedelta

from django.conf import settings
from django.db.models import BooleanField, Case, Max, Q, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import JobOpportunity


def with_inactivity(queryset, workspace):
    """Use explicit job activity only, regardless of record edits or page views."""
    cutoff = timezone.now() - timedelta(days=settings.JOB_INACTIVITY_DAYS)
    return queryset.annotate(
        last_activity_at=Max('activities__occurred_at', filter=Q(activities__workspace=workspace)),
    ).annotate(
        last_relevant_at=Coalesce('last_activity_at', 'created_at'),
    ).annotate(
        is_inactive=Case(
            When(Q(status__in=JobOpportunity.ACTIVE_STATUSES) & Q(last_relevant_at__lt=cutoff), then=Value(True)),
            default=Value(False), output_field=BooleanField(),
        ),
    )
