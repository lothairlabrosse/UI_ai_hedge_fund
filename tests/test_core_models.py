"""Le journal d'audit `AuditLog` (PRD §6.4) — le modèle ; la vue arrive en S2."""

from __future__ import annotations

import pytest
from freezegun import freeze_time

from apps.core.models import AuditLog

pytestmark = pytest.mark.django_db


def test_an_audit_entry_records_who_did_what_on_what(admin_user):
    entry = AuditLog.objects.create(
        actor=admin_user,
        action="client.invited",
        target_type="user",
        target_id="7",
        detail={"email": "invite@example.com"},
        ip="203.0.113.10",
    )

    assert entry.actor == admin_user
    assert entry.detail == {"email": "invite@example.com"}
    assert entry.ip == "203.0.113.10"
    assert str(entry) == "client.invited · user:7"
    assert entry.created_at is not None


def test_a_system_action_has_no_actor():
    """La sync planifiée n'a pas d'utilisateur : `actor` reste NULL."""
    entry = AuditLog.objects.create(action="portfolio.synced", target_type="portfolio", target_id="alpha")

    assert entry.actor is None and entry.detail == {} and entry.ip is None
    assert str(entry) == "portfolio.synced · portfolio:alpha"


def test_an_audit_entry_outlives_its_actor(admin_user):
    entry = AuditLog.objects.create(actor=admin_user, action="client.created", target_id="3")

    admin_user.delete()

    entry.refresh_from_db()
    assert entry.actor is None and entry.action == "client.created"


def test_audit_entries_are_listed_newest_first():
    with freeze_time("2026-12-23 09:00:00"):
        old = AuditLog.objects.create(action="client.created")
    with freeze_time("2026-12-24 09:00:00"):
        new = AuditLog.objects.create(action="client.invited")

    assert list(AuditLog.objects.all()) == [new, old]


def test_the_journal_is_indexed_by_target():
    index = AuditLog._meta.indexes[0]

    assert index.fields == ["target_type", "target_id"]
