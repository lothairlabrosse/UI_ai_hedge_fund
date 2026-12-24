"""Invitations (PRD §5.1.1, §8.1) : émission, renvoi, annulation, acceptation du jeton.

Le jeton en clair ne vit que dans l'e-mail : la base n'en garde que l'empreinte SHA-256.
Accepté, il est consommé ; expiré ou annulé, la page répond `410` ; inconnu, `404`.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.accounts import invitations
from apps.accounts.models import Invitation, hash_token
from apps.core.models import AuditLog

pytestmark = pytest.mark.django_db

User = get_user_model()

PASSWORD = "mot-de-passe-de-test-3"


# --- Émission ---------------------------------------------------------------


def test_inviting_a_client_creates_an_inactive_account_without_a_password(admin_user):
    issued = invitations.invite_client(
        email="Camille@Example.com", first_name="Camille", company="Acme", invited_by=admin_user
    )

    user = issued.invitation.user
    assert user.email == "camille@example.com"
    assert user.role == User.Role.CLIENT
    assert user.is_active is False
    assert user.has_usable_password() is False
    assert user.profile.company == "Acme"
    assert user.profile.invited_at is not None


def test_the_token_is_stored_as_a_hash_only(admin_user):
    issued = invitations.invite_client(email="camille@example.com", invited_by=admin_user)

    invitation = Invitation.objects.get()
    assert invitation.token_hash == hash_token(issued.token)
    assert issued.token not in invitation.token_hash
    assert len(issued.token) >= 40
    assert invitation.expires_at > timezone.now() + timedelta(hours=71)


def test_inviting_a_known_email_is_refused():
    invitations.invite_client(email="camille@example.com")

    with pytest.raises(ValueError):
        invitations.invite_client(email="Camille@example.com")


def test_an_invitation_is_sent_with_one_link(mailoutbox):
    issued = invitations.invite_client(email="camille@example.com")

    invitations.send_invitation_email(issued)

    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.to == ["camille@example.com"]
    assert "Votre accès" in message.subject
    assert reverse("invitation_accept", args=[issued.token]) in message.body


# --- Acceptation ------------------------------------------------------------


def test_the_invitation_page_asks_the_client_for_a_password(client):
    issued = invitations.invite_client(email="camille@example.com")

    response = client.get(reverse("invitation_accept", args=[issued.token]))

    assert response.status_code == 200
    body = response.content.decode()
    assert "Activer votre accès" in body
    assert 'name="new_password1"' in body and 'name="new_password2"' in body


def test_accepting_the_invitation_activates_the_account_and_logs_the_client_in(client):
    issued = invitations.invite_client(email="camille@example.com")
    url = reverse("invitation_accept", args=[issued.token])

    response = client.post(url, {"new_password1": PASSWORD, "new_password2": PASSWORD})

    assert response.status_code == 302
    assert response.headers["Location"] == reverse("home")
    user = User.objects.get(email="camille@example.com")
    assert user.is_active is True
    assert user.check_password(PASSWORD)
    assert user.profile.activated_at is not None
    assert Invitation.objects.get().accepted_at is not None
    entry = AuditLog.objects.get(action="client.invitation_accepted")
    assert entry.actor == user and entry.target_id == str(user.pk)
    assert client.session["_auth_user_id"] == str(user.pk)


def test_a_weak_password_is_refused_and_the_account_stays_inactive(client):
    issued = invitations.invite_client(email="camille@example.com")
    url = reverse("invitation_accept", args=[issued.token])

    response = client.post(url, {"new_password1": "court", "new_password2": "court"})

    assert response.status_code == 200
    assert "mot de passe" in response.content.decode().lower()
    user = User.objects.get(email="camille@example.com")
    assert user.is_active is False and user.has_usable_password() is False


# --- Jetons morts : 410 / 404 ------------------------------------------------


def test_a_consumed_token_can_not_be_replayed(client):
    issued = invitations.invite_client(email="camille@example.com")
    url = reverse("invitation_accept", args=[issued.token])
    client.post(url, {"new_password1": PASSWORD, "new_password2": PASSWORD})

    response = client.get(url)
    replay = client.post(
        url, {"new_password1": "autre-mot-de-passe-9", "new_password2": "autre-mot-de-passe-9"}
    )

    assert response.status_code == 410
    assert "déjà utilisée" in response.content.decode()
    assert replay.status_code == 410


def test_an_unknown_token_answers_404(client):
    response = client.get(reverse("invitation_accept", args=["jeton-inconnu"]))

    assert response.status_code == 404
    assert "Lien invalide" in response.content.decode()


def test_an_expired_token_answers_410(client):
    issued = invitations.invite_client(email="camille@example.com")
    Invitation.objects.update(expires_at=timezone.now() - timedelta(minutes=1))

    response = client.get(reverse("invitation_accept", args=[issued.token]))

    assert response.status_code == 410
    assert "Lien expiré" in response.content.decode()


def test_a_cancelled_invitation_answers_410_and_leaves_the_account_inactive(client):
    issued = invitations.invite_client(email="camille@example.com")
    assert invitations.cancel_pending_invitations(email="camille@example.com") == 1

    response = client.get(reverse("invitation_accept", args=[issued.token]))

    assert response.status_code == 410
    assert Invitation.objects.count() == 1  # la ligne reste, la trace aussi
    assert User.objects.get(email="camille@example.com").is_active is False


def test_resending_kills_the_previous_link(admin_user):
    first = invitations.invite_client(email="camille@example.com", invited_by=admin_user)
    user = first.invitation.user

    second = invitations.resend_invitation(user=user, invited_by=admin_user)

    assert invitations.pending_invitation(email="camille@example.com") == second.invitation
    assert invitations.invitation_for_token(first.token).is_expired is True
    assert invitations.invitation_for_token(second.token).is_pending is True


def test_the_invitation_page_is_never_cached(client):
    issued = invitations.invite_client(email="camille@example.com")

    response = client.get(reverse("invitation_accept", args=[issued.token]))

    assert "no-store" in response.headers["Cache-Control"]
