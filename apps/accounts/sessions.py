"""Invalidation des sessions ouvertes d'un compte (désactivation, reset — PRD §8.1).

Les sessions vivent en base (`SESSION_ENGINE` par défaut) : on relit chaque session encore
valide, on regarde son `_auth_user_id` décodé et on supprime les siennes. Le volume d'une
instance (quelques comptes) rend le balayage anodin ; il évite d'avoir à stocker un index
utilisateur → sessions que Django ne fournit pas.
"""

from __future__ import annotations

from django.contrib.sessions.models import Session
from django.utils import timezone

from apps.accounts.models import User


def invalidate_sessions(user: User) -> int:
    """Supprime les sessions encore valides de ce compte ; renvoie leur nombre."""
    user_id = str(user.pk)
    deleted = 0
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        if session.get_decoded().get("_auth_user_id") == user_id:
            session.delete()
            deleted += 1
    return deleted
