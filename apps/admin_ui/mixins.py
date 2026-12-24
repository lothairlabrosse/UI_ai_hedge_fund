"""Garde du back-office : réservé aux administrateurs métier (`role=admin`, PRD §8.2)."""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied


class AdminRequiredMixin(LoginRequiredMixin):
    """Visiteur anonyme → `/login/?next=…` ; client connecté → `403` (jamais un 404 muet).

    `is_admin_role` est le rôle métier : `is_staff`/`is_superuser` ne concernent que
    `/django-admin/` et n'ouvrent rien ici.
    """

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_admin_role:
            raise PermissionDenied("Le back-office est réservé aux administrateurs.")
        return super().dispatch(request, *args, **kwargs)
