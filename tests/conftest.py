"""Configuration des tests : sqlite en mémoire + cache local, quoi qu'il y ait dans `.env`.

L'environnement est fixé avant le chargement des settings (`config/env.py` lit `os.environ`
à l'import), donc un `.env` de dev ou de prod ne peut pas détourner la suite de tests.
"""

from __future__ import annotations

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
os.environ["DATABASE_URL"] = "sqlite://:memory:"
os.environ.pop("REDIS_URL", None)
os.environ.pop("SENTRY_DSN", None)

import pytest  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402


@pytest.fixture
def admin_user(db):
    """Administrateur métier (`role=admin`), sans accès `/django-admin/`."""
    return get_user_model().objects.create_user(
        email="Admin@Example.com",
        password="mot-de-passe-de-test-1",
        role="admin",
        first_name="Ada",
        last_name="Lovelace",
    )


@pytest.fixture
def client_user(db):
    """Client : lecture seule de son portefeuille."""
    return get_user_model().objects.create_user(
        email="client@example.com", password="mot-de-passe-de-test-2", first_name="Camille"
    )
