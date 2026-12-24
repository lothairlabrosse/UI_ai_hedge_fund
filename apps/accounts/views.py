"""Authentification : connexion / déconnexion (S0). Invitation, mot de passe oublié et 2FA : S1/S2."""

from __future__ import annotations

import logging

from django.contrib.auth import views as auth_views
from django.http import HttpRequest, HttpResponse

logger = logging.getLogger(__name__)


class LoginView(auth_views.LoginView):
    """Connexion par e-mail, rendue avec le design system (`pages/accounts/login.html`)."""

    template_name = "pages/accounts/login.html"
    redirect_authenticated_user = True

    def form_valid(self, form) -> HttpResponse:
        response = super().form_valid(form)
        meta = self.request.META
        forwarded = (meta.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
        ip = forwarded or meta.get("REMOTE_ADDR")
        user = self.request.user
        user.last_login_ip = ip or None
        user.save(update_fields=["last_login_ip"])
        logger.info("connexion réussie", extra={"user": user.email})
        return response

    def form_invalid(self, form) -> HttpResponse:
        logger.warning("connexion refusée", extra={"user": self.request.POST.get("username", "")[:254]})
        return super().form_invalid(form)


class LogoutView(auth_views.LogoutView):
    """Déconnexion (POST uniquement, jeton CSRF) puis retour à la page de connexion."""

    next_page = "login"

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if request.user.is_authenticated:
            logger.info("déconnexion", extra={"user": request.user.email})
        return super().post(request, *args, **kwargs)
