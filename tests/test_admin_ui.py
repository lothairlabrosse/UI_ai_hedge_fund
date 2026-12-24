"""Back-office S1 (PRD §5.1, §6.4, §6.9) : clients, portefeuilles, journal d'audit.

Chaque action est un POST dédié : elle laisse une ligne d'audit et redirige vers la fiche
du client. Un client connecté reçoit un `403` ; un visiteur anonyme part sur `/login/`.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.accounts import invitations
from apps.accounts.models import Invitation
from apps.core.models import AuditLog
from apps.portfolios.models import LedgerPoint, Portfolio

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def invited_client(admin_user):
    """Un client invité par l'admin : compte inactif + invitation en attente."""
    issued = invitations.invite_client(
        email="camille@example.com", first_name="Camille", last_name="Martin", invited_by=admin_user
    )
    return issued.invitation.user


@pytest.fixture
def portfolio():
    return Portfolio.objects.create(
        name="momentum-cac40", display_name="Momentum CAC 40", base_currency="EUR"
    )


@pytest.fixture
def admin_client(client, admin_user):
    """Client de test connecté en administrateur métier."""
    client.force_login(admin_user)
    return client


# --- Garde d'accès ----------------------------------------------------------


def test_an_anonymous_visitor_is_sent_to_the_login_page(client):
    response = client.get(reverse("admin_client_list"))

    assert response.status_code == 302
    assert response.headers["Location"].startswith(reverse("login"))


def test_a_client_can_not_open_the_back_office(client, client_user):
    client.force_login(client_user)

    for name in ("admin_client_list", "admin_portfolio_list", "admin_audit_list"):
        assert client.get(reverse(name)).status_code == 403


def test_a_client_can_not_fire_an_admin_action(client, client_user, invited_client):
    client.force_login(client_user)

    response = client.post(reverse("admin_client_deactivate", args=[invited_client.pk]))

    assert response.status_code == 403
    invited_client.refresh_from_db()
    assert invited_client.is_active is False
    assert AuditLog.objects.filter(action="client.deactivated").count() == 0


def test_an_admin_gets_the_back_office_sidebar(admin_client):
    body = admin_client.get(reverse("admin_client_list")).content.decode()

    assert reverse("admin_client_list") in body
    assert reverse("admin_portfolio_list") in body
    assert reverse("admin_audit_list") in body
    assert "Journal d'audit" in body


def test_admin_actions_refuse_get(admin_client, invited_client):
    response = admin_client.get(reverse("admin_client_deactivate", args=[invited_client.pk]))

    assert response.status_code == 405


# --- Liste et fiche client --------------------------------------------------


def test_the_client_list_shows_the_invited_badge(admin_client, invited_client):
    response = admin_client.get(reverse("admin_client_list"))

    body = response.content.decode()
    assert response.status_code == 200
    assert "camille@example.com" in body
    assert "invité" in body


def test_the_client_list_searches_on_name_and_email(admin_client, invited_client):
    other = User.objects.create_user(email="autre@example.com", password="mot-de-passe-de-test-4")
    url = reverse("admin_client_list")

    by_email = admin_client.get(url, {"q": "camille@example"}).content.decode()
    by_name = admin_client.get(url, {"q": "Martin"}).content.decode()
    by_other = admin_client.get(url, {"q": "autre"}).content.decode()

    assert "camille@example.com" in by_email and "autre@example.com" not in by_email
    assert "camille@example.com" in by_name
    assert "autre@example.com" in by_other and "camille@example.com" not in by_other
    assert other.is_active is True


def test_the_client_list_filters_on_status(admin_client, invited_client):
    active = User.objects.create_user(email="actif@example.com", password="mot-de-passe-de-test-5")
    url = reverse("admin_client_list")

    invited = admin_client.get(url, {"status": "invited"}).content.decode()
    actives = admin_client.get(url, {"status": "active"}).content.decode()

    assert "camille@example.com" in invited and "actif@example.com" not in invited
    assert "actif@example.com" in actives and "camille@example.com" not in actives
    assert active.is_active


def test_the_client_detail_shows_the_profile_portfolio_and_invitation(
    admin_client, invited_client, portfolio
):
    portfolio.client = invited_client
    portfolio.save()

    response = admin_client.get(reverse("admin_client_detail", args=[invited_client.pk]))

    body = response.content.decode()
    assert response.status_code == 200
    assert "Camille Martin" in body
    assert "momentum-cac40" in body
    assert "Invitations" in body
    assert reverse("admin_client_assign_portfolio", args=[invited_client.pk]) in body
    assert reverse("admin_client_resend_invitation", args=[invited_client.pk]) in body


def test_the_client_detail_renders_without_a_profile(admin_client, client_user):
    response = admin_client.get(reverse("admin_client_detail", args=[client_user.pk]))

    assert response.status_code == 200
    assert "Aucun portefeuille affecté" in response.content.decode()


def test_the_client_detail_counts_the_ledger_points_and_links_the_audit(
    admin_client, invited_client, portfolio
):
    portfolio.client = invited_client
    portfolio.save()
    for session in ("2026-01-15", "2026-01-16"):
        LedgerPoint.objects.create(
            portfolio=portfolio,
            session=session,
            nav="100000.0000",
            cash="5000.0000",
            benchmark="CAC40",
            benchmark_close="7500.0000",
        )

    body = admin_client.get(reverse("admin_client_detail", args=[invited_client.pk])).content.decode()

    assert "2 points en base" in body
    assert f"{reverse('admin_audit_list')}?target=user" in body


def test_an_admin_account_is_not_reachable_from_the_back_office(admin_client, admin_user):
    response = admin_client.get(reverse("admin_client_detail", args=[admin_user.pk]))

    assert response.status_code == 404


# --- Inviter, renvoyer, annuler ---------------------------------------------


def test_creating_a_client_sends_the_invitation_and_audits_it(admin_client, admin_user, mailoutbox):
    payload = {
        "email": "Camille@Example.com",
        "first_name": "Camille",
        "last_name": "Martin",
        "company": "Acme",
        "notes": "Premier client.",
    }

    response = admin_client.post(reverse("admin_client_create"), payload)

    client_account = User.objects.get(email="camille@example.com")
    assert response.status_code == 302
    assert response.headers["Location"] == reverse("admin_client_detail", args=[client_account.pk])
    assert client_account.is_active is False and client_account.has_usable_password() is False
    assert client_account.profile.company == "Acme"
    assert client_account.profile.notes == "Premier client."
    assert Invitation.objects.filter(user=client_account, accepted_at__isnull=True).count() == 1
    assert len(mailoutbox) == 1 and mailoutbox[0].to == ["camille@example.com"]
    entry = AuditLog.objects.get(action="client.invited")
    assert entry.actor == admin_user and entry.target_id == str(client_account.pk)
    assert entry.detail["email_sent"] is True
    assert entry.ip is not None


def test_an_email_already_taken_is_refused_on_creation(admin_client, invited_client):
    response = admin_client.post(
        reverse("admin_client_create"), {"email": "camille@example.com", "first_name": "Camille"}
    )

    assert response.status_code == 200
    assert "Un compte existe déjà pour cette adresse." in response.content.decode()
    assert User.objects.filter(email="camille@example.com").count() == 1


def test_resending_the_invitation_issues_a_new_link(admin_client, invited_client, mailoutbox):
    response = admin_client.post(reverse("admin_client_resend_invitation", args=[invited_client.pk]))

    assert response.status_code == 302
    assert invitations.pending_invitation(email="camille@example.com") is not None
    assert Invitation.objects.filter(email="camille@example.com").count() == 2
    assert len(mailoutbox) == 1
    entry = AuditLog.objects.get(action="client.invitation_resent")
    assert entry.target_id == str(invited_client.pk)


def test_cancelling_the_invitation_expires_it(admin_client, invited_client):
    response = admin_client.post(reverse("admin_client_cancel_invitation", args=[invited_client.pk]))

    assert response.status_code == 302
    assert invitations.pending_invitation(email="camille@example.com") is None
    assert Invitation.objects.filter(accepted_at__isnull=True).count() == 1  # la trace reste
    assert AuditLog.objects.get(action="client.invitation_cancelled").detail["cancelled"] == 1


# --- Désactiver, réactiver --------------------------------------------------


def test_deactivating_a_client_closes_its_sessions_and_invitations(admin_client, invited_client):
    invited_client.is_active = True
    invited_client.save(update_fields=["is_active"])

    response = admin_client.post(reverse("admin_client_deactivate", args=[invited_client.pk]))

    invited_client.refresh_from_db()
    assert response.status_code == 302
    assert invited_client.is_active is False
    assert invitations.pending_invitation(email="camille@example.com") is None
    entry = AuditLog.objects.get(action="client.deactivated")
    assert entry.detail["changed"] is True


def test_reactivating_a_client_requires_a_password(admin_client, invited_client):
    response = admin_client.post(reverse("admin_client_activate", args=[invited_client.pk]))

    invited_client.refresh_from_db()
    assert response.status_code == 302
    assert invited_client.is_active is False  # pas de mot de passe : il faut réinviter
    entry = AuditLog.objects.get(action="client.activated")
    assert entry.detail["changed"] is False


def test_reactivating_a_client_with_a_password_lets_it_sign_in_again(admin_client, invited_client):
    invited_client.set_password("mot-de-passe-de-test-6")
    invited_client.is_active = False
    invited_client.save()

    admin_client.post(reverse("admin_client_activate", args=[invited_client.pk]))

    invited_client.refresh_from_db()
    assert invited_client.is_active is True
    assert AuditLog.objects.get(action="client.activated").detail["changed"] is True


# --- Affectation du portefeuille (1 client = 1 portefeuille) -----------------


def test_assigning_a_free_portfolio_links_it_to_the_client(admin_client, invited_client, portfolio):
    response = admin_client.post(
        reverse("admin_client_assign_portfolio", args=[invited_client.pk]), {"portfolio": portfolio.pk}
    )

    portfolio.refresh_from_db()
    assert response.status_code == 302
    assert portfolio.client == invited_client
    assert invited_client.portfolio == portfolio
    entry = AuditLog.objects.get(action="client.portfolio_assigned")
    assert entry.detail == {"email": "camille@example.com", "portfolio": "momentum-cac40"}


def test_changing_the_portfolio_requires_the_replace_checkbox(admin_client, invited_client, portfolio):
    portfolio.client = invited_client
    portfolio.save()
    other = Portfolio.objects.create(name="value-europe", base_currency="EUR")
    url = reverse("admin_client_assign_portfolio", args=[invited_client.pk])

    refused = admin_client.post(url, {"portfolio": other.pk})
    portfolio.refresh_from_db()

    assert refused.status_code == 302
    assert portfolio.client == invited_client  # refusé : rien n'a bougé
    assert AuditLog.objects.filter(action="client.portfolio_assigned").count() == 0

    accepted = admin_client.post(url, {"portfolio": other.pk, "replace": "on"})
    portfolio.refresh_from_db()
    other.refresh_from_db()

    assert accepted.status_code == 302
    assert portfolio.client is None and other.client == invited_client
    assert AuditLog.objects.get(action="client.portfolio_assigned").detail["replaced"] == "momentum-cac40"


def test_removing_the_portfolio_frees_it(admin_client, invited_client, portfolio):
    portfolio.client = invited_client
    portfolio.save()

    response = admin_client.post(reverse("admin_client_remove_portfolio", args=[invited_client.pk]))

    portfolio.refresh_from_db()
    assert response.status_code == 302
    assert portfolio.client is None
    assert AuditLog.objects.get(action="client.portfolio_removed").detail["portfolio"] == "momentum-cac40"


def test_a_taken_portfolio_is_not_offered_to_another_client(admin_client, invited_client, portfolio):
    owner = User.objects.create_user(email="proprietaire@example.com", password="mot-de-passe-de-test-7")
    portfolio.client = owner
    portfolio.save()

    response = admin_client.post(
        reverse("admin_client_assign_portfolio", args=[invited_client.pk]), {"portfolio": portfolio.pk}
    )

    portfolio.refresh_from_db()
    assert response.status_code == 302
    assert portfolio.client == owner
    assert AuditLog.objects.filter(action="client.portfolio_assigned").count() == 0


# --- Suppression (purge RGPD) ----------------------------------------------


def test_deleting_a_client_purges_the_profile_and_invitations_but_keeps_the_audit(
    admin_client, invited_client, portfolio
):
    portfolio.client = invited_client
    portfolio.save()
    pk = invited_client.pk

    response = admin_client.post(reverse("admin_client_delete", args=[pk]))

    assert response.status_code == 302
    assert response.headers["Location"] == reverse("admin_client_list")
    assert not User.objects.filter(pk=pk).exists()
    assert not Invitation.objects.filter(email="camille@example.com").exists()
    portfolio.refresh_from_db()
    assert portfolio.client is None
    entry = AuditLog.objects.get(action="client.deleted")
    assert entry.target_id == str(pk)
    assert entry.detail == {"email": "camille@example.com", "portfolio": "momentum-cac40"}


# --- Portefeuilles (PRD §5.1.2) --------------------------------------------


def test_the_portfolio_list_shows_the_mapping_and_who_owns_it(admin_client, invited_client, portfolio):
    portfolio.client = invited_client
    portfolio.save()

    response = admin_client.get(reverse("admin_portfolio_list"))

    body = response.content.decode()
    assert response.status_code == 200
    assert "momentum-cac40" in body
    assert "Camille Martin" in body


def test_the_portfolio_list_flags_the_free_ones(admin_client, portfolio):
    body = admin_client.get(reverse("admin_portfolio_list")).content.decode()

    assert "non affecté" in body
    assert "momentum-cac40" in body


def test_creating_a_portfolio_maps_a_fund_and_audits_it(admin_client, admin_user, invited_client):
    payload = {
        "name": "momentum-cac40",
        "display_name": "Momentum CAC 40",
        "base_currency": "EUR",
        "client": invited_client.pk,
        "is_active": "on",
        "auto_sync": "on",
        "show_tournament": "on",
    }

    response = admin_client.post(reverse("admin_portfolio_create"), payload)

    created = Portfolio.objects.get(name="momentum-cac40")
    assert response.status_code == 302
    assert response.headers["Location"] == reverse("admin_portfolio_detail", args=["momentum-cac40"])
    assert created.client == invited_client
    assert created.is_active is True and created.auto_sync is True
    entry = AuditLog.objects.get(action="portfolio.created")
    assert entry.actor == admin_user
    assert entry.target_type == "portfolio" and entry.target_id == str(created.pk)
    assert entry.detail == {"name": "momentum-cac40", "client": "camille@example.com"}


def test_a_client_can_not_hold_two_portfolios(admin_client, invited_client, portfolio):
    portfolio.client = invited_client
    portfolio.save()

    response = admin_client.post(
        reverse("admin_portfolio_create"),
        {"name": "value-europe", "base_currency": "EUR", "client": invited_client.pk},
    )

    assert response.status_code == 200
    assert "a déjà un portefeuille" in response.content.decode()
    assert not Portfolio.objects.filter(name="value-europe").exists()
    assert AuditLog.objects.filter(action="portfolio.created").count() == 0


def test_the_portfolio_detail_edits_the_mapping_and_shows_its_points(admin_client, portfolio):
    LedgerPoint.objects.create(
        portfolio=portfolio,
        session="2026-01-15",
        nav="100000.0000",
        cash="5000.0000",
        benchmark="CAC40",
        benchmark_close="7500.0000",
    )

    response = admin_client.get(reverse("admin_portfolio_detail", args=["momentum-cac40"]))

    body = response.content.decode()
    assert response.status_code == 200
    assert "Momentum CAC 40" in body
    assert "2026-01-15" in body
    assert "Aucune synchronisation lancée" in body


def test_saving_the_portfolio_detail_updates_it(admin_client, portfolio, invited_client):
    payload = {
        "name": "momentum-cac40",
        "display_name": "Momentum CAC 40 — édition",
        "base_currency": "EUR",
        "client": invited_client.pk,
        "is_active": "on",
        "auto_sync": "on",
        "show_tournament": "on",
    }

    response = admin_client.post(reverse("admin_portfolio_detail", args=["momentum-cac40"]), payload)

    portfolio.refresh_from_db()
    assert response.status_code == 302
    assert portfolio.display_name == "Momentum CAC 40 — édition"
    assert portfolio.client == invited_client
    assert AuditLog.objects.get(action="portfolio.updated").detail["client"] == "camille@example.com"


# --- Journal d'audit (PRD §6.4) --------------------------------------------


def test_the_audit_list_shows_entries_newest_first(admin_client, admin_user):
    AuditLog.objects.create(actor=admin_user, action="client.invited", target_type="user", target_id="7")
    AuditLog.objects.create(actor=None, action="portfolio.synced", target_type="portfolio", target_id="3")

    response = admin_client.get(reverse("admin_audit_list"))

    assert response.status_code == 200
    assert [entry.action for entry in response.context["entries"]] == [
        "portfolio.synced",
        "client.invited",
    ]
    assert response.context["total"] == 2
    body = response.content.decode()
    assert "client.invited" in body and "portfolio.synced" in body


def test_the_audit_list_filters_on_action_actor_and_target(admin_client, admin_user):
    outsider = User.objects.create_user(
        email="autre-admin@example.com", password="mot-de-passe-de-test-8", role="admin"
    )
    AuditLog.objects.create(actor=admin_user, action="client.invited", target_type="user", target_id="7")
    AuditLog.objects.create(actor=outsider, action="client.deleted", target_type="user", target_id="9")
    AuditLog.objects.create(actor=None, action="portfolio.synced", target_type="portfolio", target_id="3")
    url = reverse("admin_audit_list")

    def actions_of(params):
        response = admin_client.get(url, params)
        return [entry.action for entry in response.context["entries"]]

    assert actions_of({"action": "client.deleted"}) == ["client.deleted"]
    assert actions_of({"actor": str(admin_user.pk)}) == ["client.invited"]
    assert actions_of({"actor": "system"}) == ["portfolio.synced"]
    assert actions_of({"target": "portfolio"}) == ["portfolio.synced"]
    assert actions_of({"target": "inconnu"}) == []


def test_the_audit_list_is_paginated_and_keeps_the_filters(admin_client, admin_user):
    for index in range(60):
        AuditLog.objects.create(actor=admin_user, action="client.invited", target_id=str(index))
    url = reverse("admin_audit_list")

    first_page = admin_client.get(url, {"action": "client.invited"})
    second_page = admin_client.get(url, {"action": "client.invited", "page": 2})

    assert first_page.context["total"] == 60
    assert first_page.context["is_paginated"] is True
    assert len(first_page.context["entries"]) == 50
    assert len(second_page.context["entries"]) == 10
    assert "action=client.invited&amp;page=2" in first_page.content.decode()  # le filtre suit


def test_every_admin_action_is_audited_end_to_end(admin_client, invited_client, portfolio):
    """Un parcours complet : renvoi → affectation → désactivation → suppression."""
    admin_client.post(reverse("admin_client_resend_invitation", args=[invited_client.pk]))
    admin_client.post(
        reverse("admin_client_assign_portfolio", args=[invited_client.pk]), {"portfolio": portfolio.pk}
    )
    admin_client.post(reverse("admin_client_deactivate", args=[invited_client.pk]))
    admin_client.post(reverse("admin_client_delete", args=[invited_client.pk]))

    actions = list(AuditLog.objects.order_by("created_at").values_list("action", flat=True))
    assert actions == [
        "client.invitation_resent",
        "client.portfolio_assigned",
        "client.deactivated",
        "client.deleted",
    ]
