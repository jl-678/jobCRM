from django.db.models.functions import Lower

from .models import Company


def company_choices(workspace):
    return Company.objects.filter(workspace=workspace).order_by(Lower('name'), 'name', 'id')
