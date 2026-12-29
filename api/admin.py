from django.contrib import admin

from .models import ApiWriteAudit


@admin.register(ApiWriteAudit)
class ApiWriteAuditAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'source', 'action', 'user', 'token_name', 'resource_id')
    list_filter = ('source', 'action')
    readonly_fields = tuple(field.name for field in ApiWriteAudit._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
