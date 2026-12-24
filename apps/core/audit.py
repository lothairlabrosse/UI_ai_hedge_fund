"""Journal d'audit : une ligne par action d'administration (PRD §6.4, §8.4).

    record("client.invited", actor=request.user, target=user, request=request,
           detail={"email": user.email})

`target` est un modèle (son `_meta.model_name` et sa clé primaire sont recopiés en chaînes)
ou `None` pour une action système (`actor=None` : sync planifiée, worker). Le journal est
en écriture seule : rien ici ne modifie ni ne supprime une entrée.
"""

from __future__ import annotations

from typing import Any

from django.db import models
from django.http import HttpRequest

from apps.core.models import AuditLog

FORWARDED_FOR = "HTTP_X_FORWARDED_FOR"
REMOTE_ADDR = "REMOTE_ADDR"


def client_ip(request: HttpRequest | None) -> str | None:
    """IP du client : `X-Forwarded-For` (posé par Caddy) d'abord, `REMOTE_ADDR` ensuite."""
    if request is None:
        return None
    forwarded = (request.META.get(FORWARDED_FOR) or "").split(",")[0].strip()
    return forwarded or request.META.get(REMOTE_ADDR) or None


def record(
    action: str,
    *,
    actor=None,
    target: models.Model | None = None,
    detail: dict[str, Any] | None = None,
    request: HttpRequest | None = None,
) -> AuditLog:
    """Écrit une entrée d'audit et la renvoie.

    `actor` peut être un utilisateur ou `None` (action système) ; un utilisateur non
    enregistré (pas de clé primaire) est traité comme `None` pour ne pas lever.
    """
    target_type = ""
    target_id = ""
    if target is not None:
        target_type = target._meta.model_name or ""
        target_id = "" if target.pk is None else str(target.pk)
    return AuditLog.objects.create(
        actor=actor if getattr(actor, "pk", None) is not None else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail=detail or {},
        ip=client_ip(request),
    )
