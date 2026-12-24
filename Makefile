# Interface web (Django) du suivi des paper funds — raccourcis de développement.
#   make install    crée .venv, installe les dépendances, compile le CSS
#   make dev        applique les migrations et lance le serveur sur :8001
#   make test       pytest (sqlite en mémoire, cache local)
#   make lint       ruff + `manage.py check` + `makemigrations --check`
#
# La base et Redis sont facultatifs en dev : sans `DATABASE_URL`/`REDIS_URL`, on tourne sur
# sqlite + cache mémoire. Pour Postgres/Redis : `docker compose -f compose.dev.yaml up -d`.

PY      ?= .venv/bin/python
PIP     ?= .venv/bin/pip
RUFF    ?= .venv/bin/ruff
PYTEST  ?= .venv/bin/python -m pytest
MANAGE  ?= $(PY) manage.py
PYTHON  ?= python3

TAILWIND        ?= .tools/tailwindcss
TAILWIND_BIN    ?= tailwindcss-macos-arm64
TAILWIND_RELEASE ?= latest
HTMX_VERSION    ?= 2.0.11
PORT            ?= 8001

.DEFAULT_GOAL := help

.PHONY: help venv install tools tailwind htmx css watch-css dev migrate migrations \
        superuser shell worker scheduler test test-cov lint fmt check collectstatic clean

help:  ## Affiche cette aide
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

venv: ## Crée le virtualenv local s'il n'existe pas
	@test -x $(PY) || $(PYTHON) -m venv .venv
	@$(PIP) install -q --upgrade pip

install: venv ## Environnement complet : dépendances (dev) + CSS compilé
	$(PIP) install -e ".[dev]"
	@test -x $(TAILWIND) || $(MAKE) tailwind
	$(MAKE) css
	@test -f static/vendor/htmx.min.js || $(MAKE) htmx

tools: tailwind htmx ## Récupère les outils épinglés (Tailwind CLI, htmx)

tailwind: ## Télécharge le binaire Tailwind CLI standalone (~84 Mo, non versionné)
	@mkdir -p .tools
	curl -sSL -o $(TAILWIND) "https://github.com/tailwindlabs/tailwindcss/releases/$(TAILWIND_RELEASE)/download/$(TAILWIND_BIN)"
	chmod +x $(TAILWIND)
	$(TAILWIND) --help | head -1

htmx: ## Télécharge htmx (version épinglée) dans static/vendor/
	@mkdir -p static/vendor
	curl -sSL -o static/vendor/htmx.min.js "https://unpkg.com/htmx.org@$(HTMX_VERSION)/dist/htmx.min.js"

css: ## Compile static/src/app.css → static/dist/app.css (minifié)
	$(TAILWIND) -i static/src/app.css -o static/dist/app.css --minify

watch-css: ## Recompile le CSS à chaque modification (à laisser tourner)
	$(TAILWIND) -i static/src/app.css -o static/dist/app.css --watch

dev: ## Serveur de développement sur :8001 (migrations appliquées d'abord)
	$(MANAGE) migrate --no-input
	$(MANAGE) runserver 0.0.0.0:$(PORT)

migrate: ## Applique les migrations
	$(MANAGE) migrate

migrations: ## Génère les migrations après un changement de modèle
	$(MANAGE) makemigrations

superuser: ## Crée un administrateur (e-mail + mot de passe)
	$(MANAGE) createsuperuser

shell: ## Shell Python avec Django chargé
	$(MANAGE) shell

worker: ## Worker RQ : consomme `default` (sync, verify) et `long` (tick, deploy) — PRD §6.6
	$(MANAGE) rqworker default long

scheduler: ## Planificateur RQ : sync planifiée des portefeuilles, toutes les 15 min — PRD §6.5
	$(MANAGE) rqcron config.cron

test: ## Lance la suite pytest
	$(PYTEST) $(ARGS)

test-cov: ## Suite pytest avec couverture (apps/ et config/)
	$(PYTEST) --cov --cov-report=term-missing:skip-covered --cov-report=html

lint: ## Ruff, vérifications Django, migrations manquantes
	$(RUFF) check .
	$(RUFF) format --check .
	$(MANAGE) check
	$(MANAGE) makemigrations --check --dry-run

fmt: ## Formate le code Python (ruff)
	$(RUFF) check --fix .
	$(RUFF) format .

check: lint ## Alias de `lint`

collectstatic: ## Compile les statiques pour la production (staticfiles/)
	DJANGO_SETTINGS_MODULE=config.settings.prod $(MANAGE) collectstatic --no-input

clean: ## Nettoie les caches (garde .venv et les outils)
	rm -rf .pytest_cache .ruff_cache htmlcov .coverage coverage.xml staticfiles
	find . -name '__pycache__' -type d -not -path './.venv/*' -prune -exec rm -rf {} +
