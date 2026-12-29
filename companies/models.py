import uuid
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse


class Company(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("core.Workspace", on_delete=models.CASCADE, related_name="companies")
    name = models.CharField(max_length=255)
    website = models.URLField(blank=True, validators=[URLValidator(schemes=["http", "https"])])
    industry = models.CharField(max_length=150, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "id"]
        constraints = [models.UniqueConstraint(Lower("name"), "workspace", name="unique_company_name_in_workspace")]

    def clean(self):
        super().clean()
        self.name = " ".join(self.name.split())
        if not self.name:
            raise ValidationError({"name": "Enter a company name."})
        if self.workspace_id and Company.objects.filter(workspace_id=self.workspace_id, name__iexact=self.name).exclude(pk=self.pk).exists():
            raise ValidationError({"name": "A company with this name already exists in your workspace."})

    def save(self, *args, **kwargs):
        self.name = " ".join(self.name.split())
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("companies:detail", args=[self.pk])
