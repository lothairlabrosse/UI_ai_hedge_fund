"""Lecture des réglages depuis l'environnement, avec chargement facultatif de `.env`.

Un seul endroit décide de la sémantique : `env()` (chaîne), `env_bool()` (``1/true/yes/on``),
`env_int()` (entier), `env_list()` (liste séparée par des virgules). `required=True` lève
`ImproperlyConfigured` plutôt que de laisser un réglage critique vide en production.
"""

from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
TRUTHY = {"1", "true", "yes", "on"}


def _parse_value(raw: str) -> str:
    """`valeur`, `"valeur"` ou `valeur  # commentaire` → la valeur seule."""
    value = raw.strip()
    if value[:1] in {'"', "'"}:
        quote = value[0]
        end = value.find(quote, 1)
        return value[1:end] if end != -1 else value[1:]
    return value.split(" #", 1)[0].strip()


def load_dotenv(path: Path | None = None) -> None:
    """Charge `BASE_DIR/.env` sans jamais écraser une variable déjà définie."""
    dotenv = path or Path(os.environ.get("DJANGO_ENV_FILE", BASE_DIR / ".env"))
    if not dotenv.is_file():
        return
    for raw in dotenv.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), _parse_value(value))


load_dotenv()


def env(name: str, default: str | None = None, *, required: bool = False) -> str | None:
    value = os.environ.get(name, default)
    if required and not value:
        raise ImproperlyConfigured(f"La variable d'environnement {name} est obligatoire.")
    return value


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in TRUTHY


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ImproperlyConfigured(f"{name} doit être un entier (reçu : {raw!r}).") from exc


def env_list(name: str, default: str = "", *, required: bool = False) -> list[str]:
    raw = env(name, default, required=required) or ""
    return [item.strip() for item in raw.split(",") if item.strip()]
