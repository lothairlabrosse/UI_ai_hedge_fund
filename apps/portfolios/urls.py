"""Routes du tableau de bord client (PRD §6.9) — toutes en `GET`, toutes en lecture seule."""

from django.urls import path

from apps.portfolios import views

urlpatterns = [
    path("dashboard/", views.dashboard, name="dashboard"),
    path("dashboard/kpis/", views.dashboard_kpis, name="dashboard_kpis"),
    path("dashboard/equity/", views.dashboard_equity, name="dashboard_equity"),
    path("dashboard/positions/", views.dashboard_positions, name="dashboard_positions"),
]
