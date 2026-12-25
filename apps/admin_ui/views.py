"""Back-office sur mesure : clients, portefeuilles, journal d'audit (PRD §5.1, §6.9).

Toutes les vues héritent de `AdminRequiredMixin` : un client connecté reçoit un `403`, un
visiteur anonyme part sur `/login/`. Chaque action est un `POST` sur une URL dédiée,
journalisée dans `AuditLog` (acteur, cible, IP) avant la redirection — jamais un `GET`.
Les actions sur un fonds suivent toutes le même chemin (PRD §5.1.3) : « Synchroniser
maintenant », « Tick », « Halte », « Reprise » et « Vérifier le ledger » empilent un `Job`
et la vue de suivi `/admin/jobs/<id>/` re-rend la carte concernée tant que le job tourne
(PRD §6.6). « Déployer un fonds » (§5.1.3, F5) est la seule à partir d'un formulaire : le
GET lit la liste des mandates en base, le POST empile un `Job` sans portefeuille.
Aucune vue n'appelle l'API : le worker est le seul à détenir le token.
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Exists, Max, OuterRef, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import CreateView, DetailView, FormView, ListView

from apps.accounts import invitations
from apps.accounts.models import Invitation
from apps.accounts.sessions import invalidate_sessions
from apps.admin_ui.forms import (
    AssignPortfolioForm,
    ClientEditForm,
    ClientInviteForm,
    DeployForm,
    HaltForm,
    PortfolioForm,
)
from apps.admin_ui.mixins import AdminRequiredMixin
from apps.core import audit
from apps.core.models import AuditLog
from apps.portfolios import jobs
from apps.portfolios.models import Job, Mandate, Portfolio

logger = logging.getLogger(__name__)

User = get_user_model()

#: Filtres de statut de la liste clients : clé d'URL → libellé.
CLIENT_STATUS_FILTERS = [
    ("", "Tous"),
    ("invited", "Invités"),
    ("active", "Actifs"),
    ("disabled", "Désactivés"),
]


def _send_invitation(request: HttpRequest, issued: invitations.IssuedInvitation) -> bool:
    """Envoie l'e-mail d'invitation ; un SMTP muet n'annule ni le compte ni l'invitation."""
    try:
        invitations.send_invitation_email(issued, request=request)
    except Exception:  # noqa: BLE001 - l'échec d'envoi est signalé à l'admin, pas en 500
        logger.exception("e-mail d'invitation non envoyé", extra={"email": issued.invitation.email})
        return False
    return True


def _client_queryset():
    """Les comptes que le back-office pilote : rôle client uniquement (jamais un admin)."""
    return User.objects.filter(role=User.Role.CLIENT)


# --- Clients (PRD §5.1.1) ----------------------------------------------------


class ClientListView(AdminRequiredMixin, ListView):
    """Liste des clients : recherche nom/e-mail, filtre de statut, portefeuille, dernière connexion."""

    template_name = "admin_ui/clients/list.html"
    context_object_name = "clients"
    paginate_by = 25

    def get_queryset(self):
        pending = Invitation.objects.filter(
            email__iexact=OuterRef("email"),
            accepted_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        queryset = (
            _client_queryset()
            .select_related("profile", "portfolio")
            .annotate(has_pending_invitation=Exists(pending))
        )
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(
                Q(email__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(profile__full_name__icontains=query)
            )
        status = self.request.GET.get("status", "")
        if status == "invited":
            queryset = queryset.filter(is_active=False, has_pending_invitation=True)
        elif status == "active":
            queryset = queryset.filter(is_active=True)
        elif status == "disabled":
            queryset = queryset.filter(is_active=False, has_pending_invitation=False)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            active_section="clients",
            query=self.request.GET.get("q", "").strip(),
            status=self.request.GET.get("status", ""),
            status_filters=CLIENT_STATUS_FILTERS,
            total=context["paginator"].count,
        )
        return context


class ClientCreateView(AdminRequiredMixin, FormView):
    """Créer un client : le compte naît inactif, l'invitation part avec un lien de 72 h."""

    template_name = "admin_ui/clients/form.html"
    form_class = ClientInviteForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            active_section="clients",
            page_title="Nouveau client",
            page_subtitle="Le compte est créé inactif ; l'invitation part avec un lien valable 72 h.",
            submit_label="Créer le compte et envoyer l'invitation",
            cancel_url=reverse("admin_client_list"),
        )
        return context

    def form_valid(self, form):
        issued = invitations.invite_client(invited_by=self.request.user, **form.cleaned_data)
        client = issued.invitation.user
        sent = _send_invitation(self.request, issued)
        audit.record(
            "client.invited",
            actor=self.request.user,
            target=client,
            request=self.request,
            detail={"email": client.email, "invitation_id": issued.invitation.pk, "email_sent": sent},
        )
        if sent:
            messages.success(self.request, f"Invitation envoyée à {client.email} — le lien expire dans 72 h.")
        else:
            messages.warning(
                self.request,
                f"Compte créé pour {client.email}, mais l'e-mail d'invitation n'a pas pu partir — "
                "utilisez « Renvoyer l'invitation ».",
            )
        return redirect("admin_client_detail", pk=client.pk)


class ClientDetailView(AdminRequiredMixin, DetailView):
    """Fiche d'un client : identité, portefeuille affecté, invitations, historique d'audit."""

    template_name = "admin_ui/clients/detail.html"
    context_object_name = "client"

    def get_queryset(self):
        return _client_queryset().select_related("profile")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        client = self.object
        pending = invitations.pending_invitation(email=client.email)
        context.update(
            active_section="clients",
            portfolio=Portfolio.objects.filter(client=client).annotate(points_count=Count("points")).first(),
            pending_invitation=pending,
            is_invited=not client.is_active and pending is not None,
            invitations=Invitation.objects.filter(email__iexact=client.email).order_by("-created_at")[:5],
            audit_entries=AuditLog.objects.filter(
                target_type="user", target_id=str(client.pk)
            ).select_related("actor")[:15],
            assign_form=AssignPortfolioForm(client=client),
        )
        return context


class ClientUpdateView(AdminRequiredMixin, View):
    """Édition du dossier d'un client (identité + coordonnées)."""

    template_name = "admin_ui/clients/form.html"

    def get_client(self) -> User:
        return get_object_or_404(_client_queryset().select_related("profile"), pk=self.kwargs["pk"])

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        client = self.get_client()
        return render(request, self.template_name, self.context(client, ClientEditForm(user=client)))

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        client = self.get_client()
        form = ClientEditForm(request.POST, user=client)
        if not form.is_valid():
            return render(request, self.template_name, self.context(client, form))
        form.save()
        audit.record("client.updated", actor=request.user, target=client, request=request)
        messages.success(request, "Dossier client enregistré.")
        return redirect("admin_client_detail", pk=client.pk)

    def context(self, client: User, form: ClientEditForm) -> dict:
        return {
            "active_section": "clients",
            "page_title": f"Modifier {client.display_name}",
            "page_subtitle": client.email,
            "submit_label": "Enregistrer",
            "cancel_url": reverse("admin_client_detail", kwargs={"pk": client.pk}),
            "form": form,
        }


# --- Actions sur un client (POST, journalisées) ------------------------------


class ClientActionView(AdminRequiredMixin, View):
    """Base des actions POST sur un client : la cible est toujours un compte `role=client`.

    `role=CLIENT` dans le queryset exclut l'administrateur lui-même : il ne peut donc ni se
    désactiver ni se supprimer depuis le back-office (PRD §5.1.1).
    """

    http_method_names = ["post"]
    audit_action = ""

    def get_client(self) -> User:
        return get_object_or_404(_client_queryset().select_related("profile"), pk=self.kwargs["pk"])

    def perform(self, client: User) -> tuple[dict, str, int]:
        """Applique l'action ; renvoie (détail d'audit, message affiché, niveau de message)."""
        raise NotImplementedError

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        client = self.get_client()
        detail, message, level = self.perform(client)
        audit.record(self.audit_action, actor=request.user, target=client, request=request, detail=detail)
        messages.add_message(request, level, message)
        return redirect("admin_client_detail", pk=client.pk)


class ClientResendInvitationView(ClientActionView):
    """Renvoyer l'invitation : l'ancien lien meurt, un nouveau part (72 h)."""

    audit_action = "client.invitation_resent"

    def perform(self, client: User) -> tuple[dict, str, int]:
        issued = invitations.resend_invitation(user=client, invited_by=self.request.user)
        sent = _send_invitation(self.request, issued)
        detail = {"email": client.email, "invitation_id": issued.invitation.pk, "email_sent": sent}
        if sent:
            return (
                detail,
                f"Nouvelle invitation envoyée à {client.email} — lien valable 72 h.",
                messages.SUCCESS,
            )
        return (
            detail,
            "Invitation réémise, mais l'e-mail n'a pas pu partir (voir les logs).",
            messages.WARNING,
        )


class ClientCancelInvitationView(ClientActionView):
    """Annuler l'invitation en attente : elle expire immédiatement, la trace reste."""

    audit_action = "client.invitation_cancelled"

    def perform(self, client: User) -> tuple[dict, str, int]:
        cancelled = invitations.cancel_pending_invitations(email=client.email)
        detail = {"email": client.email, "cancelled": cancelled}
        if not cancelled:
            return detail, "Aucune invitation en attente à annuler.", messages.INFO
        return detail, "Invitation annulée : le lien ne fonctionne plus.", messages.SUCCESS


class ClientDeactivateView(ClientActionView):
    """Désactiver un client : connexion impossible, sessions fermées, invitations coupées."""

    audit_action = "client.deactivated"

    def perform(self, client: User) -> tuple[dict, str, int]:
        if not client.is_active:
            return {"email": client.email, "changed": False}, "Ce client est déjà désactivé.", messages.INFO
        client.is_active = False
        client.save(update_fields=["is_active"])
        closed = invalidate_sessions(client)
        cancelled = invitations.cancel_pending_invitations(email=client.email)
        detail = {
            "email": client.email,
            "changed": True,
            "sessions_closed": closed,
            "invitations_cancelled": cancelled,
        }
        message = f"{client.display_name} est désactivé : connexion impossible et sessions fermées."
        return detail, message, messages.SUCCESS


class ClientActivateView(ClientActionView):
    """Réactiver un client — à condition qu'il ait déjà un mot de passe."""

    audit_action = "client.activated"

    def perform(self, client: User) -> tuple[dict, str, int]:
        if client.is_active:
            return {"email": client.email, "changed": False}, "Ce client est déjà actif.", messages.INFO
        if not client.has_usable_password():
            message = (
                "Ce compte n'a pas encore de mot de passe : renvoyez-lui une invitation "
                "pour qu'il en définisse un."
            )
            return {"email": client.email, "changed": False}, message, messages.WARNING
        client.is_active = True
        client.save(update_fields=["is_active"])
        message = f"{client.display_name} peut de nouveau se connecter."
        return {"email": client.email, "changed": True}, message, messages.SUCCESS


class ClientAssignPortfolioView(AdminRequiredMixin, View):
    """Affecter (ou remplacer) le portefeuille d'un client — un client = un portefeuille."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        client = get_object_or_404(_client_queryset(), pk=self.kwargs["pk"])
        form = AssignPortfolioForm(request.POST, client=client)
        if not form.is_valid():
            for errors in form.errors.values():
                for error in errors:
                    messages.error(request, error)
            return redirect("admin_client_detail", pk=client.pk)

        portfolio = form.cleaned_data["portfolio"]
        previous = Portfolio.objects.filter(client=client).exclude(pk=portfolio.pk).first()
        with transaction.atomic():
            if previous is not None:
                previous.client = None
                previous.save(update_fields=["client", "updated_at"])
            portfolio.client = client
            portfolio.save(update_fields=["client", "updated_at"])

        detail = {"email": client.email, "portfolio": portfolio.name}
        if previous is not None:
            detail["replaced"] = previous.name
        audit.record(
            "client.portfolio_assigned", actor=request.user, target=client, request=request, detail=detail
        )
        messages.success(request, f"Portefeuille « {portfolio} » affecté à {client.display_name}.")
        return redirect("admin_client_detail", pk=client.pk)


class ClientRemovePortfolioView(AdminRequiredMixin, View):
    """Retirer le portefeuille d'un client : le portefeuille redevient libre (non affecté)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        client = get_object_or_404(_client_queryset(), pk=self.kwargs["pk"])
        portfolio = Portfolio.objects.filter(client=client).first()
        if portfolio is None:
            messages.info(request, "Ce client n'a aucun portefeuille à retirer.")
            return redirect("admin_client_detail", pk=client.pk)
        portfolio.client = None
        portfolio.save(update_fields=["client", "updated_at"])
        audit.record(
            "client.portfolio_removed",
            actor=request.user,
            target=client,
            request=request,
            detail={"portfolio": portfolio.name},
        )
        messages.success(request, f"Portefeuille « {portfolio} » retiré de {client.display_name}.")
        return redirect("admin_client_detail", pk=client.pk)


class ClientDeleteView(AdminRequiredMixin, View):
    """Supprimer un client : compte, dossier et invitations (purge RGPD, PRD §5.1.1)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        client = get_object_or_404(_client_queryset().select_related("profile"), pk=self.kwargs["pk"])
        portfolio = Portfolio.objects.filter(client=client).first()
        detail = {"email": client.email, "portfolio": portfolio.name if portfolio else None}
        audit.record("client.deleted", actor=request.user, target=client, request=request, detail=detail)
        mine = Q(email__iexact=client.email) | Q(user=client)
        purged = Invitation.objects.filter(mine).count()
        Invitation.objects.filter(mine).delete()
        email = client.email
        client.delete()  # profil en cascade, portefeuille en SET_NULL
        logger.info("client supprimé", extra={"email": email, "invitations_purged": purged})
        messages.success(request, f"Client {email} supprimé (dossier et invitations purgés).")
        return redirect("admin_client_list")


# --- Portefeuilles (PRD §5.1.2) ---------------------------------------------


class PortfolioListView(AdminRequiredMixin, ListView):
    """Les fonds mappés : client affecté, points en base, dernier run de synchro."""

    template_name = "admin_ui/portfolios/list.html"
    context_object_name = "portfolios"

    def get_queryset(self):
        return (
            Portfolio.objects.select_related("client")
            .annotate(points_count=Count("points"), last_session=Max("points__session"))
            .order_by("name")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            active_section="portfolios",
            free_portfolios=Portfolio.objects.filter(client__isnull=True).count(),
        )
        return context


class PortfolioCreateView(AdminRequiredMixin, CreateView):
    """Créer un mapping de fonds (slug, devise, client, options)."""

    model = Portfolio
    form_class = PortfolioForm
    template_name = "admin_ui/portfolios/form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            active_section="portfolios",
            page_title="Nouveau portefeuille",
            page_subtitle="Le slug doit correspondre au fonds côté API ; la synchro s'active ensuite ici.",
            submit_label="Créer le portefeuille",
            cancel_url=reverse("admin_portfolio_list"),
        )
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        audit.record(
            "portfolio.created",
            actor=self.request.user,
            target=self.object,
            request=self.request,
            detail={"name": self.object.name, "client": getattr(self.object.client, "email", None)},
        )
        messages.success(self.request, f"Portefeuille « {self.object} » créé.")
        return response

    def get_success_url(self) -> str:
        return reverse("admin_portfolio_detail", kwargs={"slug": self.object.name})


class PortfolioDeployView(AdminRequiredMixin, View):
    """« Déployer un fonds » (PRD §5.1.3, F5) : un formulaire, puis un `Job` sur la file `long`.

    Seule action admin qui parte d'un formulaire (nom, mandate, univers) : le GET lit la
    liste des mandates **en base** (le snapshot de la synchro, jamais l'API), le POST empile
    un `Job(kind=deploy)` sans portefeuille — le worker crée le fonds côté API puis le mappe.
    Un seul déploiement à la fois : tant qu'un job attend son verdict, le formulaire renvoie
    vers son suivi plutôt que d'empiler un second fonds.
    """

    template_name = "admin_ui/portfolios/deploy.html"

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return render(request, self.template_name, self.context(DeployForm()))

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not jobs.write_enabled():
            messages.error(
                request,
                "Écriture désactivée : l'API n'expose pas ses routes d'écriture "
                "(HEDGE_FUND_API_WRITE=0) — rien n'a été mis en file.",
            )
            return redirect("admin_portfolio_deploy")
        active = jobs.active_deploy()
        if active is not None:
            messages.info(
                request,
                "Un déploiement est déjà en file : attendez son verdict avant d'en lancer un autre.",
            )
            return redirect("admin_portfolio_deploy_status", pk=active.pk)
        form = DeployForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, self.context(form))
        data = form.cleaned_data
        job = jobs.enqueue_deploy(
            name=data["name"],
            mandate=data["mandate"],
            universe=data["universe"],
            requested_by=request.user,
        )
        audit.record(
            "job.deploy.requested",
            actor=request.user,
            target=job,
            request=request,
            detail={
                "name": data["name"],
                "mandate": data["mandate"],
                "universe": data["universe"],
                "status": job.status,
            },
        )
        if job.status == Job.Status.ERROR:
            messages.error(request, f"Déploiement non lancé : {job.message}")
            return redirect("admin_portfolio_deploy")
        messages.success(
            request,
            f"Déploiement de « {data['name']} » mis en file (file longue) — le verdict s'affiche ici.",
        )
        return redirect("admin_portfolio_deploy_status", pk=job.pk)

    def context(self, form: DeployForm) -> dict:
        mandates = list(Mandate.objects.order_by("name"))
        return {
            "active_section": "portfolios",
            "page_title": "Déployer un fonds",
            "page_subtitle": (
                "Un mandate enregistré côté API, un univers de tickers, un nom : le fonds naît côté "
                "API puis se mappe ici en portefeuille."
            ),
            "form": form,
            "mandates": [mandate for mandate in mandates if mandate.is_valid],
            "broken_mandates": [mandate for mandate in mandates if not mandate.is_valid],
            "mandates_synced_at": max((mandate.synced_at for mandate in mandates), default=None),
            "writes_enabled": jobs.write_enabled(),
            "active_deploy": jobs.active_deploy(),
        }


class DeployStatusView(AdminRequiredMixin, View):
    """Suivi d'un déploiement : la carte du job, en polling, puis le lien vers la fiche créée."""

    template_name = "admin_ui/portfolios/deploy_status.html"

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        job = get_object_or_404(
            Job.objects.select_related("portfolio", "requested_by"),
            pk=self.kwargs["pk"],
            kind=Job.Kind.DEPLOY,
        )
        name = job.payload.get("name", "—") if isinstance(job.payload, dict) else "—"
        return render(
            request,
            self.template_name,
            {
                "active_section": "portfolios",
                "page_title": f"Déploiement · {name}",
                "page_subtitle": "Le worker déploie le mandate côté API, puis mappe le fonds.",
                "job": job,
                "job_stuck": jobs.looks_stuck(job),
            },
        )


class PortfolioDetailView(AdminRequiredMixin, View):
    """Fiche d'un portefeuille : le formulaire de mapping (GET l'affiche, POST l'enregistre)."""

    template_name = "admin_ui/portfolios/detail.html"

    def get_portfolio(self) -> Portfolio:
        return get_object_or_404(Portfolio.objects.select_related("client"), name=self.kwargs["slug"])

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = self.get_portfolio()
        return render(request, self.template_name, self.context(portfolio, PortfolioForm(instance=portfolio)))

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = self.get_portfolio()
        form = PortfolioForm(request.POST, instance=portfolio)
        if not form.is_valid():
            return render(request, self.template_name, self.context(portfolio, form))
        saved = form.save()
        audit.record(
            "portfolio.updated",
            actor=request.user,
            target=saved,
            request=request,
            detail={"name": saved.name, "client": getattr(saved.client, "email", None)},
        )
        messages.success(request, "Portefeuille enregistré.")
        return redirect("admin_portfolio_detail", slug=saved.name)

    def context(self, portfolio: Portfolio, form: PortfolioForm) -> dict:
        latest = portfolio.jobs.filter(kind=Job.Kind.SYNC).first()
        return {
            "active_section": "portfolios",
            "form": form,
            **_sync_card_context(portfolio, latest),
            **_action_card_context(portfolio),
        }


def _sync_card_context(portfolio: Portfolio | None, job: Job | None) -> dict:
    """Contexte de la carte « Synchro » : les points, les runs, le job suivi (s'il y en a un)."""
    stats = (
        portfolio.points.aggregate(count=Count("id"), last_session=Max("session"))
        if portfolio is not None
        else {"count": 0, "last_session": None}
    )
    return {
        "portfolio": portfolio,
        "job": job,
        "points_count": stats["count"],
        "last_session": stats["last_session"],
        "sync_runs": portfolio.sync_runs.all()[:5] if portfolio is not None else [],
        "job_stuck": jobs.looks_stuck(job) if job is not None else False,
    }


def _action_card_context(portfolio: Portfolio | None, job: Job | None = None) -> dict:
    """Contexte de la carte « Actions » : kill-switch, écriture autorisée, job suivi.

    Le job suivi est celui qu'on vient de déclencher (fragment HTMX), sinon le dernier job
    d'action du portefeuille : la halte ou la reprise qui vient de passer reste lisible
    après un rechargement. Les clés sont préfixées `action_*` parce que la carte « Synchro »
    incluse sur la même page utilise déjà `job` et `job_stuck`.
    """
    if portfolio is None:
        tracked = None
        last_verify = None
        active = None
    else:
        tracked = job or portfolio.jobs.exclude(kind=Job.Kind.SYNC).first()
        last_verify = portfolio.jobs.filter(kind=Job.Kind.VERIFY).first()
        active = jobs.active_write(portfolio)
    return {
        "portfolio": portfolio,
        "action_job": tracked,
        "action_job_stuck": jobs.looks_stuck(tracked) if tracked is not None else False,
        "halt_form": HaltForm(),
        "writes_enabled": jobs.write_enabled(),
        "active_action": active,
        "last_verify": last_verify,
    }


class PortfolioSyncView(AdminRequiredMixin, View):
    """« Synchroniser maintenant » : un `Job` en file `default`, **aucun appel API ici** (PRD §6.5).

    Le worker est le seul à détenir le token ; la vue empile, journalise l'action
    (`job.sync.requested`, cible = le job) et revient sur la fiche, qui suit le job.
    Un portefeuille dont la sync est déjà en file n'en reçoit pas une seconde.
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = get_object_or_404(Portfolio.objects.select_related("client"), name=self.kwargs["slug"])
        if jobs.active_sync(portfolio) is not None:
            messages.info(request, "Une synchronisation est déjà en file pour ce portefeuille.")
            return redirect("admin_portfolio_detail", slug=portfolio.name)
        job = jobs.enqueue_sync(portfolio, requested_by=request.user)
        audit.record(
            "job.sync.requested",
            actor=request.user,
            target=job,
            request=request,
            detail={"portfolio": portfolio.name, "status": job.status},
        )
        if job.status == Job.Status.ERROR:
            messages.error(request, f"Synchronisation non lancée : {job.message}")
        else:
            messages.success(request, "Synchronisation mise en file — le résultat s'affiche sur la fiche.")
        return redirect("admin_portfolio_detail", slug=portfolio.name)


def _portfolio_for(slug: str) -> Portfolio:
    """Le portefeuille visé par une action, ou `404` — le slug est la clé du fonds."""
    return get_object_or_404(Portfolio.objects.select_related("client"), name=slug)


def _write_refusal(request: HttpRequest, portfolio: Portfolio) -> HttpResponse | None:
    """Refus commun des écritures : API en lecture seule, ou action déjà en file.

    Renvoie la réponse de refus (message + retour sur la fiche) ou `None` si l'action peut
    partir. Une seule écriture à la fois par portefeuille : un tick ne doit pas doubler une
    halte en attente d'exécution.
    """
    if not jobs.write_enabled():
        messages.error(
            request,
            "Écriture désactivée : l'API n'expose pas ses routes d'écriture "
            "(HEDGE_FUND_API_WRITE=0) — rien n'a été mis en file.",
        )
        return redirect("admin_portfolio_detail", slug=portfolio.name)
    active = jobs.active_write(portfolio)
    if active is not None:
        messages.info(
            request,
            f"Une action est déjà en file pour ce portefeuille ({active.get_kind_display().lower()}) : "
            "attendez son verdict avant d'en déclencher une autre.",
        )
        return redirect("admin_portfolio_detail", slug=portfolio.name)
    return None


def _after_action(
    request: HttpRequest,
    portfolio: Portfolio,
    job: Job,
    *,
    audit_action: str,
    success: str,
    detail: dict | None = None,
) -> HttpResponse:
    """Journalise l'action demandée (`target` = le job) et revient sur la fiche, qui suit le job."""
    audit.record(
        audit_action,
        actor=request.user,
        target=job,
        request=request,
        detail={"portfolio": portfolio.name, "status": job.status, **(detail or {})},
    )
    if job.status == Job.Status.ERROR:
        messages.error(request, f"Action non lancée : {job.message}")
    else:
        messages.success(request, success)
    return redirect("admin_portfolio_detail", slug=portfolio.name)


class PortfolioTickView(AdminRequiredMixin, View):
    """« Tick » : un cycle du fonds (LLM, file `long`) — un `Job`, **aucun appel API ici**."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = _portfolio_for(self.kwargs["slug"])
        if (refusal := _write_refusal(request, portfolio)) is not None:
            return refusal
        job = jobs.enqueue_tick(portfolio, requested_by=request.user)
        return _after_action(
            request,
            portfolio,
            job,
            audit_action="job.tick.requested",
            success="Tick mis en file (file longue) — le verdict s'affiche sur la fiche.",
        )


class PortfolioHaltView(AdminRequiredMixin, View):
    """« Halte » : le kill-switch du fonds. La raison est obligatoire (trois caractères au moins)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = _portfolio_for(self.kwargs["slug"])
        if (refusal := _write_refusal(request, portfolio)) is not None:
            return refusal
        form = HaltForm(request.POST)
        if not form.is_valid():
            first = next(iter(form.errors.values()))[0]
            messages.error(request, f"Halte non demandée : {first}")
            return redirect("admin_portfolio_detail", slug=portfolio.name)
        reason = form.cleaned_data["reason"]
        job = jobs.enqueue_halt(portfolio, reason=reason, requested_by=request.user)
        return _after_action(
            request,
            portfolio,
            job,
            audit_action="job.halt.requested",
            success=f"Halte mise en file : « {reason} ».",
            detail={"reason": reason},
        )


class PortfolioResumeView(AdminRequiredMixin, View):
    """« Reprise » : lever le kill-switch d'un fonds halté (l'API refuse si rien ne l'est)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = _portfolio_for(self.kwargs["slug"])
        if (refusal := _write_refusal(request, portfolio)) is not None:
            return refusal
        job = jobs.enqueue_resume(portfolio, requested_by=request.user)
        return _after_action(
            request,
            portfolio,
            job,
            audit_action="job.resume.requested",
            success="Reprise mise en file — le kill-switch sera levé côté API.",
        )


class PortfolioVerifyView(AdminRequiredMixin, View):
    """« Vérifier le ledger » : la chaîne d'empreintes, en base locale — aucun token requis.

    Une vérification déjà en file n'est pas doublée : la chaîne ne bouge pas entre-temps.
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        portfolio = _portfolio_for(self.kwargs["slug"])
        if jobs.active_verify(portfolio) is not None:
            messages.info(request, "Une vérification du ledger est déjà en file pour ce portefeuille.")
            return redirect("admin_portfolio_detail", slug=portfolio.name)
        job = jobs.enqueue_verify(portfolio, requested_by=request.user)
        return _after_action(
            request,
            portfolio,
            job,
            audit_action="job.verify.requested",
            success="Vérification du ledger mise en file — le verdict s'affiche sur la fiche.",
        )


class JobProgressView(AdminRequiredMixin, View):
    """Fragment de suivi d'un job (PRD §6.6) : la carte concernée, re-rendue telle quelle.

    La `hx-get` toutes les 2 s est portée par la carte elle-même ; quand le job a fini, le
    fragment n'a plus d'attribut HTMX et le polling s'arrête de lui-même. Une synchro
    re-rend la carte « Synchro », un déploiement sa propre carte (le job, puis le lien vers
    la fiche), toute autre action la carte « Actions ».
    """

    sync_template = "admin_ui/jobs/_sync_card.html"
    action_template = "admin_ui/jobs/_action_card.html"
    deploy_template = "admin_ui/jobs/_deploy_card.html"
    job_template = "admin_ui/jobs/_job.html"

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        job = get_object_or_404(Job.objects.select_related("portfolio", "requested_by"), pk=self.kwargs["pk"])
        context = {"job": job, "job_stuck": jobs.looks_stuck(job)}
        if job.kind == Job.Kind.DEPLOY:
            return render(request, self.deploy_template, context)
        if job.portfolio is None:
            return render(request, self.job_template, context)
        if job.kind == Job.Kind.SYNC:
            return render(request, self.sync_template, _sync_card_context(job.portfolio, job))
        return render(request, self.action_template, _action_card_context(job.portfolio, job))


# --- Journal d'audit (PRD §6.4) ----------------------------------------------


class AuditListView(AdminRequiredMixin, ListView):
    """Le journal, en lecture seule : filtres par action, auteur et type de cible."""

    template_name = "admin_ui/audit/list.html"
    context_object_name = "entries"
    paginate_by = 50

    def get_queryset(self):
        entries = AuditLog.objects.select_related("actor")
        action = self.request.GET.get("action", "")
        actor = self.request.GET.get("actor", "")
        target = self.request.GET.get("target", "")
        if action:
            entries = entries.filter(action=action)
        if actor == "system":
            entries = entries.filter(actor__isnull=True)
        elif actor.isdigit():
            entries = entries.filter(actor_id=int(actor))
        if target:
            entries = entries.filter(target_type=target)
        return entries

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            active_section="audit",
            actions=AuditLog.objects.order_by("action").values_list("action", flat=True).distinct(),
            actors=User.objects.filter(audit_entries__isnull=False).distinct().order_by("email"),
            targets=AuditLog.objects.exclude(target_type="")
            .order_by("target_type")
            .values_list("target_type", flat=True)
            .distinct(),
            total=context["paginator"].count,
            filters={
                "action": self.request.GET.get("action", ""),
                "actor": self.request.GET.get("actor", ""),
                "target": self.request.GET.get("target", ""),
            },
            filtered=bool(self.request.GET),
        )
        return context
