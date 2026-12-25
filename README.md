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
make worker           # facultatif : consomme la file des jobs (Redis requis, PRD §6.6)
make scheduler        # facultatif : planificateur, sync des portefeuilles toutes les 15 min
```

Sans Postgres ni Redis, rien d'autre n'est nécessaire : `DATABASE_URL` vide → `db.sqlite3`,
`REDIS_URL` vide → cache mémoire. Le bouton « Synchroniser maintenant » du back-office a,
lui, besoin de Redis (`make worker` dans un second terminal) : sans worker, le `Job` reste
`en file` et la carte « Synchro » le signale au bout d'une minute. La sync planifiée, elle,
demande les deux processus : `make scheduler` empile le lot toutes les 15 min, `make worker`
le joue (un seul `scheduler` à la fois — chacun tient son propre calendrier en mémoire).
Pour s'approcher de la prod :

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
| `make worker` | `rqworker default long` : le worker des jobs admin (PRD §6.6) |
| `make scheduler` | `rqcron config.cron` : le planificateur (`rq.cron`), sync des portefeuilles toutes les 15 min (PRD §6.5) |
| `make collectstatic` | statiques de production (`staticfiles/`, WhiteNoise) |
| `make clean` | caches, couverture, statiques collectées |

Le CSS compilé n'est **pas** versionné (`static/dist/` est ignoré) : `make css` est
nécessaire après modification des templates, de `static/src/app.css` ou des tokens —
sans lui, une classe nouvelle n'existe pas dans la feuille servie.

## Arborescence

```
config/            settings (base / dev / prod), env, logging, urls, cron (planificateur), wsgi, asgi
apps/core/         shell, /healthz, registre des devises (currencies.py), filtres de formatage (templatetags/ui.py)
apps/accounts/     User (e-mail = identifiant), ClientProfile, Invitation
apps/portfolios/   Portfolio, LedgerPoint, SyncRun, Job ; client API, sync, jobs (django-rq), scheduler, metrics, SVG et tableau de bord
apps/admin_ui/     back-office sur mesure /admin/… (S1)
apps/tournament/   espace tournoi /tournoi/… (S2)
templates/         base.html, layouts/{app,auth}.html, components/, pages/
static/src/        app.css (tokens Midnight + composants Tailwind 4)
static/dist/       app.css compilé par `make css` (généré, ignoré par git)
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
| `REDIS_URL` | vide (LocMemCache ; files rq sur `redis://127.0.0.1:6379/0`) | Redis en prod (cache + files `default`/`long`) |
| `HEDGE_FUND_API_URL` | `http://127.0.0.1:8000` | API ai-hedge-fund (réseau interne) |
| `HEDGE_FUND_API_TOKEN` | vide | jeton `Authorization: Bearer <token>` de l'API |
| `HEDGE_FUND_API_WRITE` | `false` | les routes d'écriture (`deploy`, `tick`, `halt`, `resume`) sont servies par l'API |
| `SCHEDULER_SYNC_INTERVAL` | `900` | période (s) de la sync planifiée, lue par `make scheduler` |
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
- ✅ comptes clients : invitation par e-mail (jeton haché, +72 h, page d'acceptation
  200/404/410), activation, désactivation (sessions révoquées, invitation en attente annulée),
  suppression (profil et invitations purgés, audit conservé) — `apps/accounts/`,
  `tests/test_invitations.py` ;
- ✅ back-office `/admin/…` : liste et fiche client, mapping des portefeuilles et affectation
  (un client = un portefeuille), journal d'audit filtrable et paginé — `apps/admin_ui/`,
  `tests/test_admin_ui.py` ;
- ✅ synchronisation : client httpx + pydantic de l'API (`apps/portfolios/api_client.py` :
  Bearer, erreurs typées, GET réessayés une fois) et `manage.py sync_portfolios`
  (`--portfolio`, `--verify`) — ledger incrémental `?since=`, écriture idempotente des
  `LedgerPoint`, `SyncRun` `ok`/`partial`/`error`, contrôle de la chaîne d'empreintes et
  du nombre de sessions — `apps/portfolios/sync.py`, `tests/test_api_client.py`,
  `tests/test_sync.py` ;
- ✅ tableau de bord client `/dashboard/` (lecture seule) : 6 cartes KPI (NAV, P&L total,
  P&L de la dernière session, drawdown, exposition brute/nette, liquidités) avec delta et
  sparkline, courbe NAV vs indice normalisée base 100 + sous-graphe drawdown, table des
  positions triable côté serveur (LONG/SHORT, poids, Δ séance, contribution), sélecteur de
  période `1M · 3M · 6M · YTD · 1A · Tout`, fraîcheur « synchronisé il y a … », états vides
  soignés ; fragments HTMX (`/dashboard/kpis/` rafraîchi toutes les 30 s, `…/equity/`,
  `…/positions/`) qui ne lisent que la base — `apps/portfolios/metrics.py` (calculs purs),
  `apps/portfolios/svg.py` (géométrie SVG rendue serveur), `apps/portfolios/views.py`,
  `tests/test_metrics.py`, `tests/test_dashboard.py` ;
- ✅ « Synchroniser maintenant » (bouton admin, PRD §5.1.3 / §6.5) : `POST
  /admin/portefeuilles/<slug>/synchroniser/` (jamais un GET) crée un `Job` en file
  `default`, l'audite (`job.sync.requested`) et revient sur la fiche ; le worker
  (`make worker`) exécute `apps.portfolios.jobs.run_sync` — la même `sync_portfolio` que
  le planifié, avec vérification de la chaîne — puis clôt le `Job` (`ok`/`error`,
  `result`, `finished_at`). La carte « Synchro » se re-rend toutes les 2 s via
  `/admin/jobs/<id>/` tant que le job tourne, signale l'absence de worker après 60 s et
  refuse d'empiler deux syncs sur le même portefeuille — `apps/portfolios/jobs.py`,
  `templates/admin_ui/jobs/`, réglages `RQ_QUEUES` dans `config/settings/base.py`,
  `tests/test_jobs.py` ;
- ✅ sync planifiée (PRD §6.5, déclencheur a) : `make scheduler` lance `manage.py rqcron
  config.cron` — le planificateur intégré à RQ (`rq.cron`, pas de paquet `rq-scheduler` à
  ajouter) empile `apps.portfolios.scheduler.sync_pending_portfolios` sur `default` toutes
  les `SCHEDULER_SYNC_INTERVAL` secondes (15 min) ; le worker synchronise les portefeuilles
  `is_active` + `auto_sync` avec `verify_chain=False`, ne laisse que des `SyncRun` (pas de
  `Job`, pas d'acteur, pas d'audit), saute un portefeuille qu'un job admin tient déjà et
  n'interrompt pas le lot sur un échec — `config/cron.py`, `apps/portfolios/scheduler.py`,
  `tests/test_scheduler.py` ;
- ✅ actions fonds tick / halte / reprise / « Vérifier le ledger » (PRD §5.1.3, S2) : quatre
  `POST` admin (`…/tick/`, `…/halte/`, `…/reprise/`, `…/verifier/`), même contrat que la
  synchro — un `Job` par clic, journalisé, **aucun appel API dans la vue**. Le tick part sur
  la file `long` puis synchronise la séance écrite (`409` = « aucune session due ») ; la
  halte exige une raison (≥ 3 caractères) portée par `Job.payload` ; reprise et halte
  recopient `halted`/`running` sur le portefeuille (badges `HALTED`/`RUNNING` lus en base) ;
  la vérification relit la chaîne d'empreintes en base, sans token. Garde-fous : une seule
  écriture à la fois par portefeuille, refus explicite quand `HEDGE_FUND_API_WRITE=0`, et
  `HedgeFundClient` ne rejoue jamais une écriture. Carte « Actions » avec polling HTMX 2 s
  et modale `<dialog>` de halte — `apps/portfolios/jobs.py`,
  `templates/admin_ui/jobs/_action_card.html`, `static/js/app.js` (modales),
  `tests/test_jobs.py`, `tests/test_api_client.py` ;
- ✅ vérification quotidienne de la chaîne d'empreintes (PRD §5.1.3, §9.7) : `make
  scheduler` enregistre un second job `rq.cron` (`0 6 * * *`) qui empile un `Job(verify)`
  par portefeuille actif — `apps/portfolios/scheduler.py::verify_all_ledgers`,
  `config/cron.py`, `tests/test_scheduler.py` ;
- ✅ déployer un fonds (PRD §5.1.3, F5) : `GET/POST /admin/portefeuilles/deployer/` — un
  formulaire (nom, mandate, univers de tickers) et un `Job(kind=deploy)` sur la file `long`,
  **sans portefeuille** : le worker déploie le mandate côté API (`POST /api/paper/funds`)
  puis mappe le fonds en `Portfolio` au verdict. La liste des mandates se lit **en base**
  (`Mandate`, snapshot de `GET /api/paper/mandates` relu par la synchro planifiée et par
  « Synchroniser maintenant ») : aucune vue n'appelle l'API ; les mandates illisibles
  restent listés avec leur raison, hors du select. Refus `404` mandate inconnu, `409` fonds
  déjà déployé, `422` nom ou univers refusé → `Job` en `error` et rien de créé ;
  `HEDGE_FUND_API_WRITE=0` refuse sans mettre en file ; un seul déploiement à la fois, suivi
  sur `/admin/portefeuilles/deployer/<job_id>/` (carte `_deploy_card.html`, polling 2 s, puis
  lien vers la fiche) — `apps/portfolios/jobs.py`, `apps/admin_ui/forms.py` (`DeployForm`),
  `templates/admin_ui/portfolios/deploy.html`, `tests/test_jobs.py`,
  `tests/test_api_client.py`, `tests/test_sync.py` ;
- à venir : mot de passe oublié, page mandates (liste, création, palette stratégies /
  analystes), couche graphique JS (Lightweight Charts / ECharts) et donut d'allocation.

**S2** — tournoi, 2FA, journal d'audit, exports ; **S3** — durcissement et mise en ligne.
