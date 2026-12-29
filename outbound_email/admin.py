from django.contrib import admin

from .models import OutboundEmail


@admin.register(OutboundEmail)
class OutboundEmailAdmin(admin.ModelAdmin):
    list_display = ['subject', 'recipient', 'workspace', 'purpose', 'status', 'attempted_at']
    list_filter = ['status', 'purpose']
    search_fields = ['subject', 'recipient', 'message_id']

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
