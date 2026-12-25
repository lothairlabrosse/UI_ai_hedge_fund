"""Routes `/admin/…` du back-office (PRD §6.9) : clients, portefeuilles, journal d'audit.

Les actions (invitation, désactivation, affectation…) sont des `POST` sur des URLs dédiées :
aucune ne se déclenche par un `GET`, donc un lien partagé ou préchargé ne change rien.
"""

from __future__ import annotations

from django.urls import path

from apps.admin_ui import views

urlpatterns = [
    # Clients (PRD §5.1.1)
    path("clients/", views.ClientListView.as_view(), name="admin_client_list"),
    path("clients/nouveau/", views.ClientCreateView.as_view(), name="admin_client_create"),
    path("clients/<int:pk>/", views.ClientDetailView.as_view(), name="admin_client_detail"),
    path("clients/<int:pk>/modifier/", views.ClientUpdateView.as_view(), name="admin_client_update"),
    path(
        "clients/<int:pk>/invitation/renvoyer/",
        views.ClientResendInvitationView.as_view(),
        name="admin_client_resend_invitation",
    ),
    path(
        "clients/<int:pk>/invitation/annuler/",
        views.ClientCancelInvitationView.as_view(),
        name="admin_client_cancel_invitation",
    ),
    path(
        "clients/<int:pk>/desactiver/", views.ClientDeactivateView.as_view(), name="admin_client_deactivate"
    ),
    path("clients/<int:pk>/reactiver/", views.ClientActivateView.as_view(), name="admin_client_activate"),
    path(
        "clients/<int:pk>/portefeuille/",
        views.ClientAssignPortfolioView.as_view(),
        name="admin_client_assign_portfolio",
    ),
    path(
        "clients/<int:pk>/portefeuille/retirer/",
        views.ClientRemovePortfolioView.as_view(),
        name="admin_client_remove_portfolio",
    ),
    path("clients/<int:pk>/supprimer/", views.ClientDeleteView.as_view(), name="admin_client_delete"),
    # Portefeuilles (PRD §5.1.2) — le slug `name` est la clé du fonds côté API
    path("portefeuilles/", views.PortfolioListView.as_view(), name="admin_portfolio_list"),
    path("portefeuilles/nouveau/", views.PortfolioCreateView.as_view(), name="admin_portfolio_create"),
    # Déployer un fonds (PRD §5.1.3, F5) : avant `<slug:slug>/`, « deployer » est un slug valide
    path("portefeuilles/deployer/", views.PortfolioDeployView.as_view(), name="admin_portfolio_deploy"),
    path(
        "portefeuilles/deployer/<int:pk>/",
        views.DeployStatusView.as_view(),
        name="admin_portfolio_deploy_status",
    ),
    path("portefeuilles/<slug:slug>/", views.PortfolioDetailView.as_view(), name="admin_portfolio_detail"),
    path(
        "portefeuilles/<slug:slug>/synchroniser/",
        views.PortfolioSyncView.as_view(),
        name="admin_portfolio_sync",
    ),
    path("portefeuilles/<slug:slug>/tick/", views.PortfolioTickView.as_view(), name="admin_portfolio_tick"),
    path("portefeuilles/<slug:slug>/halte/", views.PortfolioHaltView.as_view(), name="admin_portfolio_halt"),
    path(
        "portefeuilles/<slug:slug>/reprise/",
        views.PortfolioResumeView.as_view(),
        name="admin_portfolio_resume",
    ),
    path(
        "portefeuilles/<slug:slug>/verifier/",
        views.PortfolioVerifyView.as_view(),
        name="admin_portfolio_verify",
    ),
    # Suivi d'un job (PRD §6.6) — fragment HTMX en lecture seule
    path("jobs/<int:pk>/", views.JobProgressView.as_view(), name="admin_job_progress"),
    # Journal d'audit (PRD §6.4)
    path("audit/", views.AuditListView.as_view(), name="admin_audit_list"),
]
