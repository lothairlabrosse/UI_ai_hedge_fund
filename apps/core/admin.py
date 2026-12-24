"""Journal d'audit dans `/django-admin/` — lecture seule : une trace ne se modifie pas.

Le back-office sur mesure (`apps.admin_ui`) a sa propre vue en S2 (PRD §6.9).
"""

from __future__ import annotations

from django.contrib import admin

from apps.core.models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "actor", "target_type", "target_id", "ip")
    list_filter = ("action", "target_type")
    search_fields = ("action", "target_id", "actor__email")
    readonly_fields = ("actor", "action", "target_type", "target_id", "detail", "ip", "created_at")
    date_hierarchy = "created_at"

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False
