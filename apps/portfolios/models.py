"""Portefeuilles, points de ledger, runs de synchronisation et jobs (PRD §6.4).

Un `Portfolio` est un fonds paper du moteur (`ai-hedge-fund`) : `name` est le slug du
fonds côté API, `LedgerPoint` en est la courbe (un point par session, sans trou ni
doublon), `SyncRun` trace chaque synchronisation, `Job` chaque action admin.

Aucun montant n'est converti ici : `base_currency` dit dans quelle devise le fonds
tient ses comptes (USD ou EUR, cf. `apps.core.currencies`), l'UI la suit à l'affichage.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.currencies import CURRENCY_CHOICES, DEFAULT_CURRENCY


class Portfolio(models.Model):
    """Un fonds paper suivi par l'interface — 1 client = 1 portefeuille (PRD §6.4)."""

    name = models.SlugField(
        _("nom du fonds"),
        max_length=100,
        unique=True,
        help_text=_("Slug du fonds côté API : `GET /api/paper/funds/{name}`."),
    )
    display_name = models.CharField(_("nom affiché"), max_length=200, blank=True)
    description = models.TextField(_("description"), blank=True)
    client = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="portfolio",
        verbose_name=_("client"),
        help_text=_("Un client au plus par portefeuille, un portefeuille par client."),
    )
    is_active = models.BooleanField(_("actif"), default=True)
    base_currency = models.CharField(
        _("devise"),
        max_length=3,
        choices=CURRENCY_CHOICES,
        default=DEFAULT_CURRENCY,
        help_text=_("Devise des montants du fonds, telle que l'API la tient — jamais convertie ici."),
    )
    auto_sync = models.BooleanField(_("synchronisation automatique"), default=True)
    show_tournament = models.BooleanField(_("tournoi visible par le client"), default=True)
    created_at = models.DateTimeField(_("créé le"), auto_now_add=True)
    updated_at = models.DateTimeField(_("mis à jour le"), auto_now=True)
    last_synced_at = models.DateTimeField(_("dernière synchronisation"), null=True, blank=True)
    # Miroir de ce que l'API dit du fonds, recopié à chaque sync et à chaque action (halt,
    # resume, tick) : badge `HALTED` / `RUNNING` sans appel API à l'affichage (PRD §5.1.2).
    api_halted = models.CharField(
        _("kill-switch (raison)"),
        max_length=200,
        blank=True,
        help_text=_("Raison de la halte telle que l'API l'écrit ; vide = le fonds peut trader."),
    )
    api_running = models.BooleanField(
        _("runner actif"),
        default=False,
        help_text=_("Un runner tient le fonds côté API (champ `running` de `FundSummary`)."),
    )

    class Meta:
        verbose_name = _("portefeuille")
        verbose_name_plural = _("portefeuilles")
        ordering = ["name"]

    def __str__(self) -> str:
        return self.display_name or self.name


class LedgerPoint(models.Model):
    """Une session du ledger : le livre après la clôture, son mark, sa place dans la chaîne.

    Les types suivent le schéma API `LedgerPoint` (float JSON → `Decimal` pour les
    montants, `positions` = {ticker: titres}, `marks` = {ticker: cours}). La contrainte
    `UNIQUE(portfolio, session)` porte l'index du même nom : c'est lui qui sert les
    lectures ordonnées par session (courbe, sync incrémentale `since=`).
    `portfolio` est en `PROTECT` : un portefeuille qui a des points ne se supprime pas
    par accident (archivage `is_active=False` par défaut, PRD §6.4).
    """

    portfolio = models.ForeignKey(
        Portfolio,
        on_delete=models.PROTECT,
        related_name="points",
        verbose_name=_("portefeuille"),
    )
    session = models.CharField(
        _("session"),
        max_length=32,
        help_text=_("`AAAA-MM-JJ` (fonds daily) ou `AAAA-MM-JJTHH:MM:SS` (fonds minute) — triable tel quel."),
    )
    nav = models.DecimalField(_("valeur nette"), max_digits=18, decimal_places=4)
    cash = models.DecimalField(_("liquidités"), max_digits=18, decimal_places=4)
    benchmark = models.CharField(_("indice de référence"), max_length=32)
    benchmark_close = models.DecimalField(_("clôture de l'indice"), max_digits=18, decimal_places=4)
    rebalance = models.BooleanField(_("séance de rééquilibrage"), default=False)
    positions = models.JSONField(_("positions"), default=dict, blank=True)
    marks = models.JSONField(_("cours de clôture"), default=dict, blank=True)
    # NULL, pas "" : le premier point de la chaîne n'a pas de prédécesseur, et le schéma
    # de l'API expose exactement `prev_hash: str | None`.
    prev_hash = models.CharField(  # noqa: DJ001
        _("empreinte précédente"), max_length=64, null=True, blank=True
    )
    hash = models.CharField(_("empreinte"), max_length=64, blank=True)
    ingested_at = models.DateTimeField(_("ingéré le"), auto_now_add=True)

    class Meta:
        verbose_name = _("point de ledger")
        verbose_name_plural = _("points de ledger")
        ordering = ["portfolio", "session"]
        constraints = [
            models.UniqueConstraint(
                fields=["portfolio", "session"],
                name="ledgerpoint_unique_portfolio_session",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.portfolio_id} · {self.session}"


class SyncRun(models.Model):
    """Une synchronisation d'un portefeuille : l'API, ce qu'elle a donné, ou pourquoi non."""

    class Status(models.TextChoices):
        OK = "ok", _("OK")
        PARTIAL = "partial", _("Partielle")
        ERROR = "error", _("Erreur")

    portfolio = models.ForeignKey(
        Portfolio,
        on_delete=models.CASCADE,
        related_name="sync_runs",
        verbose_name=_("portefeuille"),
    )
    started_at = models.DateTimeField(_("démarrée le"), default=timezone.now)
    finished_at = models.DateTimeField(_("terminée le"), null=True, blank=True)
    status = models.CharField(_("statut"), max_length=16, choices=Status.choices, default=Status.OK)
    points_added = models.PositiveIntegerField(_("points ajoutés"), default=0)
    error = models.TextField(_("erreur"), blank=True)

    class Meta:
        verbose_name = _("synchronisation")
        verbose_name_plural = _("synchronisations")
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"{self.portfolio_id} · {self.started_at:%Y-%m-%d %H:%M} · {self.status}"


class Job(models.Model):
    """Une action admin mise en file (django-rq) : sync, tick, halt, resume, deploy, verify (PRD §6.6).

    Le job suit la file : `queued` à la création, `running` quand le worker l'attrape,
    puis `ok` ou `error`. Un `409` de l'API (« rien à faire ») est un `ok` avec un
    message neutre ; `payload` porte la demande de l'admin (la raison d'une halte),
    `result` ce que le worker a renvoyé. `requested_by` vide = action système
    (vérification planifiée de la chaîne).
    """

    class Kind(models.TextChoices):
        SYNC = "sync", _("Synchronisation")
        TICK = "tick", _("Tick (LLM)")
        HALT = "halt", _("Halte")
        RESUME = "resume", _("Reprise")
        DEPLOY = "deploy", _("Déploiement")
        VERIFY = "verify", _("Vérification")

    class Status(models.TextChoices):
        QUEUED = "queued", _("En file")
        RUNNING = "running", _("En cours")
        OK = "ok", _("Terminé")
        ERROR = "error", _("Erreur")

    kind = models.CharField(_("type"), max_length=16, choices=Kind.choices)
    portfolio = models.ForeignKey(
        Portfolio,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="jobs",
        verbose_name=_("portefeuille"),
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="jobs",
        verbose_name=_("demandé par"),
    )
    status = models.CharField(_("statut"), max_length=16, choices=Status.choices, default=Status.QUEUED)
    payload = models.JSONField(_("demande"), default=dict, blank=True)
    message = models.TextField(_("message"), blank=True)
    result = models.JSONField(_("résultat"), default=dict, blank=True)
    created_at = models.DateTimeField(_("créé le"), auto_now_add=True)
    started_at = models.DateTimeField(_("démarré le"), null=True, blank=True)
    finished_at = models.DateTimeField(_("terminé le"), null=True, blank=True)
    rq_job_id = models.CharField(_("identifiant RQ"), max_length=64, blank=True, db_index=True)

    class Meta:
        verbose_name = _("job")
        verbose_name_plural = _("jobs")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} · {self.get_status_display()} (#{self.pk})"

    @property
    def is_finished(self) -> bool:
        """Vrai dès que le worker a rendu son verdict (`ok` ou `error`) : le suivi s'arrête."""
        return self.status in {self.Status.OK, self.Status.ERROR}


class Mandate(models.Model):
    """Un mandate enregistré côté API, recopié en base par la synchro (PRD §5.1.3, §5.1.4).

    Le formulaire de déploiement lit cette table — aucune vue n'appelle l'API. `spec` est la
    définition telle que l'API la donne (le YAML en JSON) ; `None` et un `error` non vide
    disent qu'un mandate ne se charge pas côté API, et pourquoi. `synced_at` est la dernière
    fois que la liste a été relue (`sync.refresh_mandates`).
    """

    name = models.CharField(
        _("nom"), max_length=100, unique=True, help_text=_("Le nom du mandate, dossier côté API.")
    )
    path = models.CharField(_("chemin"), max_length=255, blank=True)
    spec = models.JSONField(_("mandate"), null=True, blank=True)
    error = models.CharField(_("erreur"), max_length=255, blank=True)
    synced_at = models.DateTimeField(_("synchronisé le"), default=timezone.now)

    class Meta:
        verbose_name = _("mandate")
        verbose_name_plural = _("mandates")
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def is_valid(self) -> bool:
        """Vrai si l'API sait charger ce mandate : seuls ceux-là se déploient."""
        return not self.error

    @property
    def spec_preview(self) -> str:
        """La définition telle qu'elle se lit (JSON indenté) — l'aperçu repliable du formulaire."""
        if not self.spec:
            return ""
        return json.dumps(self.spec, indent=2, ensure_ascii=False)
