"""Les réglages de production se chargent avec un environnement minimal.

Garde-fou : un nom utilisé dans `config/settings/prod.py` mais non importé (`env_int` par
exemple) ne se voit pas en dev, seulement au démarrage en production. On importe donc le
module dans un sous-processus, avec un environnement complet mais sans `.env`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

PROD_ENV = {
    "DJANGO_SETTINGS_MODULE": "config.settings.prod",
    "DJANGO_SECRET_KEY": "cle-de-production-de-test-0123456789-abcdefghijklmnop",
    "DJANGO_ALLOWED_HOSTS": "portfolio.example.com,www.portfolio.example.com",
    "DJANGO_CSRF_TRUSTED_ORIGINS": "https://portfolio.example.com",
    "DATABASE_URL": "postgres://portfolio:portfolio@db:5432/portfolio",
    "REDIS_URL": "redis://redis:6379/1",
    "SENTRY_DSN": "",
    "DJANGO_ENV_FILE": "/nonexistent/.env",  # isole le test du `.env` du développeur
}


def _import_prod(overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **PROD_ENV, **(overrides or {})}
    code = (
        "from config.settings import prod as s;"
        "print(s.DEBUG, s.SECURE_SSL_REDIRECT, s.SESSION_COOKIE_SECURE,"
        " s.STORAGES['staticfiles']['BACKEND'].rsplit('.', 1)[-1], s.SECURE_HSTS_SECONDS, s.EMAIL_TIMEOUT)"
    )
    return subprocess.run(
        [sys.executable, "-c", code], cwd=BASE_DIR, env=env, capture_output=True, text=True, check=False
    )


def test_prod_settings_import_with_required_environment_only():
    result = _import_prod()

    assert result.returncode == 0, result.stderr
    debug, ssl_redirect, cookie_secure, storage, hsts, email_timeout = result.stdout.split()
    assert (debug, ssl_redirect, cookie_secure) == ("False", "True", "True")
    assert storage == "CompressedManifestStaticFilesStorage"
    assert (hsts, email_timeout) == ("2592000", "10")


def test_prod_settings_accept_an_overridden_hsts_and_email_timeout():
    result = _import_prod({"DJANGO_HSTS_SECONDS": "0", "EMAIL_TIMEOUT": "3"})

    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-2:] == ["0", "3"]


def test_prod_settings_require_the_deployment_secrets():
    for missing in ("DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "DJANGO_CSRF_TRUSTED_ORIGINS"):
        env = {**os.environ, **PROD_ENV}
        env.pop(missing, None)
        result = subprocess.run(
            [sys.executable, "-c", "from config.settings import prod"],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0, f"{missing} devrait être obligatoire"
        assert missing in result.stderr
