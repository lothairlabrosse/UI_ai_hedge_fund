"""Invitations : créer un compte sur invitation, émettre / renvoyer / annuler le lien.

Le jeton (256 bits, `secrets.token_urlsafe`) n'existe en clair que dans l'e-mail : la base
n'en garde que l'empreinte SHA-256 (`Invitation.token_hash`). L'invitation crée déjà le
`User` (`is_active=False`, mot de passe inutilisable) pour que le back-office ait un dossier
à ouvrir ; l'acceptation active le compte et consomme le jeton (PRD §5.1.1, §8.1).

Aucune fonction d'ici n'envoie d'e-mail d'elle-même : `send_invitation_email` est appelée
par la vue, ce qui laisse les tests et les commandes décider quand (et si) le lien part.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import ClientProfile, Invitation, User, hash_token

TOKEN_BYTES = 32  # 256 bits de hasard (PRD §8.1)


@dataclass(frozen=True)
class IssuedInvitation:
    """Une invitation émise et le jeton en clair qui vient d'être tiré (jamais stocké)."""

    invitation: Invitation
    token: str


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def pending_invitation(*, email: str) -> Invitation | None:
    """L'invitation encore utilisable pour cet e-mail, s'il y en a une."""
    return (
        Invitation.objects.filter(
            email__iexact=email, accepted_at__isnull=True, expires_at__gt=timezone.now()
        )
        .order_by("-created_at")
        .first()
    )


def invitation_for_token(token: str) -> Invitation | None:
    """Retrouve une invitation par le jeton reçu (y compris expirée ou consommée)."""
    if not token:
        return None
    return Invitation.objects.filter(token_hash=hash_token(token)).select_related("user").first()


def issue_invitation(
    *, email: str, user: User | None = None, invited_by: User | None = None
) -> IssuedInvitation:
    """Tire un jeton, enregistre son empreinte et renvoie le jeton en clair."""
    token = new_token()
    invitation = Invitation.objects.create(
        email=email.lower(),
        user=user,
        token_hash=hash_token(token),
        created_by=invited_by,
    )
    return IssuedInvitation(invitation=invitation, token=token)


@transaction.atomic
def invite_client(
    *,
    email: str,
    first_name: str = "",
    last_name: str = "",
    company: str = "",
    notes: str = "",
    invited_by: User | None = None,
) -> IssuedInvitation:
    """Crée le compte inactif, son dossier et son invitation (PRD §5.1.1)."""
    email = email.strip().lower()
    if User.objects.filter(email__iexact=email).exists():
        raise ValueError(f"Un compte existe déjà pour {email}.")
    now = timezone.now()
    user = User.objects.create_user(
        email=email,
        password=None,
        role=User.Role.CLIENT,
        is_active=False,
        first_name=first_name,
        last_name=last_name,
    )
    ClientProfile.objects.create(user=user, company=company, notes=notes, invited_at=now)
    return issue_invitation(email=email, user=user, invited_by=invited_by)


@transaction.atomic
def resend_invitation(*, user: User, invited_by: User | None = None) -> IssuedInvitation:
    """Coupe l'invitation en cours (si une) et en émet une nouvelle pour ce compte."""
    now = timezone.now()
    Invitation.objects.filter(email__iexact=user.email, accepted_at__isnull=True, expires_at__gt=now).update(
        expires_at=now
    )
    return issue_invitation(email=user.email, user=user, invited_by=invited_by)


def cancel_pending_invitations(*, email: str) -> int:
    """Annule les invitations en attente : elles expirent tout de suite (la ligne reste)."""
    return Invitation.objects.filter(
        email__iexact=email, accepted_at__isnull=True, expires_at__gt=timezone.now()
    ).update(expires_at=timezone.now())


@transaction.atomic
def accept_invitation(invitation: Invitation, *, password: str) -> User:
    """Le client choisit son mot de passe : le compte s'active, le jeton est consommé."""
    now = timezone.now()
    user = invitation.user or User.objects.filter(email__iexact=invitation.email).first()
    if user is None:  # dossier supprimé entre l'envoi et l'acceptation
        user = User.objects.create_user(
            email=invitation.email.lower(), password=None, role=User.Role.CLIENT, is_active=False
        )
    user.set_password(password)
    user.is_active = True
    user.save(update_fields=["password", "is_active"])

    profile, _ = ClientProfile.objects.get_or_create(
        user=user, defaults={"invited_at": invitation.created_at}
    )
    profile.activated_at = now
    profile.save(update_fields=["activated_at"])

    invitation.user = user
    invitation.accepted_at = now
    invitation.save(update_fields=["user", "accepted_at"])
    return user


def invitation_link(issued: IssuedInvitation, *, request=None) -> str:
    """Le lien `https://…/invitation/<jeton>/` — URL absolue si une requête est fournie."""
    path = reverse("invitation_accept", args=[issued.token])
    return request.build_absolute_uri(path) if request is not None else path


def send_invitation_email(issued: IssuedInvitation, *, request=None) -> None:
    """Envoie l'e-mail d'invitation (72 h de validité) — un seul e-mail, un seul lien."""
    invitation = issued.invitation
    body = render_to_string(
        "emails/invitation.txt",
        {
            "brand_name": settings.BRAND_NAME,
            "link": invitation_link(issued, request=request),
            "expires_at": invitation.expires_at,
            "email": invitation.email,
        },
    )
    send_mail(
        subject=f"Votre accès à {settings.BRAND_NAME}",
        message=body,
        from_email=None,  # DEFAULT_FROM_EMAIL
        recipient_list=[invitation.email],
    )
