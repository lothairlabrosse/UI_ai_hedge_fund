"""Journal d'audit des actions d'administration (PRD §6.4) — le modèle en S1, la vue en S2."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class AuditLog(models.Model):
    """Une ligne par action tracée : qui a fait quoi, sur quoi, depuis quelle IP.

    `actor` est NULL pour une action sans utilisateur (sync planifiée, worker) ;
    `target_type`/`target_id` restent des chaînes : la cible peut être un compte,
    un portefeuille (slug) ou un job (entier), sans table de jointure.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_entries",
        verbose_name=_("auteur"),
        help_text=_("NULL pour une action système (sync planifiée, worker)."),
    )
    action = models.CharField(
        _("action"),
        max_length=64,
        db_index=True,
        help_text=_("Verbe qualifié : « client.invited », « portfolio.sync_requested »…"),
    )
    target_type = models.CharField(_("type de cible"), max_length=64, blank=True)
    target_id = models.CharField(_("identifiant de cible"), max_length=64, blank=True)
    detail = models.JSONField(_("détail"), default=dict, blank=True)
    ip = models.GenericIPAddressField(_("adresse IP"), null=True, blank=True)
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)

    class Meta:
        verbose_name = _("entrée d'audit")
        verbose_name_plural = _("journal d'audit")
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["target_type", "target_id"], name="auditlog_target_idx")]

    def __str__(self) -> str:
        return f"{self.action} · {self.target_type}:{self.target_id}".rstrip(":")
