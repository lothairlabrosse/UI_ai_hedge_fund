"""Comptes : `User` (authentifié par e-mail), son dossier `ClientProfile` et les `Invitation`.

`ClientProfile` (nom, société, téléphone, notes, locale, fuseau) et `Invitation` (jeton
haché, +72 h) complètent le modèle posé en S0 (PRD §6.4) ; les vues d'invitation et de
mot de passe oublié arrivent avec la suite de S1.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

INVITATION_TTL = timedelta(hours=72)


def default_expiry() -> datetime:
    """Une invitation expire 72 h après son envoi (PRD §6.4)."""
    return timezone.now() + INVITATION_TTL


def hash_token(raw: str) -> str:
    """Empreinte SHA-256 du jeton envoyé par e-mail — seul le hachage est stocké."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class UserManager(BaseUserManager):
    """Création des comptes par e-mail (l'`username` n'existe pas)."""

    use_in_migrations = True

    def _create_user(self, email: str, password: str | None, **extra):
        if not email:
            raise ValueError("Un utilisateur doit avoir une adresse e-mail.")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra):
        extra.setdefault("role", User.Role.CLIENT)
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra):
        extra.setdefault("role", User.Role.ADMIN)
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        if extra.get("is_staff") is not True or extra.get("is_superuser") is not True:
            raise ValueError("Un superutilisateur est `is_staff` et `is_superuser`.")
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    """Administrateur (back-office) ou client (lecture seule de son portefeuille)."""

    class Role(models.TextChoices):
        ADMIN = "admin", _("Administrateur")
        CLIENT = "client", _("Client")

    username = None
    email = models.EmailField(_("adresse e-mail"), unique=True)
    role = models.CharField(_("rôle"), max_length=16, choices=Role.choices, default=Role.CLIENT)
    two_factor_enabled = models.BooleanField(_("2FA activée"), default=False)
    last_login_ip = models.GenericIPAddressField(_("dernière IP de connexion"), null=True, blank=True)

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []  # type: ignore[assignment]

    objects = UserManager()

    class Meta:
        verbose_name = _("utilisateur")
        verbose_name_plural = _("utilisateurs")
        ordering = ["email"]

    def __str__(self) -> str:
        return self.email

    @property
    def is_admin_role(self) -> bool:
        """Vrai pour un administrateur métier (distinct de `is_staff`, réservé à `/django-admin/`)."""
        return self.role == self.Role.ADMIN

    @property
    def display_name(self) -> str:
        return self.get_full_name() or self.email


class ClientProfile(models.Model):
    """Le dossier d'un client : ce que l'admin sait de lui, hors identifiants (PRD §6.4).

    Séparé de `User` pour que le compte reste minimal (identifiants, rôle, sécurité) et
    que les champs métier se remplissent sans toucher à l'authentification. `locale` et
    `timezone` sont posés dès l'invitation ; `invited_at`/`activated_at` datent le parcours.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
        verbose_name=_("utilisateur"),
    )
    full_name = models.CharField(_("nom complet"), max_length=200, blank=True)
    company = models.CharField(_("société"), max_length=200, blank=True)
    phone = models.CharField(_("téléphone"), max_length=40, blank=True)
    notes = models.TextField(_("notes internes"), blank=True)
    locale = models.CharField(_("langue"), max_length=10, default="fr")
    timezone = models.CharField(_("fuseau horaire"), max_length=64, default="Europe/Paris")
    invited_at = models.DateTimeField(_("invité le"), null=True, blank=True)
    activated_at = models.DateTimeField(_("activé le"), null=True, blank=True)

    class Meta:
        verbose_name = _("profil client")
        verbose_name_plural = _("profils clients")

    def __str__(self) -> str:
        return self.full_name or self.user.email


class Invitation(models.Model):
    """Une invitation à ouvrir un compte : le jeton n'est connu qu'au moment de l'envoi.

    Seule l'empreinte SHA-256 (`token_hash`, unique) est stockée ; le jeton en clair ne
    vit que dans le lien de l'e-mail. Un compte peut être lié une fois l'invitation
    acceptée (`user`), et `created_by` peut devenir NULL si l'admin qui a invité part.
    """

    email = models.EmailField(_("adresse e-mail"))
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invitations",
        verbose_name=_("compte créé"),
    )
    token_hash = models.CharField(_("empreinte du jeton"), max_length=64, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sent_invitations",
        verbose_name=_("invitée par"),
    )
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)
    expires_at = models.DateTimeField(_("expire le"), default=default_expiry)
    accepted_at = models.DateTimeField(_("acceptée le"), null=True, blank=True)

    class Meta:
        verbose_name = _("invitation")
        verbose_name_plural = _("invitations")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.email} · {'acceptée' if self.accepted_at else 'en attente'}"

    @property
    def is_accepted(self) -> bool:
        return self.accepted_at is not None

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= timezone.now()

    @property
    def is_pending(self) -> bool:
        """Encore utilisable : ni acceptée, ni expirée (annuler = faire expirer)."""
        return not self.is_accepted and not self.is_expired

    @property
    def state(self) -> str:
        """`accepted` · `expired` · `pending` — l'état affiché dans le back-office."""
        if self.is_accepted:
            return "accepted"
        return "expired" if self.is_expired else "pending"
