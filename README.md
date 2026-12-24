# ui_hedge_fund — interface web de suivi des paper funds

Interface Django (rendus serveur + htmx) posée au-dessus de l'API FastAPI `ai-hedge-fund`.
Elle synchronise les points de ledger des portefeuilles papier, calcule les métriques
(NAV, drawdown, exposition, attribution) et affiche l'espace tournoi. Le PRD complet vit
dans [`PRD.md`](PRD.md) ; ce README ne couvre que la mise en route.

> Simulateur éducatif — aucune recommandation d'investissement. Accès privé, sur invitation.

## Démarrage rapide

```bash
cd ui_hedge_fund
make install          # .venv + dépendances (dev) + Tailwind CLI + CSS compilé
cp .env.example .env  # facultatif : sans .env, on tourne sur sqlite + cache mémoire
make superuser        # un compte administrateur (e-mail + mot de passe)
make dev              # http://localhost:8001/
```

Sans Postgres ni Redis, rien d'autre n'est nécessaire : `DATABASE_URL` vide → `db.sqlite3`,
`REDIS_URL` vide → cache mémoire. Pour s'approcher de la prod :

```bash
docker compose -f compose.dev.yaml up -d       # Postgres 17 + Redis 7
DATABASE_URL=postgres://portfolio:portfolio@localhost:5432/portfolio \
  REDIS_URL=redis://localhost:6379/0 make dev
```

Prérequis : Python ≥ 3.12 (le `.venv` partagé du dépôt parent convient), `curl`, `unzip`.
`make tailwind` télécharge le binaire Tailwind CLI (~84 Mo, non versionné) dans `.tools/`.

## Commandes

| Commande | Effet |
| --- | --- |
| `make install` | venv, `pip install -e ".[dev]"`, Tailwind CLI, CSS, htmx |
| `make dev` | `migrate` puis `runserver 0.0.0.0:8001` |
| `make test` | pytest (sqlite en mémoire, cache local — voir `tests/conftest.py`) |
| `make test-cov` | pytest + couverture `apps/` et `config/` |
| `make lint` | `ruff check`, `ruff format --check`, `manage.py check`, `makemigrations --check` |
| `make css` / `make watch-css` | compile `static/src/app.css` → `static/dist/app.css` |
| `make collectstatic` | statiques de production (`staticfiles/`, WhiteNoise) |
| `make clean` | caches, couverture, statiques collectées |

Le CSS compilé est versionné : `make css` n'est nécessaire qu'après modification des
templates, de `static/src/app.css` ou des tokens.

## Arborescence

```
config/            settings (base / dev / prod), env, logging, urls, wsgi, asgi
apps/core/         shell, /healthz, registre des devises (currencies.py), filtres de formatage (templatetags/ui.py)
apps/accounts/     User (e-mail = identifiant), ClientProfile, Invitation
apps/portfolios/   Portfolio, LedgerPoint, SyncRun, Job ; client API et sync en S1
apps/admin_ui/     back-office sur mesure /admin/… (S1)
apps/tournament/   espace tournoi /tournoi/… (S2)
templates/         base.html, layouts/{app,auth}.html, components/, pages/
static/src/        app.css (tokens Midnight + composants Tailwind 4)
static/dist/       app.css compilé et versionné
static/fonts/      Inter 4.1 et JetBrains Mono 2.304 (woff2 variables, self-hostés)
static/vendor/     htmx 2.0.11 (épinglé)
tests/             pytest-django (smoke S0, filtres de format, modèles et contraintes)
```

## Réglages

Tout passe par l'environnement (`.env` chargé au démarrage, voir `config/env.py`).

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `DJANGO_SETTINGS_MODULE` | `config.settings.dev` (`manage.py`) | `config.settings.prod` en production |
| `DJANGO_SECRET_KEY` | clé de dev | **obligatoire** en prod |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` | **obligatoire** en prod |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | vide | **obligatoire** en prod (https://…) |
| `DATABASE_URL` | sqlite `db.sqlite3` | Postgres en prod |
| `REDIS_URL` | vide (LocMemCache) | Redis en prod |
| `HEDGE_FUND_API_URL` | `http://127.0.0.1:8000` | API ai-hedge-fund (réseau interne) |
| `HEDGE_FUND_API_TOKEN` | vide | jeton `Authorization: Bearer <token>` de l'API |
| `HEDGE_FUND_API_WRITE` | `false` | les routes d'écriture (`deploy`, `tick`, `halt`, `resume`) sont servies par l'API |
| `BRAND_NAME` | `Portfolio` | placeholder en attendant la marque (PRD Q7) |
| `SENTRY_DSN` | vide | supervision (prod) |

## Conventions

- **Locale** : `fr`, `Europe/Paris` ; montants en **USD** ou **EUR** selon la devise du
  portefeuille (`{{ nav|money:portfolio.base_currency }}` — sans argument : USD), pourcentages
  en fractions (`pct`, `delta`, `delta_dir` dans `apps/core/templatetags/ui.py`).
- **Devises** : registre unique `apps/core/currencies.py` — `USD` (`$`), `EUR` (`€`),
  2 décimales, symbole après le nombre et espace fine insécable ; `CURRENCY_CHOICES` est ce
  qu'attend `Portfolio.base_currency`. L'UI **ne convertit jamais** : les montants arrivent
  de l'API déjà dans la devise du fonds, un code inconnu retombe sur le dollar US.
- **Thème** : sombre par défaut (`data-theme="dark"` sur `<html>`), clair via `[data-theme="light"]` ;
  tokens Midnight dans `static/src/app.css`, bascule JS dans `static/js/theme.js`.
- **Ne jamais** appeler l'API ai-hedge-fund depuis le navigateur : tout passe par le serveur
  (`HEDGE_FUND_API_*`), et aucune route d'action n'est exposée sans POST + CSRF.
- **Code** : docstrings et libellés en français, identifiants en anglais, ruff (longueur 110).

## Décisions produit (2026-12-24)

- **Compartimentage maximal** : un serveur = une application = un client → une instance
  `compose` par client (base, `.env`, sauvegardes, domaine propres) ; pas de multi-tenant,
  pas de `Tenant` en base (PRD §9.0).
- **Devises** : USD et EUR (le portefeuille peut être américain, CAC 40, ou mixte) —
  affichage dans la devise du portefeuille, aucune conversion côté UI.
- **Domaine, hébergeur, SMTP** : pas encore choisis ; rien n'est bloqué. Dev sur sqlite +
  e-mail `console` ; les placeholders du `.env` tiennent lieu de configuration tant que
  ces choix ne sont pas faits (PRD §13, points ouverts).

## État des jalons

**S0 — fait** : settings par environnement, `User` e-mail, page de connexion, shell (sidebar +
topbar + thème), `/healthz`, design system (tokens, Inter/JetBrains Mono, htmx), registre des
devises (USD/EUR) et filtres de formatage, Makefile, compose de dev, tests de fumée.

**S1 — en cours** :

- ✅ modèles et migrations : `Portfolio` (`base_currency` USD/EUR), `LedgerPoint`
  (`UNIQUE(portfolio, session)`), `SyncRun`, `Job`, `ClientProfile`, `Invitation`
  (jeton haché, +72 h), `AuditLog` — enregistrés dans `/django-admin/` en attendant le
  back-office ; tests de contraintes dans `tests/test_*_models.py` ;
- à venir : client API (`apps/portfolios/api_client.py`), `manage.py sync_portfolios`,
  invitation et mot de passe oublié, tableau de bord (KPI, courbe, positions), back-office
  clients & portefeuilles (actions sync/tick/halt/resume en `Job`).

**S2** — tournoi, 2FA, journal d'audit, exports ; **S3** — durcissement et mise en ligne.
