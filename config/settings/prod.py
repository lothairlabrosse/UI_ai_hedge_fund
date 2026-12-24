"""Réglages de production : HTTPS derrière Caddy, statiques WhiteNoise, logs JSON.

`DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS` et `DATABASE_URL` sont obligatoires : l'application
refuse de démarrer sans eux plutôt que de tourner avec un secret par défaut.
"""

from __future__ import annotations

from config.env import env, env_bool, env_int, env_list
from config.logging import build_logging
from config.settings.base import *  # noqa: F403

DEBUG = False

SECRET_KEY = env("DJANGO_SECRET_KEY", required=True)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", required=True)
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", required=True)

# --- Derrière Caddy (TLS terminé au proxy, `X-Forwarded-Proto`) -------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("DJANGO_SSL_REDIRECT", True)
SECURE_HSTS_SECONDS = env_int("DJANGO_HSTS_SECONDS", 60 * 60 * 24 * 30)  # noqa: F405
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14  # 14 jours
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
CSRF_FAILURE_VIEW = "django.views.csrf.csrf_failure"

# --- Statiques : WhiteNoise hache et compresse, Caddy ne lit pas le disque --
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
WHITENOISE_MAX_AGE = 60 * 60 * 24 * 365

# --- E-mail (SMTP transactionnel) ------------------------------------------
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_TIMEOUT = env_int("EMAIL_TIMEOUT", 10)  # noqa: F405

# --- Journalisation --------------------------------------------------------
LOGGING = build_logging(json_output=True, level=env("DJANGO_LOG_LEVEL", "INFO"))

# --- Supervision -----------------------------------------------------------
SENTRY_DSN = env("SENTRY_DSN", "")
if SENTRY_DSN:
    # Import tardif : sans DSN, Sentry n'est jamais chargé (et `sentry-sdk` reste optionnel en dev).
    import sentry_sdk

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=env("SENTRY_ENVIRONMENT", "production"),
        release=f"ui-hedge-fund@{APP_VERSION}",  # noqa: F405
        send_default_pii=False,
        traces_sample_rate=float(env("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
    )
