import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models, router, transaction


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    exploring_sort = models.CharField(max_length=20, default='company', editable=False)

    def save(self, *args, **kwargs):
        """Create the account and its private workspace as one operation."""
        from core.models import Workspace, WorkspaceMembership

        adding = self._state.adding
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            super().save(*args, **kwargs)
            if adding:
                workspace = Workspace.objects.using(using).create(
                    name=f"{self.username}'s workspace"
                )
                WorkspaceMembership.objects.using(using).create(
                    workspace=workspace,
                    user=self,
                    role=WorkspaceMembership.Role.OWNER,
                )
