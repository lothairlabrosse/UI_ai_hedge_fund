"""Enregistrement minimal pour `/django-admin/` — secours seulement : le back-office sur mesure
est dans `apps.admin_ui` (PRD Q5)."""

from __future__ import annotations

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from apps.accounts.models import ClientProfile, Invitation, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ("email",)
    list_display = ("email", "first_name", "last_name", "role", "is_staff", "is_active", "date_joined")
    list_filter = ("role", "is_staff", "is_superuser", "is_active")
    search_fields = ("email", "first_name", "last_name")
    readonly_fields = ("last_login", "date_joined", "last_login_ip")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Identité", {"fields": ("first_name", "last_name")}),
        (
            "Rôle et permissions",
            {"fields": ("role", "is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        ("Sécurité", {"fields": ("two_factor_enabled", "last_login_ip", "last_login")}),
        ("Dates", {"fields": ("date_joined",)}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "role", "password1", "password2", "is_staff", "is_active"),
            },
        ),
    )


@admin.register(ClientProfile)
class ClientProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "full_name", "company", "phone", "invited_at", "activated_at")
    search_fields = ("user__email", "full_name", "company")
    autocomplete_fields = ("user",)
    readonly_fields = ("invited_at", "activated_at")


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    """Secours : le jeton est généré par la vue d'invitation, jamais saisi à la main."""

    list_display = ("email", "user", "created_by", "created_at", "expires_at", "accepted_at")
    list_filter = ("created_by",)
    search_fields = ("email", "user__email")
    readonly_fields = ("token_hash", "created_at")
