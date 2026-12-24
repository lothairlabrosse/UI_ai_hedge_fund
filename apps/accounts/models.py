"""Comptes : un seul modèle en S0 — `User`, authentifié par e-mail.

`ClientProfile` (nom, société, téléphone, notes, locale, fuseau) et `Invitation` (jeton haché,
+72 h) sont décrits au PRD §6.4 et ajoutés en S1 ; le modèle `User` est posé dès maintenant
car `AUTH_USER_MODEL` doit être fixé avant la première migration.
"""

from __future__ import annotations

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.utils.translation import gettext_lazy as _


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
