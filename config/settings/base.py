"""Settings communs à tous les environnements (voir `dev.py` et `prod.py`).

Tout ce qui change entre dev et prod est surchargé dans ces fichiers ; tout ce qui vient de
l'environnement passe par `config/env.py` (`.env` chargé automatiquement).
"""

from __future__ import annotations

import dj_database_url

from config.env import BASE_DIR, env, env_bool, env_int, env_list

APP_VERSION = "0.1.0"
BRAND_NAME = env("BRAND_NAME", "Portfolio")  # placeholder, cf. PRD Q7

SECRET_KEY = env("DJANGO_SECRET_KEY", "insecure-dev-key-change-me")
DEBUG = env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django_rq",
    # Applications du projet (une par domaine métier).
    "apps.core",
    "apps.accounts",
    "apps.portfolios",
    "apps.admin_ui",
    "apps.tournament",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.core.context_processors.branding",
            ],
        },
    },
]

# --- Base de données -------------------------------------------------------
# `DATABASE_URL` en prod (Postgres) ; en dev, sqlite si la variable est absente.
DATABASES = {
    "default": dj_database_url.parse(
        env("DATABASE_URL", f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
        conn_max_age=env_int("DB_CONN_MAX_AGE", 60),
    )
}

# --- Cache -----------------------------------------------------------------
# Redis en prod (`REDIS_URL`) ; mémoire locale sinon (dev/tests).
REDIS_URL = env("REDIS_URL")
if REDIS_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}}
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "hedge-fund-locmem",
        }
    }

# --- Authentification ------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Internationalisation --------------------------------------------------
LANGUAGE_CODE = "fr"
TIME_ZONE = env("DJANGO_TIME_ZONE", "Europe/Paris")
USE_I18N = True
USE_TZ = True
LOCALE_PATHS = [BASE_DIR / "locale"]

# --- Fichiers statiques ----------------------------------------------------
STATIC_URL = "static/"
# Dossiers servis, listés un par un : `static/src/` (l'entrée Tailwind, avec ses `@import`)
# ne doit jamais être collecté — le manifeste WhiteNoise lit les `url()` des CSS collectés.
STATICFILES_DIRS = [
    ("dist", BASE_DIR / "static" / "dist"),
    ("fonts", BASE_DIR / "static" / "fonts"),
    ("img", BASE_DIR / "static" / "img"),
    ("js", BASE_DIR / "static" / "js"),
    ("vendor", BASE_DIR / "static" / "vendor"),
]
STATIC_ROOT = BASE_DIR / "staticfiles"
# Surchargé en prod par le stockage WhiteNoise (manifest + compression).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# --- E-mail ----------------------------------------------------------------
EMAIL_HOST = env("EMAIL_HOST", "")
EMAIL_PORT = env_int("EMAIL_PORT", 587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "no-reply@example.com")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# --- API ai-hedge-fund (réseau interne, jamais appelée depuis le navigateur) -
HEDGE_FUND_API_URL = env("HEDGE_FUND_API_URL", "http://127.0.0.1:8000")
HEDGE_FUND_API_TOKEN = env("HEDGE_FUND_API_TOKEN", "")
HEDGE_FUND_API_WRITE = env_bool("HEDGE_FUND_API_WRITE", False)
HEDGE_FUND_API_TIMEOUT = env_int("HEDGE_FUND_API_TIMEOUT", 5)
HEDGE_FUND_API_JOB_TIMEOUT = env_int("HEDGE_FUND_API_JOB_TIMEOUT", 900)

# --- Files de jobs (django-rq, PRD §6.6) ------------------------------------
# `default` : lectures (sync, verify) — deux GET, quelques secondes.
# `long` : écritures lentes (tick, deploy — appels LLM), délai plafonné par
# `HEDGE_FUND_API_JOB_TIMEOUT` (900 s par défaut).
# Consommation : `python manage.py rqworker default long` (+ `manage.py rqcron
# config.cron` pour le planifié). Sans `REDIS_URL`, l'application démarre quand même :
# seule la mise en file échoue (le `Job` passe en `error`, jamais une 500).
RQ_QUEUES = {
    "default": {"URL": REDIS_URL or "redis://127.0.0.1:6379/0", "DEFAULT_TIMEOUT": 300},
    "long": {
        "URL": REDIS_URL or "redis://127.0.0.1:6379/0",
        "DEFAULT_TIMEOUT": HEDGE_FUND_API_JOB_TIMEOUT,
    },
}

# --- Planificateur (rq.cron via `manage.py rqcron config.cron`, PRD §6.5) ----
# Période de la synchronisation planifiée, en secondes : 15 min par défaut.
SCHEDULER_SYNC_INTERVAL = env_int("SCHEDULER_SYNC_INTERVAL", 15 * 60)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
