"""Authentification : connexion / déconnexion (S0) et acceptation d'une invitation (S1).

Le mot de passe oublié et la 2FA arrivent avec la suite de S1/S2 (PRD §5.1.1, §8.1).
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from apps.accounts import invitations
from apps.accounts.forms import SetPasswordForm
from apps.accounts.models import Invitation
from apps.core import audit

logger = logging.getLogger(__name__)

#: État d'un jeton d'invitation → code HTTP de la page (PRD §5.3 : 404/410 soignées).
INVITATION_HTTP_STATUS = {"unknown": 404, "accepted": 410, "expired": 410, "pending": 200}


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


def invitation_state(invitation: Invitation | None) -> str:
    """`unknown` (jeton inconnu), `accepted`, `expired` ou `pending`."""
    return invitation.state if invitation is not None else "unknown"


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_post_parameters("new_password1", "new_password2"), name="dispatch")
class InvitationAcceptView(View):
    """`/invitation/<token>/` : le client invité définit son mot de passe puis est connecté.

    Le jeton est à usage unique : une fois accepté (ou expiré, ou annulé par l'admin), la
    page répond `410` avec un message clair ; un jeton inconnu répond `404` (PRD §8.1).
    """

    template_name = "pages/accounts/invitation.html"

    def _render(
        self, request: HttpRequest, token: str, invitation: Invitation | None, form=None
    ) -> HttpResponse:
        state = invitation_state(invitation)
        context = {
            "token": token,
            "state": state,
            "invitation": invitation,
            "form": form,
            "email": invitation.email if invitation is not None else "",
        }
        return render(request, self.template_name, context, status=INVITATION_HTTP_STATUS[state])

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        invitation = invitations.invitation_for_token(token)
        if invitation_state(invitation) != "pending":
            return self._render(request, token, invitation)
        return self._render(request, token, invitation, SetPasswordForm(user=invitation.user))

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        invitation = invitations.invitation_for_token(token)
        if invitation_state(invitation) != "pending":
            return self._render(request, token, invitation)
        form = SetPasswordForm(request.POST, user=invitation.user)
        if not form.is_valid():
            return self._render(request, token, invitation, form)

        user = invitations.accept_invitation(invitation, password=form.cleaned_data["new_password1"])
        audit.record("client.invitation_accepted", actor=user, target=user, request=request)
        login(request, user)
        logger.info("invitation acceptée", extra={"user": user.email})
        messages.success(request, "Mot de passe enregistré — bienvenue.")
        return redirect("home")
