"""Réglages de développement : `DEBUG`, rechargement auto, e-mails dans la console.

    make dev            # sqlite + cache mémoire, aucune dépendance externe
    docker compose -f compose.dev.yaml up -d db redis
    DATABASE_URL=postgres://portfolio:portfolio@localhost:5432/portfolio \\
      REDIS_URL=redis://localhost:6379/0 make dev
"""

from __future__ import annotations

from config.env import env_bool
from config.logging import build_logging
from config.settings.base import *  # noqa: F403

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "0.0.0.0", "[::1]"]
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
INTERNAL_IPS = ["127.0.0.1"]

# Pas de WhiteNoise en dev : `runserver` sert lui-même `static/`, et `staticfiles/` n'existe pas.
MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m]  # noqa: F405

# `DJANGO_SQL_LOG=1 make dev` journalise chaque requête SQL (utile pour `assertNumQueries`).
LOGGING = build_logging(json_output=False, level="DEBUG" if env_bool("DJANGO_SQL_LOG") else "INFO")
if env_bool("DJANGO_SQL_LOG"):
    LOGGING["loggers"]["django.db.backends"] = {
        "handlers": ["console"],
        "level": "DEBUG",
        "propagate": False,
    }

# Barre d'outils Django en dev, seulement si elle est installée (`pip install -e ".[dev]"`).
if env_bool("DJANGO_DEBUG_TOOLBAR", True):
    try:
        import debug_toolbar  # noqa: F401
    except ImportError:  # pragma: no cover - dépend de l'environnement local
        pass
    else:
        from django.conf import settings as django_settings

        INSTALLED_APPS += ["debug_toolbar"]  # noqa: F405
        MIDDLEWARE.insert(0, "debug_toolbar.middleware.DebugToolbarMiddleware")  # noqa: F405
        # `django_settings.DEBUG`, pas la variable de ce module : pytest-django force
        # `DEBUG=False` pendant les tests, et `config.urls` ne pose alors pas les routes
        # `djdt:` — la barre ne doit pas se rendre sur des pages qui n'ont pas ses URLs.
        DEBUG_TOOLBAR_CONFIG = {"SHOW_TOOLBAR_CALLBACK": lambda request: django_settings.DEBUG}
