from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    readonly_fields = ("id",)
    fieldsets = BaseUserAdmin.fieldsets + (("Identifier", {"fields": ("id",)}),)
