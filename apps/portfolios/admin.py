"""Enregistrement dans `/django-admin/` — secours le temps que le back-office sur mesure
(`apps.admin_ui`) prenne le relais en S1/S2 (PRD Q5)."""

from __future__ import annotations

from django.contrib import admin

from apps.portfolios.models import Job, LedgerPoint, Portfolio, SyncRun


@admin.register(Portfolio)
class PortfolioAdmin(admin.ModelAdmin):
    list_display = ("name", "display_name", "client", "base_currency", "is_active", "last_synced_at")
    list_filter = ("is_active", "base_currency", "auto_sync")
    search_fields = ("name", "display_name", "client__email")
    autocomplete_fields = ("client",)
    readonly_fields = ("created_at", "updated_at", "last_synced_at")


@admin.register(LedgerPoint)
class LedgerPointAdmin(admin.ModelAdmin):
    list_display = ("portfolio", "session", "nav", "cash", "benchmark", "rebalance", "ingested_at")
    list_filter = ("portfolio", "rebalance")
    search_fields = ("portfolio__name", "session")
    readonly_fields = ("ingested_at",)
    date_hierarchy = "ingested_at"


@admin.register(SyncRun)
class SyncRunAdmin(admin.ModelAdmin):
    list_display = ("portfolio", "started_at", "finished_at", "status", "points_added")
    list_filter = ("status",)
    search_fields = ("portfolio__name",)


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ("kind", "portfolio", "status", "requested_by", "created_at", "finished_at")
    list_filter = ("kind", "status")
    search_fields = ("portfolio__name", "requested_by__email", "rq_job_id")
    readonly_fields = ("created_at", "started_at", "finished_at")
