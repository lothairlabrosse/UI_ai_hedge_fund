"""Modèles de comptes : `ClientProfile` et `Invitation` (PRD §6.4)."""

from __future__ import annotations

import string
from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from freezegun import freeze_time

from apps.accounts.models import INVITATION_TTL, ClientProfile, Invitation, hash_token

pytestmark = pytest.mark.django_db


# --- ClientProfile ----------------------------------------------------------


def test_a_client_has_one_profile_reachable_from_the_user(client_user):
    profile = ClientProfile.objects.create(user=client_user, full_name="Camille Martin", company="Acme")

    assert client_user.profile == profile
    assert profile.locale == "fr" and profile.timezone == "Europe/Paris"
    assert profile.invited_at is None and profile.activated_at is None
    assert str(profile) == "Camille Martin"


def test_without_a_full_name_the_profile_shows_the_email(client_user):
    profile = ClientProfile.objects.create(user=client_user)

    assert str(profile) == client_user.email


def test_a_user_holds_at_most_one_profile(client_user):
    ClientProfile.objects.create(user=client_user)

    with pytest.raises(IntegrityError), transaction.atomic():
        ClientProfile.objects.create(user=client_user)


def test_a_user_without_profile_is_a_missing_related_object(admin_user):
    with pytest.raises(ClientProfile.DoesNotExist):
        _ = admin_user.profile


def test_deleting_a_user_takes_the_profile_along(client_user):
    ClientProfile.objects.create(user=client_user, full_name="Camille Martin")

    client_user.delete()

    assert ClientProfile.objects.count() == 0


# --- Invitation -------------------------------------------------------------


def test_the_token_is_stored_as_a_sha256_digest_only():
    digest = hash_token("jeton-en-clair")

    assert len(digest) == 64
    assert all(char in string.hexdigits for char in digest)
    assert digest == hash_token("jeton-en-clair")
    assert digest != hash_token("un-autre-jeton")


@freeze_time("2026-12-24 09:00:00")
def test_an_invitation_lives_72_hours(admin_user):
    invitation = Invitation.objects.create(
        email="invite@example.com", token_hash=hash_token("jeton"), created_by=admin_user
    )

    assert invitation.expires_at == timezone.now() + timedelta(hours=72)
    assert INVITATION_TTL == timedelta(hours=72)
    assert invitation.accepted_at is None and invitation.user_id is None
    assert str(invitation) == "invite@example.com · en attente"


def test_an_invitation_is_pending_until_accepted(admin_user):
    invitation = Invitation.objects.create(
        email="invite@example.com", token_hash=hash_token("jeton"), created_by=admin_user
    )
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["accepted_at"])

    assert str(invitation).endswith("acceptée")


def test_two_invitations_cannot_share_a_token(admin_user):
    Invitation.objects.create(email="a@example.com", token_hash=hash_token("jeton"), created_by=admin_user)

    with pytest.raises(IntegrityError), transaction.atomic():
        Invitation.objects.create(
            email="b@example.com", token_hash=hash_token("jeton"), created_by=admin_user
        )


def test_the_same_email_can_be_invited_again(admin_user):
    Invitation.objects.create(email="a@example.com", token_hash=hash_token("jeton-1"), created_by=admin_user)
    Invitation.objects.create(email="a@example.com", token_hash=hash_token("jeton-2"), created_by=admin_user)

    assert Invitation.objects.filter(email="a@example.com").count() == 2


def test_an_invitation_outlives_the_admin_who_sent_it(admin_user):
    invitation = Invitation.objects.create(
        email="invite@example.com", token_hash=hash_token("jeton"), created_by=admin_user
    )

    admin_user.delete()

    invitation.refresh_from_db()
    assert invitation.created_by is None and invitation.email == "invite@example.com"


def test_invitations_are_listed_newest_first(admin_user):
    with freeze_time("2026-12-22 09:00:00"):
        old = Invitation.objects.create(
            email="old@example.com", token_hash=hash_token("a"), created_by=admin_user
        )
    with freeze_time("2026-12-24 09:00:00"):
        new = Invitation.objects.create(
            email="new@example.com", token_hash=hash_token("b"), created_by=admin_user
        )

    assert list(Invitation.objects.all()) == [new, old]
