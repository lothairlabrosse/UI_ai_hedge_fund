"""Socle S0 : la page de connexion, le shell, `/healthz`, le modèle `User`, les filtres de format."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

pytestmark = pytest.mark.django_db

User = get_user_model()


# --- Page de connexion ------------------------------------------------------


def test_login_page_renders_the_design_system(client):
    response = client.get(reverse("login"))

    assert response.status_code == 200
    body = response.content.decode()
    assert '<html lang="fr" data-theme="dark">' in body
    assert "Connexion" in body and "Se connecter" in body
    assert 'name="csrfmiddlewaretoken"' in body
    # Tokens et assets du socle sont bien câblés.
    assert "static/dist/app.css" in body
    assert "static/js/theme.js" in body
    assert "static/vendor/htmx.min.js" in body
    assert 'hx-boost="true"' in body


def test_login_page_has_no_placeholder_action(client):
    """S0 : aucun bouton d'action métier (sync, tick, refresh) dans le HTML."""
    body = client.get(reverse("login")).content.decode().lower()

    for forbidden in ("synchroniser", "hx-post", "/api/"):
        assert forbidden not in body


def test_wrong_password_shows_a_french_error(client, admin_user):
    response = client.post(reverse("login"), {"username": "admin@example.com", "password": "faux"})

    assert response.status_code == 200
    assert "Adresse e-mail ou mot de passe incorrect" in response.content.decode()


def test_login_success_redirects_to_the_dashboard(client, admin_user):
    credentials = {"username": "admin@example.com", "password": "mot-de-passe-de-test-1"}
    response = client.post(reverse("login"), credentials)

    assert response.status_code == 302
    assert response.headers["Location"] == reverse("home")


def test_anonymous_visitor_is_sent_to_the_login_page(client):
    response = client.get(reverse("home"))

    assert response.status_code == 302
    assert response.headers["Location"].startswith(reverse("login"))


def test_home_redirects_to_the_dashboard(client, client_user):
    client.force_login(client_user)
    response = client.get(reverse("home"))

    assert response.status_code == 302
    assert response.headers["Location"] == reverse("dashboard")


def test_logout_requires_post(client, admin_user):
    client.force_login(admin_user)

    assert client.get(reverse("logout")).status_code == 405
    assert client.post(reverse("logout")).status_code == 302


# --- Shell ------------------------------------------------------------------


def test_admin_sees_the_shell_and_the_admin_section(client, admin_user):
    client.force_login(admin_user)
    response = client.get(reverse("home"), follow=True)

    assert response.status_code == 200
    body = response.content.decode()
    assert "Tableau de bord" in body
    assert "Journal d'audit" in body
    assert "Déconnexion" in body
    assert "Ada Lovelace" in body


def test_client_does_not_see_the_admin_section(client, client_user):
    client.force_login(client_user)
    body = client.get(reverse("home"), follow=True).content.decode()

    assert "Camille" in body
    assert "Administration" not in body
    assert "Journal d'audit" not in body


# --- Sonde de santé ---------------------------------------------------------


def test_healthz_reports_database_and_cache(client):
    response = client.get(reverse("healthz"))

    assert response.status_code == 200
    assert response.json()["checks"] == {"database": True, "cache": True}
    assert response.json()["status"] == "ok"


def test_healthz_is_never_cached(client):
    response = client.get(reverse("healthz"))

    assert "no-cache" in response.headers["Cache-Control"] or response.headers["Cache-Control"] == "max-age=0"


# --- Modèle User ------------------------------------------------------------


def test_email_is_the_username_field_and_is_lowercased():
    user = User.objects.create_user(email="Camille@Example.COM", password="mot-de-passe-de-test-3")

    assert user.email == "camille@example.com"
    assert user.get_username() == "camille@example.com"
    assert user.role == User.Role.CLIENT
    assert user.is_admin_role is False
    assert user.display_name == "camille@example.com"


def test_superuser_is_admin_staff_and_can_log_into_django_admin():
    user = User.objects.create_superuser(email="root@example.com", password="mot-de-passe-de-test-4")

    assert user.is_admin_role and user.is_staff and user.is_superuser
    assert user.check_password("mot-de-passe-de-test-4")


def test_superuser_cannot_be_demoted_by_an_extra_argument():
    with pytest.raises(ValueError):
        User.objects.create_superuser(email="root@example.com", password="x", is_staff=False)
