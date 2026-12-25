# PRD — `ui_hedge_fund` · Application de suivi de portefeuilles

> **Statut** : proposition v1.0 (à valider) — décisions produit du 2026-12-24 intégrées (§13) · **Date** : 2026-12-24
> **Emplacement** : `/Users/olivier/pycharmproject/ai_hedge_fund/ui_hedge_fund`
> **Source de données** : API FastAPI existante `ai-hedge-fund/hedge_fund/api` — routes `/api/tournament/*` (lecture) et `/api/paper/*` (Bearer token, mode `--write`).

---

## 0. TL;DR — décisions structurantes

| Sujet | Décision retenue |
|---|---|
| Produit | Web app privée de suivi de portefeuilles « paper funds » + tournoi IA. Interface en **français**, montants en **USD** ou **EUR** selon la devise du portefeuille (`Portfolio.base_currency`). |
| Rôles | **Admin** (comptes clients, portefeuilles, actions d'écriture) · **Client** (lecture seule stricte, cloisonné à son portefeuille). |
| Back-end | Python 3.12 · **Django 5.2 LTS** · **PostgreSQL 17** · **Redis 7** · **django-rq** (file de jobs + scheduler). |
| Front-end | Templates Django + **HTMX 2** + **Alpine.js 3** + **Tailwind CSS 4** (CLI standalone) · charts **TradingView Lightweight Charts** (courbes) + **Apache ECharts** (donut, barres). |
| Données | Appels serveur→serveur `httpx` vers l'API FastAPI (le token Bearer ne quitte jamais le réseau Docker) + **2 routes `ledger` ajoutées côté API** pour l'historique NAV (nécessaire aux graphiques). |
| Design | Dark-first « **Midnight** », Inter + JetBrains Mono (chiffres tabulaires), accent émeraude/cyan, style **Linear × TradingView**. |
| Déploiement | **Une instance = un serveur = une app = un client** (§9.0). Par instance : VPS **Ubuntu 24.04**, **Docker Compose** — Caddy (TLS auto) · web (gunicorn) · worker (rq) · scheduler · db · redis · api (uvicorn, réseau interne uniquement). |
| Qualité | pytest + pytest-django + `respx` (mock API) · coverage ≥ 80 % · GitHub Actions · Sentry · backups `pg_dump` + rclone offsite. |

---

## 1. Contexte & problème

`ai-hedge-fund` produit des données riches et déjà structurées :

- **Fonds paper** (`/api/paper/*`) : nom, mandat déployé (stratégies, limites de risque, capital, benchmark), univers, cadence, NAV, cash, positions signées, marks, décisions (`DecisionRecord`), exécutions (`CycleRecord` avec `orders`/`fills`), kill-switch (`halted`), ledger **hash-chaîné** (`SessionRecord.hash` / `prev_hash`).
- **Tournoi** (`/api/tournament/*`) : sessions avant l'ouverture (bulletins) et après clôture (audits), 10 familles de traders, verdicts (`right`, `winner`, `pnl`), thèses, trades, journal, leaderboard.

Aujourd'hui, seule la CLI/TUI `aihf`, Swagger (`/docs`) ou `curl` donnent accès à ces données. Il n'existe **aucune interface** permettant :

1. de **créer des comptes clients** et de leur affecter un portefeuille (un seul par client) ;
2. d'offrir à un client une **vue lisible, esthétique et sécurisée** de son portefeuille (NAV, performance, allocation, positions, activité) ;
3. d'**piloter** les fonds (tick, halt, resume, déploiement) depuis un navigateur.

## 2. Objectifs & non-objectifs

### Objectifs (v1)

- **O1 — Comptes clients** : création par l'admin, invitation par e-mail, activation par le client, cloisonnement strict des données.
- **O2 — Dashboard client** : NAV, P&L (session / total), drawdown, courbe vs benchmark, allocation, positions, exposition, activité récente.
- **O3 — Back-office admin** : CRUD clients / portefeuilles / mandats, actions fonds (sync, tick, halt, resume, deploy), journal d'audit.
- **O4 — Tournoi** : sessions, détail ticker (bulletin vs audit, traders, thèses), trades, journal, leaderboard.
- **O5 — UX premium** : dense mais calme, dark-first + thème clair, micro-interactions, chargements squelettes, états vides/erreurs soignés, responsive mobile.
- **O6 — Production-ready** : HTTPS, sauvegardes, supervision, logs, CI/CD, aucun secret côté navigateur.

### Non-objectifs (v1)

- Pas de saisie manuelle de transactions réelles ni d'import broker.
- Pas de passage d'ordres réels (le système reste **paper/éducatif** — un disclaimer est affiché).
- Pas de SaaS multi-tenant : **une instance par client** — un serveur, une application, un client (compartimentage maximal, §9.0).
- Pas d'application mobile native (le web responsive + PWA est en v1.1).

## 3. Rôles & matrice de permissions

| Rôle | Description |
|---|---|
| **Admin** | Olivier (gestionnaire). Tous les droits, y compris actions d'écriture. |
| **Client** | Utilisateur final. **Lecture seule stricte** sur son portefeuille (+ tournoi si activé) : aucune écriture, aucun déclenchement. |
| Visiteur | Non authentifié : login, mot de passe oublié, acceptation d'invitation uniquement. |

| Capacité | Admin | Client |
|---|:---:|:---:|
| Voir un portefeuille | tous | le sien uniquement |
| Voir le tournoi | ✓ | ✓ (activable par client) |
| Créer / désactiver un client, renvoyer une invitation | ✓ | ✗ |
| Affecter / retirer un portefeuille à un client | ✓ | ✗ |
| Sync, Tick, Halt, Resume, Deploy | ✓ | ✗ |
| Rafraîchir / synchroniser (déclencher une sync) | ✓ | ✗ |
| Créer un mandate | ✓ | ✗ |
| Export CSV de ses données | ✓ | ✓ |
| Journal d'audit | ✓ | ✗ |

**Lecture seule, sans exception** : l'espace client n'expose que des `GET`. Aucun bouton
d'action (ni « Rafraîchir », ni « Synchroniser », ni « Tick ») n'y figure ; une requête non-`GET`
sur une route client est refusée (`405`) par construction — les vues client sont des `View` en
lecture seule, pas des `FormView`. Les décisions de mise à jour (sync, tick, halt, resume, deploy)
appartiennent à l'admin : le client voit la donnée **telle que le dernier sync l'a écrite**, avec
sa fraîcheur affichée (« synchronisé il y a 4 min »).


---

## 4. Parcours utilisateurs clés

| # | Parcours | Étapes |
|---|---|---|
| F1 | **Onboarder un client** | Admin → « Nouveau client » (email, nom, société) → invitation e-mail (lien signé, 72 h) → le client définit son mot de passe → dashboard vide avec état d'attente → l'admin affecte un fonds → le dashboard se remplit. |
| F2 | **Consultation quotidienne** | Login → dashboard (son portefeuille, unique) → courbe vs SPY → positions → activité du jour → détail d'une session. |
| F3 | **Halte d'urgence** | Admin voit le badge `HALTED` (ou une alerte) → modale « Halt » avec raison obligatoire → fonds halté → journalisé → « Resume » pour reprendre. |
| F4 | **Avancer un fonds** | Admin → « Tick » → job mis en file (spinner + polling) → succès (session ajoutée) ou refus `409` (rien à faire) affiché proprement. |
| F5 | **Déployer un fonds** | Admin → choisit un mandate (`/api/paper/mandates`) + univers (tickers) + nom → `POST /api/paper/funds` → fonds créé → affecté à un client. |
| F6 | **Explorer le tournoi** | Sessions → session (résumé, lignes par ticker, benchmarks) → ticker (bulletin avant l'ouverture vs audit après clôture, 10 traders, thèses) → trades (`only=gagnants`) → leaderboard. |
| F7 | **Mot de passe oublié** | Login → « Mot de passe oublié » → e-mail avec lien à usage unique (1 h) → nouveau mot de passe → déconnexion des autres sessions. |

---

## 5. Périmètre fonctionnel détaillé

Légende : **P0** = indispensable v1 (MVP) · **P1** = v1 si possible · **P2** = v1.1+.

### 5.1 Back-office Admin (`/admin/`)

> Le back-office est une **interface sur mesure** (pas le Django admin brut), servie par les mêmes templates/design system. Le Django admin reste accessible à `/django-admin/` pour les opérations de secours.

#### 5.1.1 Comptes clients — P0

- **Liste** : recherche (nom/email), filtres (invité, actif, désactivé), colonnes : nom, email, statut, portefeuille affecté (ou « non affecté »), dernière connexion.
- **Créer** : email (unique), prénom/nom, société (optionnel), note interne → envoie une invitation.
- **Détail** : informations, **son** portefeuille (affecter / retirer / remplacer), statut, actions : renvoyer l'invitation, annuler l'invitation, forcer un reset de mot de passe, désactiver / réactiver, supprimer (avec purge RGPD), historique d'audit du client.
- **Règles** : un client désactivé ne peut plus se connecter (sessions invalidées) ; son portefeuille reste visible par l'admin ; l'email est l'identifiant de connexion (`USERNAME_FIELD = "email"`).
- **Un client = un portefeuille** : `Portfolio.client` est un `OneToOneField` (contrainte unique en base). Affecter un portefeuille à un client qui en a déjà un est refusé par le formulaire (« ce client a déjà un portefeuille — le remplacer ? »), jamais par une erreur 500.
- **Critères d'acceptation** :
  - un client ne peut ouvrir **que** les URLs de son portefeuille (403 ou 404 sinon, testé) ;
  - l'invitation est à usage unique, expire après 72 h, token stocké haché ;
  - l'admin ne peut pas se désactiver lui-même.

#### 5.1.2 Portefeuilles (fonds) — P0

- **Liste** : fusion des fonds de l'API (`GET /api/paper/funds`) et des `Portfolio` Django : nom, client affecté (ou « non affecté »), NAV, dernière session, nb sessions, badges `HALTED`, `RUNNING`, fraîcheur de la sync (`last_synced_at`), écart éventuel.
- **Créer un mapping** : à partir d'un fonds existant de l'API, définir un nom d'affichage, une description, le client, `is_active`.
- **Actions** (voir 5.1.3) + « Synchroniser maintenant ».
- **Détail** : résumé API, mandate déployé (lecture : stratégies, risque, allocation, capital, benchmark, univers), dernier enregistrement (`latest`), décision en attente (`pending`), intégrité du ledger (chaîne de hashes vérifiée par le sync).
- **Critères** : l'admin voit en un coup d'œil les fonds de l'API non encore mappés (bandeau « 3 fonds non affectés »).

#### 5.1.3 Actions sur les fonds — P0/P1

| Action | Prio | Endpoint API | Comportement UI |
|---|:---:|---|---|
| **Synchroniser** | P0 | `GET /api/paper/funds` + `ledger` | job court, toast de résultat, `SyncRun` journalisé |
| **Tick** | P0 | `POST /api/paper/funds/{name}/tick` | **job asynchrone** (file `long`), page/panneau « job » avec spinner + polling HTMX 2 s ; `409` = message neutre « aucune session due » |
| **Halt** | P0 | `POST …/halt` `{reason}` | modale, raison ≥ 3 caractères, badge `HALTED` immédiat |
| **Resume** | P0 | `POST …/resume` | confirmation, badge retiré |
| **Deploy** | P1 | `POST /api/paper/funds` `{name, mandate, universe}` | formulaire : nom (slug), mandate (select), univers (tags tickers), aperçu du mandate ; refus `409`/`422` affichés |
| **Vérifier le ledger** | P1 | (calcul local) | badge « chaîne vérifiée » / « rupture détectée » |

Chaque action est **confirmée**, **journalisée** (`AuditLog`) et **exécutée par un compte de service** (le token vit dans l'environnement du worker, jamais dans le navigateur).

- **État : ✅ Synchroniser (S1), Tick / Halte / Reprise / Vérifier le ledger (S2), Deploy (F5)** — `POST /admin/portefeuilles/<slug>/synchroniser/` (`http_method_names = ["post"]`, 405 sur GET, 403 pour un client) crée un `Job(kind=sync, status=queued, requested_by=admin)`, l'empile sur `default`, journalise `job.sync.requested` (cible = le job) puis redirige sur la fiche. **Aucun appel API dans la requête** : `apps/portfolios/jobs.py::run_sync` (worker) construit le client, appelle `sync_portfolio(..., verify_chain=True)` et clôt le `Job` (`ok`/`error`, `message`, `result = {sync_run, sync_status, points_added}`, `finished_at`). Garde-fou : un portefeuille dont la sync est `queued`/`running` n'en reçoit pas une seconde (message, pas de doublon). File injoignable (Redis muet) → `Job` en `error` avec la raison, jamais une 500. Suivi : `/admin/jobs/<id>/` re-rend la carte « Synchro » (`templates/admin_ui/jobs/_sync_card.html`), `hx-get` toutes les 2 s tant que le job n'est pas fini, puis s'arrête de lui-même ; au-delà de 60 s en `queued`, la carte dit qu'aucun worker ne consomme la file. `tests/test_jobs.py` (18 tests).
- **État : ✅ Tick, Halte, Reprise, Vérifier le ledger (S2)** — quatre nouveaux POST admin, même contrat que S1 (405 sur GET, 403 pour un client, un `Job` par clic, journalisé, **aucun appel API dans la vue**) : `…/tick/` (file `long`, timeout `HEDGE_FUND_API_JOB_TIMEOUT`), `…/halte/` (`HaltForm` : raison ≥ 3 caractères, espaces repliés, portée par `Job.payload` et par l'audit `job.halt.requested`), `…/reprise/`, `…/verifier/` (calcul local : `api_needed=False`, donc aucun token requis). Garde-fous : `HEDGE_FUND_API_WRITE=0` → refus explicite sans mise en file, et le worker re-vérifie (`Job` en `error`, message `WRITE_DISABLED`) ; **une seule écriture à la fois par portefeuille** (`jobs.active_write` sur tick/halte/reprise/deploy), une seule vérification en file. Workers (`apps/portfolios/jobs.py`) : `run_tick` (tick puis sync immédiate ; `409` → `Job` `ok` « Aucune session due : rien à faire » avec le refus en `result` ; sync ratée après une séance écrite → `error` qui dit les deux moitiés), `run_halt` / `run_resume` (miroir `Portfolio.api_halted` / `api_running` par `sync.store_fund_state`, `409` → `ok` neutre), `run_verify` (`sync.chain_break` sur tout le ledger ; rupture → `Job` `error` nommant la session fautive, `result = {points, chain_ok, break}`). `HedgeFundClient.tick` / `halt_fund` / `resume_fund` passent par `_post` : **une écriture n'est jamais rejouée** (ni sur panne réseau, ni sur 5xx). UI : carte « Actions » (`templates/admin_ui/jobs/_action_card.html`, `hx-get` toutes les 2 s comme la carte « Synchro » via `/admin/jobs/<id>/`), badges `HALTED` / `RUNNING` lus en base (jamais d'appel API au rendu), badge « chaîne vérifiée » / « rupture détectée », modale `<dialog>` de halte (raison obligatoire). Planification : `apps/portfolios/scheduler.py::verify_all_ledgers` empile un `Job(verify, requested_by=None)` par portefeuille actif, chaque jour à 06:00 (`config/cron.py`, `VERIFY_CRON_JOB_NAME = "verify_ledgers"`). `tests/test_jobs.py`, `tests/test_scheduler.py`, `tests/test_api_client.py`.
- **État : ✅ Deploy (F5)** — `GET/POST /admin/portefeuilles/deployer/` : `DeployForm` (nom, `mandate` en select, univers de tickers séparés par des virgules, mis en majuscules et dédoublonnés comme `normalize_universe`) ; le nom reste dans ce que l'API et les routes admin acceptent (lettres, chiffres, `-`, `_`) et ne doit pas déjà être mappé. **La liste des mandates se lit en base** : la table `Mandate` (`name`, `path`, `spec` JSON, `error`, `synced_at`) est le snapshot de `GET /api/paper/mandates`, relu par le lot de synchro planifiée (une fois par lot, même sans portefeuille à synchroniser) et par le job « Synchroniser maintenant » (`sync.refresh_mandates`) ; un mandate illisible reste listé avec sa raison, hors du select. Le POST refuse si `HEDGE_FUND_API_WRITE=0`, n'empile qu'un `Job(kind=deploy)` à la fois (`jobs.active_deploy`, `Job.portfolio` NULL — le portefeuille naît au verdict), journalise `job.deploy.requested` (nom, mandate, univers) et renvoie sur `/admin/portefeuilles/deployer/<job_id>/` (`DeployStatusView`, carte `templates/admin_ui/jobs/_deploy_card.html`, `hx-get` toutes les 2 s via `/admin/jobs/<id>/`). Worker `run_deploy` (file `long`, `HEDGE_FUND_API_JOB_TIMEOUT`) : `HedgeFundClient.deploy_fund(name, mandate, universe)` par `_post` (jamais rejoué) ; `404` mandate inconnu, `409` fonds déjà déployé, `422` refus du schéma → `Job` en `error` avec le message de l'API et **aucun `Portfolio` créé** ; au succès, mapping `Portfolio` (créé ou réutilisé), `store_fund_state`, `Job.portfolio` rattaché, `result = {name, mandate, universe, portfolio, created}` et lien vers la fiche. `tests/test_jobs.py`, `tests/test_api_client.py`, `tests/test_sync.py`.

#### 5.1.4 Mandates & palette — P1

- **Liste des mandates** (`GET /api/paper/mandates`) : nom, chemin, valide/erreur (message), aperçu YAML repliable.
- **Créer un mandate** (`POST /api/paper/mandates`) : formulaire structuré (nom, stratégies avec poids — issues de `GET /api/paper/strategies`, limite de risque, allocation, capital, rebalance, benchmark) ; validation Django puis envoi du JSON ; jamais d'écrasement (409).
- **Référentiel** : stratégies (`/strategies`) et analystes (`/analysts`) en lecture (tableau : approche, horizon, LLM oui/non).
- **État : partiel** — le **snapshot des mandates** est en place (table `Mandate`, `sync.refresh_mandates`, `HedgeFundClient.list_mandates`, cf. §5.1.3) : le formulaire de déploiement le lit en base. Restent la page « Mandates » (liste, erreurs, aperçu YAML), la création de mandate (`POST /api/paper/mandates`) et le référentiel stratégies / analystes.

#### 5.1.5 Journal d'audit — P1

- Table filtrable : date, acteur, action, cible, IP, détail (JSON repliable). Export CSV.

---

### 5.2 Espace client

> **Lecture seule.** Tout l'espace client est en `GET` : pas de formulaire, pas de bouton d'action.
> Rafraîchir / synchroniser / ticker se décide côté admin (§5.1.3) ; le client affiche la donnée
> du dernier sync et sa fraîcheur.

#### 5.2.1 Dashboard — `/` (ou `/dashboard`) — P0

**En-tête de page**
- Nom du portefeuille (un client = un portefeuille : pas de sélecteur) ;
- « Dernière session : 2026-12-23 · synchronisé il y a 4 min » — **sans bouton Refresh** : la
  fraîcheur est affichée, pas déclenchée. Les fragments KPI se rafraîchissent seuls (`hx-get`
  + `hx-trigger="every 30s"`) et ne lisent que la base : aucune requête n'est envoyée à l'API
  depuis une vue client ;
- Sélecteur de période : `1M · 3M · 6M · YTD · 1A · Tout` (défaut : `Tout`).

**Bloc KPI** (4 à 6 cartes, chacune avec valeur, delta et sparkline) :

| KPI | Calcul |
|---|---|
| **NAV** | dernier `nav` du ledger |
| **P&L total** | `nav / capital - 1` (jour + %) |
| **P&L dernière session** | `nav(t) - nav(t-1)` ($ et %) |
| **Drawdown courant** | `nav / max(nav) - 1` |
| **Exposition brute / nette** | `Σ|shares × mark| / nav` · `Σ(shares × mark) / nav` |
| **Cash** | `cash / nav` |

**Courbe principale** — *Equity curve vs benchmark*
- Lightweight Charts : série `area` pour la NAV normalisée base 100 au premier point de la période ; série `line` pour le benchmark (`benchmark_close` normalisé de la même façon) ; légende croisée (date, NAV, benchmark, perf %).
- Sous-graphe synchronisé : **drawdown** (aire rouge, axe %).
- Si < 2 points : état vide « Pas encore assez d'historique — les points apparaissent après chaque session clôturée » (l'admin avance le fonds ; le client ne déclenche rien).

**Répartition** — donut ECharts : poids par position (`shares × mark / nav`) + tranche « Cash » ; légende cliquable ; valeurs en %.

**Table des positions**

| Colonne | Source |
|---|---|
| Ticker (+ badge `LONG`/`SHORT`) | `positions`, signe des parts |
| Parts | `positions[t]` |
| Mark | `marks[t]` |
| Valeur | `shares × mark` |
| Poids | `valeur / nav` (barre inline + cible `pending[t]` en repère) |
| Δ session | `(marks[t] - marks_prev[t]) / marks_prev[t]` |
| Contribution | `poids × Δ session` |

Tri serveur (colonnes) ; les positions nulles ne sont pas affichées ; état vide propre.

**Décision en attente** : poids cibles (`pending`) en barres horizontales + date de session prévue.

**Dernière activité** : derniers `fills` du `executed` le plus récent (ticker, side, quantité, prix, notionnel), lien vers l'historique complet.

**Bandeau risque** : jauges drawdown vs `max_drawdown_pct` / `halve_drawdown_pct` du mandate ; badge `HALTED` + raison si le kill-switch est actif.

**Critères d'acceptation**
- TTFB HTML < 400 ms avec cache chaud ; LCP < 1,5 s ; page fonctionnelle avec 0 point de ledger (état vide) ;
- si l'API est indisponible : bandeau « données en cache du … » + dégradation gracieuse (pas de 500).

**État : ✅ livré (S1)** — `apps/portfolios/metrics.py` (calculs purs : période, rendements, drawdown, exposition, lignes de positions, tri), `apps/portfolios/svg.py` + `apps/portfolios/templatetags/charts.py` (courbe, aire, drawdown et sparklines en **SVG rendu serveur** — aucun CDN, aucune JS ; les séries partent aussi dans `<script type="application/json" id="chart-equity">` pour la couche Lightweight Charts / ECharts à venir), `apps/portfolios/views.py` + `urls.py` (`/dashboard/`, fragments `/dashboard/kpis/`, `/dashboard/equity/`, `/dashboard/positions/`), gabarits `templates/pages/dashboard/…` et `components/kpi_card.html` ; `/` redirige sur `/dashboard/`. Tests : `tests/test_metrics.py`, `tests/test_dashboard.py`. Écarts assumés : le capital du mandat n'étant pas stocké, « P&L total » part du premier point du ledger ; la répartition (donut ECharts), la décision en attente (`pending`), la dernière activité (`fills`) et le bandeau risque (seuils du mandate) attendent leurs champs côté API/modèle.

#### 5.2.2 Détail & historique du portefeuille — `/portfolios/<name>/` — P0

- Onglets (Alpine + `?tab=`) : **Vue d'ensemble** (courbes + KPI), **Sessions** (table : session, NAV, Δ, cash, nb positions, rebalance oui/non, lien vers le détail de session), **Activité** (tous les fills, filtres ticker/côté), **Mandat** (stratégies, risque, allocation, benchmark, univers, capital, hash du mandate).
- Détail d'une session : `SessionRecord` complet lisible (NAV, cash, positions, marks, décision exécutée, décision prise, hash/prev_hash, `code_version`, `llm_model`).
- P1 : performance calendaire (mois par mois), courbe de NAV par session avec marqueurs de rebalance.

#### 5.2.3 Tournoi — `/tournament/…` — P1

| Écran | Route | Contenu |
|---|---|---|
| Sessions | `/tournament/` | liste (session, settled, tickers, `frozen_at`) |
| Session | `/tournament/sessions/<date>/` | résumé (7 compteurs + `pnl_total`), lignes par ticker + benchmarks (`do_nothing`, `hold_open_to_close`), page CLI repliable |
| Ticker | `/tournament/sessions/<date>/<ticker>/` | bulletin avant ouverture vs audit après clôture ; tableau des 10 traders (status, armed, right, winner, pnl, thèse dépliable) ; gestion du `409` = « session non réglée » (état dédié) |
| Trades | `/tournament/sessions/<date>/trades/?only=` | onglets `all · justes · gagnants`, total P&L, thèses |
| Journal | `/tournament/journal/?session=&ticker=&trader=` | table filtrable |
| Leaderboard | `/tournament/leaderboard/` | classement des familles (sessions, traded, right, winners, total, streak) |

#### 5.2.4 Paramètres — `/settings/` — P1

- Profil (nom, email en lecture, mot de passe), 2FA TOTP (QR + codes de secours), thème (`dark` / `light` / `auto`), langue (FR v1).

### 5.3 Utilitaires transverses

- **Export CSV** (P1) : positions, sessions, trades, journal d'audit — en-têtes RFC 4180, nom de fichier horodaté.
- **Relevé PDF** (P2) : synthèse mensuelle du portefeuille (WeasyPrint).
- **Command palette** `Ctrl/⌘+K` (P2) : navigation + actions admin.
- **Pages d'erreur** 403/404/500/503 soignées ; page « API indisponible » avec dernière synchro.
- **Bandeau d'information** : « Outil éducatif — pas un conseil en investissement » (footer + login).

---

## 6. Architecture technique

### 6.1 Vue d'ensemble

```
                         Internet (443)
                              │
                        ┌─────▼─────┐
                        │   Caddy   │  TLS auto (Let's Encrypt), HSTS
                        └─────┬─────┘  réseau « edge »
                              │ proxy → web:8000
              ┌───────────────▼────────────────┐
              │  web  (gunicorn, Django 5.2)   │
              │  templates + HTMX + Alpine     │
              └───┬───────────┬────────────┬───┘
     réseau interne   │           │            │
       ┌──────────────▼──┐  ┌─────▼─────┐  ┌───▼──────────────┐
       │  PostgreSQL 17  │  │  Redis 7  │  │  worker + sched. │
       │  (comptes,      │  │  cache +  │  │  django-rq       │
       │   snapshots,    │  │  files    │  │  (sync, tick…)   │
       │   audit)        │  └───────────┘  └───┬──────────────┘
       └─────────────────┘                     │ httpx + Bearer token
                                     ┌─────────▼──────────┐
                                     │  api  (uvicorn)    │  réseau interne uniquement
                                     │  hedge_fund.api    │  volumes : ~/.hedge-fund, research/tournament
                                     └────────────────────┘
```

- L'**API FastAPI n'est jamais exposée publiquement** : seul Caddy écoute sur Internet.
- Le **token Bearer** (`HEDGE_FUND_API_TOKEN`) n'existe que dans l'environnement `web`/`worker` ; le navigateur ne le voit jamais (pas de CORS, pas de token côté JS).
- Le navigateur ne parle qu'à Django (HTML/HTMX) ; les graphiques sont initialisés avec des données JSON **rendues par le serveur** (pas de fetch client supplémentaire en v1).

### 6.2 Client API Django (`apps/portfolios/api_client.py`)

- `httpx.Client(base_url=settings.HEDGE_FUND_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=...)` ; réutilisé par requête (pas de global mutable), instrumentation Sentry.
- Timeouts : lecture `5 s` (connect `2 s`) ; **tick/deploy** : gérés par le worker avec `timeout=900 s`.
- Réessais : GET uniquement, 2 essais (backoff 200 ms) sur erreur réseau/5xx ; aucune reprise automatique sur POST.
- **Mapping d'erreurs** typé : `ApiUnavailable`, `ApiUnauthorized (401)`, `ApiNotFound (404)`, `ApiConflict (409)`, `ApiValidation (422, detail)` — converti en messages UX (voir §5.1.3) et en codes HTTP Django (503/404/409/422).
- Modèles (pydantic v2) miroir des schémas FastAPI : `FundSummary`, `FundDetail`, `MandateEntry`, `StrategyEntry`, `AnalystEntry`, `SessionInfo`, `SessionDetail`, `TickerView`, `Trade`, `JournalRow`, `LeaderEntry`, `LedgerPoint`, `LedgerResponse`, `LedgerSessionView`.

**État : ✅ lectures et écritures en place (S1, S2, deploy)** — `apps/portfolios/api_client.py` : `HedgeFundClient` (Bearer, timeout lecture / connect 2 s, GET réessayés une fois, `ApiUnavailable`/`ApiUnauthorized`/`ApiNotFound`/`ApiConflict`/`ApiValidation`), `health()`, `list_funds()`, `get_fund()`, `get_ledger(since=)` ; schémas `FundSummary`, `FundsResponse`, `FundDetail`, `LedgerPoint`, `LedgerResponse` (`extra="ignore"` : l'API peut élargir son contrat). Les écritures (`tick`, `halt_fund`, `resume_fund`, `deploy_fund`) et la lecture des mandates (`list_mandates`, schémas `MandateEntry` / `MandatesResponse`) sont livrées avec les jobs admin ; toutes passent par `_post`, jamais rejoué. Restent la création de mandate (`POST /api/paper/mandates`), la palette (`/strategies`, `/analysts`) et le tournoi. `tests/test_api_client.py` (`respx`).

| Endpoint API | Méthode client | Utilisé par |
|---|---|---|
| `GET /health` | `health()` | page statut admin, `/healthz` |
| `GET /api/paper/funds` | `list_funds()` | liste admin, sync |
| `GET /api/paper/funds/{name}` | `get_fund(name)` | détail admin, sync |
| `GET /api/paper/funds/{name}/ledger?since=` | `get_ledger(name, since=None)` | sync, courbes |
| `GET /api/paper/funds/{name}/ledger/{session}` | `get_ledger_record(name, session)` | détail session, fills |
| `POST /api/paper/funds` | `deploy_fund(...)` | admin (job) |
| `POST /api/paper/funds/{name}/tick` | `tick_fund(name, session=None, again=False)` | admin (job) |
| `POST /api/paper/funds/{name}/halt` | `halt_fund(name, reason)` | admin |
| `POST /api/paper/funds/{name}/resume` | `resume_fund(name)` | admin |
| `GET/POST /api/paper/mandates` | `list_mandates()`, `save_mandate(spec)` | admin |
| `GET /api/paper/strategies` · `/analysts` | `list_strategies()`, `list_analysts()` | admin mandates |
| `GET /api/tournament/…` (sessions, détail, ticker, trades, journal, leaderboard) | `sessions()`, `session(d)`, `ticker(d,t)`, `trades(...)`, `journal(...)`, `leaderboard()` | espace tournoi |

**Cache** : Redis via `django.core.cache` — TTL courts : `funds` 30 s, `ledger` 5 min (invalidé par la sync), tournoi 60 s, `strategies/analysts` 1 h. Les vues lisent **d'abord la base Django** (snapshots) ; l'API n'est appelée que par la sync et les actions.

### 6.3 Ajout au contrat FastAPI (côté `ai-hedge-fund`) — livrable annexe

L'API expose aujourd'hui le **dernier** `SessionRecord` seulement (`funds/{name}` → `latest`). Pour les courbes, ajouter 2 routes GET derrière le même `require_token` (le routeur `paper` l'applique déjà) :

```python
# hedge_fund/api/schemas.py
class LedgerPoint(Envelope):
    session: str
    nav: float
    cash: float
    benchmark: str
    benchmark_close: float
    rebalance: bool
    positions: dict[str, int] = Field(default_factory=dict)
    marks: dict[str, float] = Field(default_factory=dict)
    prev_hash: str | None = None
    hash: str = ""


class LedgerResponse(Envelope):
    name: str
    count: int
    points: list[LedgerPoint]


class LedgerSessionView(Envelope):
    name: str
    session: str
    record: dict[str, Any]  # SessionRecord complet (executed, decision, …)
```

```python
# hedge_fund/api/routers/paper.py
@router.get("/funds/{name}/ledger", response_model=LedgerResponse)
def ledger(name: str, since: str | None = None, store: PaperStore = Depends(get_paper)) -> LedgerResponse:
    """Every recorded session of the fund, oldest first — the curve the UI draws."""
    try:
        points = store.ledger(name, since=since)
    except (Missing, Conflict, ValueError) as exc:
        raise _http(exc) from exc
    return LedgerResponse(name=name, count=len(points), points=[LedgerPoint(**p) for p in points])


@router.get("/funds/{name}/ledger/{session}", response_model=LedgerSessionView)
def ledger_session(name: str, session: str, store: PaperStore = Depends(get_paper)) -> LedgerSessionView:
    """One recorded session whole: the book, the decision, the fills."""
    try:
        return LedgerSessionView(name=name, session=session, record=store.record(name, session))
    except (Missing, Conflict, ValueError) as exc:
        raise _http(exc) from exc
```

**État : ✅ implémenté** (dans `ai-hedge-fund`, `hedge_fund/api/`) — `paper.py` (`PaperStore.ledger` / `PaperStore.record`, `_point`, `LEDGER_POINT_FIELDS`), `schemas.py` (`LedgerPoint`, `LedgerResponse`, `LedgerSessionView`), `routers/paper.py` (les 2 routes), `README.md` (table des routes + exemples curl), `test_paper_api.py` (8 tests).

- `PaperStore.ledger(name, since=None)` → `Ledger(directory(name)).records(since=since)` (déjà existant dans `hedge_fund/paper/ledger.py`), chaque `SessionRecord` projeté sur `LEDGER_POINT_FIELDS` via `record.model_dump(mode="json", include=set(...))`. `since` est **inclusif** (`records()` compare les chaînes de session : `YYYY-MM-DD` pour un fonds daily, `YYYY-MM-DDTHH:MM:SS` pour un fonds minute — l'ordre lexicographique est l'ordre chronologique).
- `PaperStore.record(name, session)` → vérifie `session in Ledger(directory).sessions()` (jamais de chemin construit depuis l'entrée → pas de traversée) puis `ledger.read(session).model_dump(mode="json")` ; session inconnue → `Missing` → `404`.
- Les enregistrements `ledger/superseded/` (sessions refaites par `again`) sont **hors chaîne** : `sessions()` ne les liste pas, donc les points ne les contiennent jamais.
- Tests (8, dans `hedge_fund/api/test_paper_api.py`, section « the ledger: the history a curve is drawn from ») : chaîne vide, ordre chronologique + `prev_hash`/`hash` chaînés, filtre `since` (inclusif) + `since` au-delà du dernier point, session entière (`executed`, `decision`, `universe`…), barres d'un fonds minute, session inconnue / fonds inconnu → `404`, `401` sans token ou mauvais token. `test_write_mode_leaves_the_tournament_where_it_was` vérifie aussi que les 2 chemins sont dans `/openapi.json`.
- **Repli** si l'on ne veut pas toucher `ai-hedge-fund` : Django lit `~/.hedge-fund/paper/<name>/ledger/*.json` via un volume partagé (lecture seule). Moins propre (couplage au format de fichiers) — **à éviter**, retenu seulement comme plan B.

### 6.4 Modèle de données Django

```
accounts.User(AbstractUser)            email unique = USERNAME_FIELD, role ∈ {admin, client},
                                       two_factor_enabled, last_login_ip
accounts.ClientProfile(OneToOne User)  full_name, company, phone, notes, locale, timezone,
                                       invited_at, activated_at
accounts.Invitation                    email, user(→User, null), token_hash, created_by(→User),
                                       created_at, expires_at(→+72h), accepted_at
accounts.EmailChangeRequest (P2)       nouveau mot de passe oublié : token_hash, expires_at

portfolios.Portfolio                   name (Slug unique = nom du fonds API), display_name,
                                       description, client(OneToOneField →User, null,
                                       related_name="portfolio") — 1 client = 1 portefeuille,
                                       is_active, base_currency ∈ {USD, EUR} (défaut USD,
                                       choices=CURRENCY_CHOICES de apps/core/currencies.py),
                                       auto_sync, show_tournament,
                                       created_at, updated_at, last_synced_at
portfolios.LedgerPoint                 portfolio(→Portfolio), session (CharField indexé),
                                       nav, cash, benchmark, benchmark_close, rebalance,
                                       positions JSON, marks JSON, prev_hash, hash,
                                       ingested_at
                                       UNIQUE(portfolio, session) ; INDEX(portfolio, session)
portfolios.SyncRun                     portfolio, started_at, finished_at,
                                       status ∈ {ok, error, partial}, points_added, error
portfolios.Job                         kind ∈ {sync, tick, halt, resume, deploy, verify}, portfolio(null),
                                       requested_by(→User, null), status ∈ {queued, running, ok, error},
                                       payload JSON, message, result JSON, created_at, started_at,
                                       finished_at, rq_job_id
portfolios.Mandate                     name(unique), path, spec JSON (null = illisible), error, synced_at
portfolios.SessionTrade (P1)           portfolio, session, ticker, side, quantity, price, notional
                                       (dérivé des `executed.fills`, pour l'onglet Activité)

core.AuditLog                          actor(→User, null), action, target_type, target_id,
                                       detail JSON, ip, created_at
```

Notes :
- **1 client = 1 portefeuille** : `Portfolio.client` est un `OneToOneField(User, null=True, related_name="portfolio")` → contrainte `UNIQUE` en base, un client ne peut être lié qu'à un seul `Portfolio` (`user.portfolio` est une instance, pas une liste). Un `Portfolio` peut rester **non affecté** (`client=None`, visible seulement par l'admin dans `/admin/portfolios/unmapped/`). Réaffecter = changer le `client` du `Portfolio` (l'ancien client perd l'accès au prochain rendu). Les requêtes d'accès se lisent donc sans jointure multiple : `Portfolio.objects.get(client=request.user)`.
- Les `session` du ledger sont des chaînes triables ISO : `YYYY-MM-DD` (fonds daily) ou `YYYY-MM-DDTHH:MM:SS` (fonds minute) — on stocke la chaîne pour l'ordre, on parse la date pour les axes de graphiques (fuseau `America/New_York`).
- Montants en `Decimal` (18,4) ou `float` cohérent avec l'API ; `positions`/`marks` en `JSONField`.
- **Devise** : `base_currency` est la devise du fonds telle que l'API la tient (USD pour un univers américain, EUR pour un CAC 40, USD si l'univers est mixte et que la conversion est faite côté API — question laissée à `ai-hedge-fund`). L'UI **ne convertit jamais un montant** : elle formatte dans la devise du portefeuille (`money:portfolio.base_currency`, registre `apps/core/currencies.py` — USD `$`, EUR `€`, 2 décimales, locale fr-FR). Un fonds sans devise connue retombe sur le dollar US.
- Suppression d'un `Portfolio` : `PROTECT` sur `LedgerPoint`, suppression en cascade uniquement via action admin explicite (archivage `is_active=False` par défaut).

**État : ✅ modèles et migrations en place (S1)** — `apps/portfolios/models.py` (`Portfolio`, `LedgerPoint`, `SyncRun`, `Job`), `apps/accounts/models.py` (`ClientProfile`, `Invitation`, `hash_token`), `apps/core/models.py` (`AuditLog`) ; migrations `portfolios/0001`, `accounts/0002`, `core/0001` ; enregistrement de secours dans `/django-admin/` ; 40 tests de modèles et de contraintes (`tests/test_portfolios_models.py`, `tests/test_accounts_models.py`, `tests/test_core_models.py`).

- **Types** : les champs de `LedgerPoint` suivent le schéma API (`nav`/`cash`/`benchmark_close` en `Decimal(18,4)`, `rebalance` booléen, `positions` = {ticker: titres}, `marks` = {ticker: cours}) ; `prev_hash` est `NULL` pour le premier point (le schéma expose `str | None`), `hash`/`prev_hash` font 64 caractères (sha256, `SessionRecord.compute_hash` côté moteur).
- **Suppressions** : `Portfolio.client` → `SET_NULL` (le portefeuille survit à son client, non affecté) ; `Invitation.created_by`, `Job.requested_by`, `Job.portfolio`, `AuditLog.actor` → `SET_NULL` (la trace reste) ; `LedgerPoint.portfolio` → `PROTECT` ; `SyncRun.portfolio` et `ClientProfile.user` → `CASCADE`.
- **Index** : la contrainte `UNIQUE(portfolio, session)` (`ledgerpoint_unique_portfolio_session`) porte l'index du même nom — c'est lui qui sert les lectures ordonnées par session (courbe, `since=`). `AuditLog` est indexé sur `(target_type, target_id)` et `action`.

### 6.5 Synchronisation (commande `manage.py sync_portfolios`)

```
pour chaque Portfolio actif (auto_sync=True) :
  1. GET /api/paper/funds/{name}          → maj métadonnées (nav, halted, running, sessions…)
  2. GET /api/paper/funds/{name}/ledger?since=<dernier point connu>
  3. bulk_create / update_or_create des LedgerPoint (idempotent, ordre chronologique)
  4. vérification optionnelle de la chaîne hash (prev_hash == hash précédent)
  5. SyncRun(status, points_added) + Portfolio.last_synced_at
```

- **Déclencheurs** — **tous côté admin / serveur, jamais côté client** : (a) planificateur RQ (`rq.cron`, `manage.py rqcron config.cron`) toutes les 15 min (ou cron système), (b) bouton admin « Synchroniser maintenant » → `Job` en file `default`. Une vue client ne déclenche **rien** : elle lit la base et affiche la fraîcheur (`last_synced_at`). (Variante écartée : sync au premier affichage d'un dashboard — elle donnerait au client la main sur le rythme des appels API.)
- **Bootstrap** : `manage.py ensure_admin` (crée le compte admin depuis `DJANGO_ADMIN_EMAIL` / `DJANGO_ADMIN_PASSWORD` ou invite), `manage.py sync_portfolios` initial.
- **Idempotence** : une même session ré-ingérée ne crée pas de doublon (`UNIQUE(portfolio, session)`), `points_added` reflète les nouveautés.
- **État : ✅ en place (S1)** — `apps/portfolios/sync.py` (`sync_portfolio`, `chain_break`, `pending_portfolios`) et `apps/portfolios/management/commands/sync_portfolios.py` (`--portfolio` répétable, `--verify`, `CommandError` si un portefeuille échoue) ; 18 tests dans `tests/test_sync.py`. Une API muette ou refusante donne un `SyncRun` en `error` sans toucher `last_synced_at` ; une chaîne rompue (`--verify`) ou un ledger plus court que `sessions` côté API donne `partial` (points écrits quand même). Déclencheur (b) livré : le bouton admin « Synchroniser maintenant » → `Job` en file `default` exécuté par le worker (`apps/portfolios/jobs.py::run_sync`, `verify_chain=True`, `tests/test_jobs.py`). Déclencheur (a) livré : le planificateur de RQ (`rq.cron`, livré avec django-rq 4.3 / RQ 3 — **pas** de dépendance `rq-scheduler` à ajouter) déclaré dans `config/cron.py` et lancé par `make scheduler` (`manage.py rqcron config.cron`) ; il empile `apps/portfolios/scheduler.py::sync_pending_portfolios` sur `default` toutes les `SCHEDULER_SYNC_INTERVAL` secondes (900 s). La tâche ne laisse que des `SyncRun` (pas de `Job`, pas d'acteur, pas d'audit), `verify_chain=False`, saute un portefeuille qu'un job admin est en train de synchroniser et n'interrompt pas le lot sur un échec ; `tests/test_scheduler.py`.

### 6.6 Jobs asynchrones (django-rq)

- **Files** : `default` (sync, verify) · `long` (tick, deploy — appels LLM longs, timeout 900 s).
- **Processus** : `python manage.py rqworker default long` (conteneur `worker`), `python manage.py rqcron config.cron` (conteneur `scheduler`) — ou `rqworker-pool`. Le planificateur est `rq.cron` (intégré à RQ 3 / django-rq 4, un seul processus à la fois) : `rq-scheduler` n'est pas utilisé.
- **Suivi UI** : chaque action crée un `Job` ; le template admin fait un `hx-get` toutes les 2 s sur `/admin/jobs/<id>/` qui renvoie un fragment (spinner → résultat/erreur) ; rafraîchit le panneau fonds à la fin.
- **Sécurité des jobs** : le worker seul détient `HEDGE_FUND_API_TOKEN` ; les vues ne font qu'empiler. Un `409` API = `Job.status = "ok"` avec message neutre ; une `ApiUnavailable` = `status = "error"`, retry manuel proposé.
- **État : ✅ réglages, planificateur et jobs (S1 + S2)** — `INSTALLED_APPS` contient `django_rq`, `RQ_QUEUES` déclare `default` (300 s) et `long` (`HEDGE_FUND_API_JOB_TIMEOUT`, 900 s) sur `REDIS_URL` (à défaut `redis://127.0.0.1:6379/0`) ; `make worker` lance `rqworker default long`, `make scheduler` lance `rqcron config.cron` (planificateur `rq.cron`, une seule instance : chaque processus tient son propre calendrier). Jobs : `run_sync`, `run_tick` (file `long`), `run_halt`, `run_resume`, `run_deploy` (file `long`, sans portefeuille au départ), `run_verify` (voir §5.1.3, `tests/test_jobs.py`), la sync planifiée et la vérification quotidienne de la chaîne (`apps/portfolios/scheduler.py::verify_all_ledgers`, `tests/test_scheduler.py`). Les six actions admin sont livrées : `Job.Kind` est complet.
- **Option auto-tick** (P2) : tâche planifiée qui appelle `tick` pour les fonds dont la cadence le justifie — désactivée par défaut, activable par portefeuille (`Portfolio.auto_tick`).

### 6.7 Calculs & métriques (`apps/portfolios/metrics.py`)

Fonctions pures sur `list[LedgerPoint]` (testables sans DB) :
- `normalize(points, base=100)` → série ND pour NAV et benchmark ;
- `returns_series(points)` → rendements par session ; `total_return`, `session_change` ;
- `drawdown_series(points)` → `nav / running_max - 1` ; `current_drawdown`, `max_drawdown` ;
- `weights(point)` → `{ticker: shares × mark / nav}` + `cash_weight` ; `gross_exposure`, `net_exposure` ;
- `position_changes(points)` → Δ prix / contribution par position (vs point précédent) ;
- `calendar_returns(points)` (P1) → par mois ;
- `sharpe(points)` (P2) → annualisé depuis les rendements quotidiens.
- Cache par (portfolio, période) via Redis ; recalcul si `last_synced_at` change.

**État : ✅ en place (S1)** — `apps/portfolios/metrics.py` : `normalize_period`, `slice_period`, `returns_series`, `total_return`, `benchmark_return`, `session_change`, `normalize`, `equity_series`, `drawdown_series`, `current_drawdown`, `max_drawdown`, `weights`, `cash_weight`, `gross_exposure`, `net_exposure`, `position_rows`, `sort_rows` — pures, testées sans base (`tests/test_metrics.py`). Restent `calendar_returns` (P1), `sharpe` (P2) et le cache Redis par (portefeuille, période).

### 6.8 Arborescence du dépôt

```
ui_hedge_fund/
├── manage.py
├── pyproject.toml                 # dépendances (poetry ou uv — aligné sur le dépôt parent)
├── Makefile                       # make dev / test / lint / build-css / deploy
├── .env.example
├── Dockerfile                     # multi-stage : assets (tailwind) → runtime (python:3.12-slim)
├── compose.yaml                   # production : caddy, web, worker, scheduler, db, redis, api
├── compose.dev.yaml               # dev : db, redis, api (+ runserver local)
├── Caddyfile
├── README.md
├── PRD.md                         # ce document
├── config/
│   ├── __init__.py  urls.py  wsgi.py  asgi.py
│   └── settings/{base.py, dev.py, prod.py}
├── apps/
│   ├── core/                      # base.html helpers, templatetags (money, pct, delta),
│   │                              # AuditLog, middleware, healthz
│   ├── accounts/                  # User, ClientProfile, Invitation, vues auth, 2FA, e-mails
│   ├── portfolios/                # Portfolio, LedgerPoint, SyncRun, Job, api_client, metrics, sync, jobs
│   ├── admin_ui/                  # back-office sur mesure (vues + templates)
│   └── tournament/                # vues tournoi (client API + cache)
├── templates/
│   ├── base.html                  # shell : sidebar, topbar, thème, toasts
│   ├── layouts/{app.html, auth.html}
│   ├── components/                # partials HTMX : kpi_card, chart_card, positions_table,
│   │                              # fund_selector, job_progress, modal, badge, empty_state, skeleton
│   ├── pages/{dashboard, tournament, settings}/…
│   ├── admin_ui/…
│   └── emails/                    # invitation, reset, alertes
├── static/
│   ├── src/app.css                # entrée Tailwind 4 (@import "tailwindcss"; @theme { … })
│   ├── vendor/                    # htmx.min.js, alpine.min.js, lightweight-charts, echarts (self-host)
│   ├── js/{charts.js, app.js, palette.js}
│   └── dist/app.<hash>.css        # généré par tailwindcss CLI (build Docker)
├── tests/                         # conftest, factories (factory_boy), test_api_client (respx),
│                                  # test_permissions, test_metrics, test_views, test_sync, test_jobs
└── deploy/
    ├── backup.sh  restore.sh      # pg_dump + rclone, volumes ~/.hedge-fund
    ├── healthcheck.sh
    └── systemd/                   # unités optionnelles (sans Docker)
```

### 6.9 Routes principales

| Méthode | Route | Vue |
|---|---|---|
| GET | `/login` · POST `/login` · POST `/logout` | `accounts` |
| GET | `/invitation/<token>/` (GET+POST) | définir son mot de passe |
| GET/POST | `/password-reset/` + `/password-reset/<token>/` | reset self-service |
| GET | `/` | redirect → `/dashboard/` |
| GET | `/dashboard/?period=…` | dashboard client (son portefeuille unique) |
| GET | `/dashboard/kpis/` `/dashboard/equity/` `/dashboard/positions/` | fragments HTMX |
| GET | `/portfolios/<slug>/` (+ `?tab=`) | détail portefeuille |
| GET | `/portfolios/<slug>/sessions/<session>/` | détail session |
| GET | `/tournament/…` | tournoi |
| GET/POST | `/settings/` · `/settings/2fa/` | paramètres |
| GET | `/admin/clients/` `…/new/` `…/<id>/` `…/<id>/edit/` | back-office clients |
| POST | `/admin/clients/<id>/invite/` `…/deactivate/` `…/activate/` `…/assign/` | actions |
| GET | `/admin/portfolios/` `…/<slug>/` `…/unmapped/` | back-office portefeuilles |
| POST | `/admin/portfolios/<slug>/sync/` `…/tick/` `…/halt/` `…/resume/` `…/verify/` | actions (Job) |
| GET/POST | `/admin/portefeuilles/deployer/` + `…/deployer/<job_id>/` | déployer un fonds (Job) |
| GET/POST | `/admin/mandates/` `…/new/` | mandates |
| GET | `/admin/jobs/<id>/` | fragment statut job |
| GET | `/admin/audit/` | journal d'audit |
| GET | `/export/<kind>.csv` (`positions`, `sessions`, `trades`, `audit`) | exports CSV (RFC 4180, horodatés, filtrés par rôle) |
| GET | `/healthz` | liveness/readiness (Django + ping API) |

---

## 7. Design system & UX

### 7.1 Principes

1. **La donnée d'abord** — la courbe et la NAV occupent la place principale ; le chrome (navigation, titres) est discret.
2. **Dense mais aéré** — beaucoup d'information par écran, mais respirations généreuses et hiérarchie typographique claire (style Linear/Stripe).
3. **Calme** — pas de couleurs criardes : le vert/rouge sont réservés aux deltas et au risque ; le reste est neutre.
4. **Feedback immédiat** — chaque action montre un état (spinner, skeleton, toast, badge) ; jamais de saut de mise en page (CLS = 0).
5. **Fini, pas « bootstrap »** — coins arrondis 12–16 px, bordures 1 px subtiles, ombres douces, micro-transitions 120–200 ms.
6. **Confiance** — chiffres en police tabulaire, dates explicites, états honnêtes (« données en cache », « API indisponible »), disclaimer éducatif.

### 7.2 Tokens de design (thème « Midnight »)

| Token | Dark (défaut) | Light |
|---|---|---|
| `--bg` fond app | `#0A0D14` | `#F6F7F9` |
| `--surface` cartes | `#11151F` | `#FFFFFF` |
| `--surface-2` survol/inputs | `#161B28` | `#F1F3F6` |
| `--border` | `rgba(255,255,255,.08)` | `rgba(15,23,42,.09)` |
| `--text` | `#E7EAF0` | `#0F172A` |
| `--muted` | `#8A93A6` | `#5B6475` |
| `--accent` (primaire) | `#22D3EE` (cyan) | `#0891B2` |
| `--up` / `--down` | `#10B981` / `#F43F5E` | `#059669` / `#E11D48` |
| `--warn` | `#F59E0B` | `#D97706` |
| `--chart-grid` | `rgba(255,255,255,.05)` | `rgba(15,23,42,.06)` |

- **Typographie** : `Inter` (UI, 400/500/600) + `JetBrains Mono` (tickers, chiffres, `font-variant-numeric: tabular-nums`) — polices variables **self-hostées** (woff2, `font-display: swap`).
- **Échelle** : 12 · 13 · 14 (base) · 16 · 20 · 24 · 32 px ; interlettrage -0.01em sur les titres.
- **Espacement** : grille 4 px ; padding cartes 20 px (16 mobile) ; gap grille 16 px.
- **Rayons** : 8 px (inputs/badges) · 12 px (boutons) · 16 px (cartes) · full (pills).
- **Ombres** : `0 1px 0 rgba(255,255,255,.04) inset, 0 8px 24px rgba(0,0,0,.25)` (cartes en dark).
- **Motion** : 120 ms hover, 180 ms entrées, `prefers-reduced-motion` respecté.
- Thème clair commutable (cookie/localStorage + `data-theme` sur `<html>`), `color-scheme: dark light`.

### 7.3 Layout & navigation

- **Sidebar gauche** (240 px, collapsible 64 px) : logo/marque, sections `Pilotage` (Dashboard, Portefeuilles), `Marché` (Tournoi), `Administration` (Clients, Portefeuilles, Mandates, Audit — visible admin seulement), pied : statut API (pastille), thème, utilisateur.
- **Topbar** (56 px) : fil d'Ariane, nom du portefeuille (client) ou sélecteur de portefeuille (admin), pastille « synchronisé il y a … » — bouton **Synchroniser** côté admin seulement, recherche/`⌘K` (P2), menu utilisateur.
- **Contenu** : max-width 1440 px, grille 12 colonnes (KPI 3–4 par ligne, courbe 8 col + donut 4 col, table pleine largeur).
- **Mobile < 768 px** : sidebar → tiroir (Alpine) + barre d'onglets basse ; tables → cartes empilées ; KPI 2 colonnes.
- **Auth** : layout centré, carte 400 px, fond dégradé subtil (radial cyan/émeraude 6 %).

### 7.4 Composants (bibliothèque `templates/components/`)

| Composant | Détails |
|---|---|
| `kpi_card` | libellé muted, valeur 24 px mono, delta pill (▲/▼ + %), sparkline 60×24, skeleton au chargement |
| `chart_card` | titre + actions (période, export PNG p2), corps canvas, légende, état vide / erreur |
| `data_table` | en-têtes sticky, tri serveur, densité compacte, alignement numérique à droite, hover ligne |
| `badge` | variantes `long/short`, `halted`, `running`, `settled`, `pending` |
| `modal` | `<dialog>` natif + Alpine, piège de focus, fermeture Échap |
| `toast` | pile en bas à droite, 4 s, succès/erreur/info |
| `skeleton` | blocs pulsés pour HTMX `hx-indicator` |
| `empty_state` | icône, titre, phrase, action |
| `job_progress` | spinner + étape + polling 2 s, se transforme en résultat |
| `dropdown`, `tabs`, `pagination`, `form_field`, `toggle` | accessibles (aria, focus visible) |

### 7.5 Graphiques

- **TradingView Lightweight Charts v5** : courbe NAV (`AreaSeries`, dégradé accent → transparent), benchmark (`LineSeries`, pointillé muted), drawdown (`AreaSeries` rouge, `priceScaleId: 'dd'` en sous-panneau synchronisé), crosshair magnétique + tooltip custom (date, valeurs, perf %), axe des dates localisé FR.
- **Apache ECharts** : donut d'allocation (labels 12 px, `avoidLabelOverlap`, tooltip %), barres horizontales « poids cible vs réel ».
- Règles : couleurs issues des tokens (re-render au changement de thème via CustomEvent `themechange`) ; `ResizeObserver` pour le responsive ; millions de points évités par agrégation (daily par défaut, pas de granularité > 2 000 points sans downsample) ; données passées en `<script type="application/json" id="chart-…">` (pas d'inline JS, compatible CSP) ; alternative accessible : tableau `<details>` + résumé `aria-label` sous chaque graphique.
- Formatage : `Intl.NumberFormat('fr-FR', {style:'currency', currency:<devise du portefeuille>})` (`USD` ou `EUR`, passée au gabarit par le serveur — jamais codée en dur) pour les montants, `signDisplay: 'exceptZero'` pour les deltas, pourcentages 2 décimales. Côté Django, le pendant exact est le filtre `money:portfolio.base_currency` (même séparateur de milliers, même espace fine avant le symbole).

### 7.6 HTMX / Alpine — conventions

- `hx-boost="true"` sur le shell → navigation partielle sans rechargement complet (transition `view-transition-name` CSS si supporté).
- Fragments dédiés (`components/…`) rendus par des vues `…_partial` ; IDs stables (`#kpis`, `#equity`, `#positions`).
- Polling : `hx-get="/dashboard/kpis/…" hx-trigger="every 30s" hx-swap="outerHTML"` (actif seulement si l'onglet est visible — `hx-trigger="every 30s [document.visibilityState=='visible']"`).
- Indicateurs : `hx-indicator` → skeleton; boutons désactivés pendant la requête (`hx-disabled-elt`).
- Erreurs : `HX-Trigger` avec toast + `hx-swap` conditionnel (`422` → fragment formulaire avec erreurs).
- Alpine : uniquement pour l'état local (menus, modales, thème, onglets, tri client) ; pas de logique métier côté client.
- CSP stricte : pas de JS inline `on*` (Alpine build CSP) ; `nonce` pour le bootstrap des charts.

### 7.7 Accessibilité & internationalisation

- Contraste **WCAG AA** (≥ 4,5:1 texte, 3:1 éléments graphiques) vérifié sur les deux thèmes ; focus visible (ring accent 2 px + offset) ; navigation clavier complète ; libellés `aria` sur tables, onglets, modales ; `prefers-reduced-motion`.
- Langue : **FR** par défaut (`lang="fr"`, dates `fr-FR`), structure i18n Django prête (`gettext`, `.po`) pour ajouter EN en v1.1 ; montants dans la devise du **portefeuille** — **USD** ou **EUR** (`Portfolio.base_currency`, registre `apps/core/currencies.py`) ; l'UI ne convertit pas : les montants arrivent déjà dans la devise du fonds.
- Symboles : `$` et `€` placés après le nombre, espace fine insécable avant le symbole (`1 234 567,89 $` / `1 234 567,89 €`) — même règle que la locale fr-FR de `Intl.NumberFormat`.

### 7.8 Assets & build front

- **Tailwind CSS 4** compilé via le **CLI standalone** (binaire `tailwindcss` — pas de Node/npm) dans le stage Docker `assets` : `tailwindcss -i static/src/app.css -o static/dist/app.<hash>.css --minify`.
- **JS vendor self-hostés** dans `static/vendor/` (htmx 2, alpine 3 + `@alpinejs/csp`, lightweight-charts 5, echarts) avec versions épinglées et vérifiées (sha256 consignés dans `README.md`).
- Service des statiques par **WhiteNoise** (`CompressedManifestStaticFilesStorage`) → cache-busting par hash, compression gzip/brotli, aucun accès filesystem requis dans Caddy.
- Polices woff2 subsetées dans `static/fonts/` ; `preload` des deux polices principales.

---

## 8. Sécurité & conformité

### 8.1 Authentification & sessions

- Email + mot de passe ; hash **Argon2** (`PASSWORD_HASHERS` avec `Argon2PasswordHasher` en premier) ; validation de mot de passe Django (min 10 car., zxcvbn optionnel P2).
- **Invitations** : token aléatoire 256 bits, stocké **haché** (SHA-256), usage unique, expiration 72 h ; lien `https://app.<domaine>/invitation/<token>/`.
- **Reset mot de passe** : même mécanique, expiration 1 h, invalide les sessions existantes.
- **Sessions** : cookies `Secure`, `HttpOnly`, `SameSite=Lax`, expiration glissante 12 h / absolue 7 j ; `SESSION_ENGINE` DB (déconnexion de toutes les sessions sur désactivation/reset).
- **2FA TOTP** (admin obligatoire, client optionnel — P1) : `django-otp` + `django-otp-qr` (QR code), codes de secours à usage unique.
- **Brute force** : `django-axes` (5 échecs / 15 min → blocage 30 min par couple IP+email) ; journalisation des échecs.
- **Inscription fermée** : aucun signup public ; les comptes naissent d'une invitation admin.

### 8.2 Autorisations

- Mixins `AdminRequired` / `LoginRequired` sur toutes les vues ; `get_queryset()` filtré par `client=request.user` pour le rôle client (défense en profondeur, en plus des mixins).
- **Client = lecture seule** : les vues de l'espace client dérivent toutes de `django.views.generic.View` avec **seul `get()`** (ou `TemplateView`) — aucun `post()` n'existe, donc `POST/PUT/PATCH/DELETE` sur une route client répond `405` sans même tester les permissions. Aucun formulaire, aucun bouton d'action (sync/tick/halt/resume/deploy/refresh) dans les templates client ; un test vérifie que ces URLs n'apparaissent pas dans le HTML rendu.
- Tests dédiés : un client ne lit pas le portefeuille d'un autre (404), ne peut pas poster sur les routes admin (403/405), ne peut pas déclencher de sync/tick (`405` sur les routes client, `403` sur les routes admin), ne voit pas les liens admin.
- Détail d'un portefeuille : le slug ne suffit pas, la vue vérifie l'appartenance via le queryset (`Portfolio.objects.filter(client=request.user)`).
- **Unicité 1↔1** : un test vérifie qu'affecter un second portefeuille au même client lève une erreur de validation (`IntegrityError` / `ValidationError`) et que le formulaire admin affiche « ce client a déjà un portefeuille ».

### 8.3 En-têtes & durcissement

- `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS=31536000` (+ subdomains, preload), `SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO","https")`, `X_FRAME_OPTIONS=DENY`, `SECURE_CONTENT_TYPE_NOSNIFF`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`.
- **CSP** (`django-csp`) : `default-src 'self'; script-src 'self' 'nonce-…'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`.
- `ALLOWED_HOSTS` et `CSRF_TRUSTED_ORIGINS` explicites ; `DEBUG=False`.

### 8.4 Secrets & données

- Tous les secrets en variables d'environnement (`.env` hors dépôt, `chmod 600`, jamais dans l'image) ; `HEDGE_FUND_API_TOKEN` uniquement dans `web`/`worker`.
- `AuditLog` sur toute action admin (qui, quoi, quand, IP) ; conservation 12 mois.
- **RGPD** : minimisation (email, nom, société), page « Politique de confidentialité », suppression client = anonymisation/désactivation + purge des invitations ; pas de tracking analytics tiers (ou Plausible self-hosted en P2).
- Logs applicatifs **sans** secrets ni tokens (redaction) ; Sentry avec `send_default_pii=False`.
- Disclaimer permanent : « Projet éducatif — aucune recommandation d'investissement » (footer + écrans d'auth).

---

## 9. Déploiement VPS (production)

### 9.0 Une instance par client (compartimentage)

**Un serveur = une application = un client.** Chaque client reçoit sa propre pile
`compose` (caddy, web, worker, scheduler, db, redis, api), son `.env`, sa base, ses
sauvegardes et son domaine : rien n'est mutualisé entre deux clients, aucune requête ne
traverse deux dossiers clients. Ajouter un client = rejouer ce document sur un VPS neuf
(le coût d'une instance est un des paliers ci-dessous, jamais une architecture partagée).

Conséquences pour le code et les modèles :

- pas de `Tenant`, pas de schéma par client, pas de « sélecteur d'organisation » — la base
  d'une instance ne contient que les comptes de **ce** client (et l'opérateur admin) ;
- un seul opérateur admin par instance (plusieurs comptes admin possibles, Q3) ; le volume
  de Q13 devient un plafond **par instance** ;
- le wildcard DNS d'une future offre multi-clients (`*.app.<domaine>`) est un sujet
  d'exploitation, pas de modèle de données : une instance = un `DJANGO_ALLOWED_HOSTS`.

### 9.1 Prérequis VPS

- **Ubuntu 24.04 LTS**, 2 vCPU / 4 Go RAM / 40 Go SSD minimum (recommandé 4 vCPU / 8 Go si l'API + worker LLM tournent sur la même machine).
- DNS : `app.<domaine>` → IP du VPS (A/AAAA). `api.<domaine>` interne uniquement (pas nécessaire).
- Durcissement hôte : utilisateur `deploy` (sudo, clé SSH only), `PermitRootLogin no`, `PasswordAuthentication no`, `ufw` (22, 80, 443), `fail2ban` (sshd), `unattended-upgrades`, fuseau `Europe/Paris` (les sessions restent en `America/New_York` côté API), Docker Engine + Compose plugin.

### 9.2 Docker Compose (fichier `compose.yaml`)

| Service | Image | Rôle | Réseaux | Volumes |
|---|---|---|---|---|
| `caddy` | `caddy:2-alpine` | TLS auto, reverse proxy → `web:8000` | `edge`, `internal` | `caddy_data`, `caddy_config`, `./Caddyfile` |
| `web` | build `ui_hedge_fund` (target runtime) | gunicorn (3 workers × 2 threads, `--timeout 60`), WhiteNoise | `edge`, `internal` | — |
| `worker` | même image | `rqworker default long` | `internal` | — |
| `scheduler` | même image | `rqcron config.cron` (sync 15 min, purge invitations, backups tasks) | `internal` | — |
| `db` | `postgres:17-alpine` | base | `internal` | `pgdata` |
| `redis` | `redis:7-alpine` (`--save 60 1 --appendonly yes`) | cache + files RQ | `internal` | `redisdata` |
| `api` | image `aihf` (ou build du dépôt parent) `aihf-api --host 0.0.0.0 --write --token …` | FastAPI uvicorn, port 8000 interne | `internal` | `hedge_fund_home:/root/.hedge-fund`, `./ai-hedge-fund/research:/app/research` |

- `Caddyfile` (minimal) : `app.<domaine> { encode zstd gzip; reverse_proxy web:8000; header { Strict-Transport-Security …; X-Content-Type-Options nosniff; Referrer-Policy strict-origin-when-cross-origin } }`.
- Healthchecks Compose : `db` (`pg_isready`), `redis` (`redis-cli ping`), `web` (`curl -fsS localhost:8000/healthz`), `api` (`curl -fsS localhost:8000/health`).
- `restart: unless-stopped` partout ; limites mémoire (`deploy.resources.limits`) ; logs JSON `max-size 10m, max-file 3`.
- `.env.example` documenté : `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, `DATABASE_URL`, `REDIS_URL`, `HEDGE_FUND_API_URL=http://api:8000`, `HEDGE_FUND_API_TOKEN`, `DJANGO_ADMIN_EMAIL`, `EMAIL_HOST/…`, `SENTRY_DSN`, `DEFAULT_FROM_EMAIL`.

### 9.3 Réglages Django production (`config/settings/prod.py`)

- `DEBUG=False`, `ALLOWED_HOSTS` depuis l'env, `CSRF_TRUSTED_ORIGINS=https://app.<domaine>`.
- `DATABASES` via `dj-database-url` ; `CONN_MAX_AGE=60` ; `ATOMIC_REQUESTS=False`.
- `CACHES` Redis (`django.core.cache.backends.redis.RedisCache`) ; `RQ_QUEUES` par défaut sur le même Redis.
- `STATICFILES_STORAGE` WhiteNoise manifest+compressé ; `collectstatic` exécuté au build de l'image.
- Logging structuré JSON vers stdout (niveau INFO, `django.request` WARNING), `sentry-sdk` (Django + logging + Redis) si `SENTRY_DSN`.
- Emails : SMTP (Postmark/Brevo/SES ou Gmail app password pour démarrer) ; en dev : `console` backend.

### 9.4 CI/CD (GitHub Actions)

```
ci.yml        push/PR : ruff (lint+format check) · pytest (services postgres+redis) · coverage gate 80 %
build.yml     push main / tag v* : docker build web (multi-stage Tailwind+collectstatic) → push GHCR
deploy.yml    workflow_run(build) sur main → SSH deploy@vps :
                docker compose pull web worker scheduler
                docker compose run --rm web python manage.py migrate --noinput
                docker compose up -d --remove-orphans
                docker compose run --rm web python manage.py collectstatic --noinput   # si hors image
                curl -fsS https://app.<domaine>/healthz
```

- Secrets GitHub : `SSH_HOST`, `SSH_USER`, `SSH_KEY`, `GHCR_TOKEN`, `DJANGO_SECRET_KEY` (si injection), `SENTRY_DSN`.
- Déploiement manuel d'urgence : `deploy/deploy.sh` versionné (git pull, compose build/up, migrate).
- Migrations **toujours** en tâche de release avant le swap ; rollback = redéploiement de l'image précédente (tags GHCR) + `migrate <app> <migration>` si besoin.
- **Versionnement** : SemVer dans `pyproject.toml` + `APP_VERSION` affiché dans le pied de page admin.

### 9.5 Sauvegardes & restauration

| Quoi | Comment | Fréquence | Rétention |
|---|---|---|---|
| PostgreSQL | `pg_dump -Fc` → gzip → `rclone` vers Backblaze B2/S3 | quotidienne 02:30 | 14 j locales + 8 semaines offsite |
| `~/.hedge-fund/paper`, `~/.hedge-fund/mandates`, `research/tournament` | tar.gz → `rclone` | quotidienne | 14 j |
| `.env` | copie chiffrée (age/GPG) hors site | à chaque changement | 5 versions |

- Script `deploy/backup.sh` + `deploy/restore.sh` testé **au moins une fois par mois** (procédure écrite dans `README.md` : `pg_restore`, redémarrage, vérification `/healthz` et d'un dashboard).
- Les données sources `ai-hedge-fund` restent la propriété du service `api` : le backup Django est un complément, pas un substitut.

### 9.6 Supervision & runbook

- **Santé** : `/healthz` (Django : DB + Redis ; option `?deep=1` : ping API `/health`), UptimeRobot / healthchecks.io toutes les 5 min, alerte e-mail.
- **Erreurs** : Sentry (web + worker), release = version déployée.
- **Logs** : `docker compose logs -f web worker` ; rotation Docker.
- **Runbook incidents** (section du README) :
  - *API indisponible* → `docker compose ps api`, `logs api`, redémarrer `api` ; l'UI passe en mode « cache » ;
  - *Tick bloqué* → vérifier `Job` (queued/running), `logs worker`, `rq info` ; relancer ;
  - *Disque plein* → purger logs Docker, anciens backups ;
  - *Restauration DB* → `restore.sh` puis `migrate` + vérification.
- **Métriques** (P2) : `django-prometheus` + Grafana Cloud free, ou logs suffisants en v1.

### 9.7 Tâches planifiées (récapitulatif)

| Tâche | Où | Fréquence |
|---|---|---|
| `sync_portfolios` (tous les fonds actifs) | `rqcron` (job `rq.cron` sur `default`) | 15 min |
| Purge invitations expirées / tokens | `rqcron` | quotidien |
| Backup DB + volumes | cron hôte (`deploy/backup.sh`) | quotidien 02:30 |
| Auto-tick par fonds (P2, opt-in) | `rqcron` | selon cadence du fonds |
| Vérification chaîne hash (P1) | `rqcron` | quotidien 23:00 |

### 9.8 Budget indicatif

| Poste | Coût mensuel |
|---|---|
| VPS 4 vCPU / 8 Go (Hetzner CPX31 / OVH VPS-2) | 13–20 € |
| Domaine (.com/.fr) | ~1 € |
| Backblaze B2 (~5 Go) | < 1 € |
| SMTP transactionnel (Postmark/Brevo, 3k mails) | 0–15 € |
| Sentry (free tier) / UptimeRobot (free) | 0 € |
| **Total** | **≈ 15–35 € / mois** |

---

## 10. Performance, qualité & tests

### 10.1 Budgets de performance

| Indicateur | Cible |
|---|---|
| TTFB page dashboard (cache chaud) | < 400 ms |
| LCP (desktop, 4G simulée) | < 1,5 s |
| Réponse fragment HTMX (hors tick) | < 300 ms |
| Requêtes SQL par page | < 20 (assertions `assertNumQueries` sur les vues clés) |
| Poids JS initial (gzip) | < 180 ko (htmx ~15 ko, alpine ~15 ko, echarts core ~160 ko → tree-shaken, lightweight-charts ~45 ko, chargés à la demande par page) |
| Ledger 5 ans (≈ 1 300 points/fonds) | rendu graphique < 100 ms |
| Sync complète 20 fonds | < 10 s hors API |

Stratégies : snapshots en base (pas d'appel API au rendu), cache Redis des agrégats, pagination/tri serveur, `only()`/`select_related()`, prefetch des séries, `django-debug-toolbar` en dev uniquement.

### 10.2 Tests & qualité

- **Outils** : `pytest` + `pytest-django` + `factory_boy` + `respx` (mock httpx) + `freezegun` ; `ruff` (lint + format) ; `coverage` ≥ 80 % (gate CI) ; `django-test-plus` (optionnel).
- **Pyramide** :
  - *unitaires* : `metrics.py` (drawdown, normalisation, poids), `api_client` avec `respx` (200/401/404/409/422, retries GET, timeout), parsing pydantic, `sync_portfolios` (idempotence, `since`, ordre) ;
  - *intégration* : vues auth (invitation : token expiré/consommé), permissions (client A vs client B, client vs admin), actions admin (Job créé, `409` → message neutre), HTMX fragments (bons IDs), emails (console backend + `mailoutbox`) ;
  - *E2E smoke* (Playwright, P2) : login admin → créer client → invitation → activer → affecter fonds → dashboard affiche la courbe.
- **Fixtures** : `conftest.py` avec une factory `LedgerPointFactory` (série NAV reproductible), `FundSummaryFactory`, `ClientFactory`, `AdminFactory`.
- **Qualité continue** : CI sur chaque PR (lint + tests + couverture), revue des migrations (`makemigrations --check`), `check --deploy` dans le pipeline build.

### 10.3 Definition of Done (par fonctionnalité)

- [ ] Fonctionne sur desktop et mobile (≤ 390 px), dark + light.
- [ ] États : chargement (skeleton), vide, erreur, succès.
- [ ] Testé (unitaire + vue/permissions), coverage non régressée.
- [ ] Accessible (clavier, contraste, aria), textes en français.
- [ ] Journalisé si action admin (`AuditLog`) ; pas de secret dans les logs.
- [ ] Documenté (README/CHANGELOG) et déployé en staging/prod.

---

## 11. Plan de livraison (jalons)

| Jalon | Contenu | Durée estimée | Livrable démontrable |
|---|---|---|---|
| **S0 — Socle** | Dépôt, `pyproject`, settings dev/prod, Docker dev (db, redis, api), Makefile, CI lint+test vide, squelette de base + design tokens + shell (sidebar/topbar) | 0,5–1 j | `make dev` → page de login stylée |
| **S1 — MVP** | Modèles + migrations, auth (login/logout, invitation, reset), client API + 2 routes ledger côté FastAPI, `sync_portfolios`, dashboard (KPI, courbe, positions), admin clients & portefeuilles, actions sync/halt/resume/tick (Job) | 4–5 j | Démo : admin crée un client, l'invite, affecte un fonds ; le client voit sa courbe |
| **S2 — Finition v1** | Drawdown, donut, poids cible vs réel, détail portefeuille (onglets, sessions, activité, mandate), tournoi (6 écrans), journal d'audit, exports CSV, 2FA, e-mails, pages d'erreur, empty states, responsive | 3–4 j | Parcours complet F1→F7 |
| **S3 — Production** | Dockerfile multi-stage, compose prod, Caddy, CI/CD GitHub Actions, backups + restore testé, Sentry, UptimeRobot, runbook, mise en ligne sur le VPS | 1,5–2 j | `https://app.<domaine>` en ligne, déploiement continu |
| **v1.1** | PDF mensuel (P2), alertes e-mail (halt/drawdown), auto-tick, EN (i18n), command palette, PWA, perf+ | 2–3 j | — |
| **v2 (idée)** | Positions réelles/import broker, multi-tenant, API publique, commentaires admin↔client | à cadrer | — |

**Total v1 (S0→S3)** : ≈ **9–12 jours-homme** (hors délais d'accès VPS/domaine/SMTP).

---

## 12. Risques & mitigations

| Risque | Prob. | Impact | Mitigation |
|---|:---:|:---:|---|
| L'API n'expose pas l'historique → courbes impossibles | certaine | bloquant | Ajouter les 2 routes `ledger` (§6.3) dès S1 ; sinon repli lecture des fichiers via volume (plan B) |
| `tick` long (LLM, minutes) → timeouts HTTP | élevée | moyen | Job asynchrone `long` + polling UI ; jamais de tick synchrone dans une vue |
| Décalage entre le ledger sur disque et les snapshots Django | moyenne | moyen | `since=` incrémental + `UNIQUE(portfolio, session)` + bouton « resync complet » (ignore le curseur) |
| API en panne / VPS redémarré | moyenne | moyen | Cache DB + bandeau « données du … » ; healthchecks + redémarrage auto ; runbook |
| Fuite du token API | faible | élevé | Token uniquement dans l'env `web`/`worker`, API non exposée publiquement, rotation documentée, aucun token dans les logs |
| Un client accède aux données d'un autre | faible | critique | Queryset filtré + tests de permissions dédiés + revue de code sécurité |
| Données de marché indisponibles côté `aihf` (clé Financial Datasets) | moyenne | moyen | Erreur explicite dans l'UI (« clé API manquante »), le reste continue de fonctionner sur le cache |
| Complexité du design system → dérive visuelle | moyenne | faible | Tokens Tailwind `@theme` uniques + bibliothèque de composants + revue visuelle sur chaque écran |
| Coût / indisponibilité du VPS | faible | moyen | Backups offsite + procédure de restauration sur un nouveau VPS en < 1 h |

---

## 13. Hypothèses retenues (à confirmer)

Ces réponses par défaut ont été appliquées faute de réponse explicite — **merci de corriger si besoin** :

> **Précisions apportées par l'utilisateur après relecture** (intégrées dans tout le document) :
> 1. **Client strictement lecture seule** — aucun bouton d'action ni de refresh dans son espace (§3, §5.2, §8.2, Q9) ;
> 2. **1 client = 1 portefeuille** — `Portfolio.client` en `OneToOneField` (§6.4, §5.1.1, Q2) ;
> 3. **Refresh / sync / tick décidés côté admin** — jamais déclenchés par une vue client (§6.5, §5.2.1, Q11).

> **Décisions du 2026-12-24** (intégrées dans tout le document) :
> 4. **Compartimentage maximal — un serveur = une app = un client** : pas de multi-tenant, une instance `compose` par client (§2, §9.0, Q3) ;
> 5. **Devises USD et EUR** : le portefeuille peut être américain, CAC 40, ou mixte — `Portfolio.base_currency` pilote l'affichage (`$` ou `€`), aucune conversion côté UI (§6.4, §7.5, §7.7, Q7, `apps/core/currencies.py`) ;
> 6. **Domaine, hébergeur et SMTP : pas encore choisis** — rien n'est bloqué : dev sur sqlite + e-mail console, prod avec les placeholders du `.env` ; à trancher au plus tard à S3 (§9, points ouverts).

| # | Question | Défaut retenu |
|---|---|---|
| Q1 | Source de données | Client HTTP de l'API existante + **ajout des 2 routes `ledger`** côté `ai-hedge-fund` |
| Q2 | Portefeuille ↔ client | **1 client = 1 portefeuille** (`Portfolio.client` en `OneToOneField`, contrainte `UNIQUE`) ; un `Portfolio` = un fonds paper de l'API ; portefeuille non affecté possible (`client=None`) ; pas de saisie manuelle d'actifs en v1 |
| Q3 | Multi-tenant | **Une instance par client** (un serveur = une app = un client, §9.0) ; mono-opérateur, plusieurs comptes admin possibles |
| Q4 | Auth | Rôles admin/client · invitation e-mail (72 h) · 2FA TOTP admin obligatoire (P1), client optionnel |
| Q5 | Back-office | **Interface sur mesure** (mêmes templates/design system), pas le Django admin brut — celui-ci reste en secours sur `/django-admin/` |
| Q6 | Thème & charts | Dark-first + light · Lightweight Charts + ECharts |
| Q7 | Marque & langue | Interface **FR**, montants en **USD** ou **EUR** selon le portefeuille, thème « Midnight », accent cyan/émeraude ; nom de marque à définir (placeholder « **Portfolio** ») |
| Q8 | Écrans | Dashboard, Détail portefeuille, Tournoi, Paramètres, Admin (clients, portefeuilles, mandates, audit) |
| Q9 | Actions d'écriture | Admin uniquement ; **client strictement lecture seule** : routes client en `GET` seul (`405` sinon), aucun bouton d'action ni de refresh dans ses écrans |
| Q10 | Exports / e-mails | CSV en v1 ; PDF + alertes e-mail en v1.1 |
| Q11 | Rafraîchissement | **Décidé côté admin / serveur** : sync planifiée toutes les 15 min + bouton « Synchroniser » (admin). Côté client : auto-refresh HTMX 30 s des KPI **sur la base Django uniquement** (aucun appel API), pas de bouton refresh |
| Q12 | Déploiement | Ubuntu 24.04 · Docker Compose + Caddy · PostgreSQL 17 · Redis · API FastAPI sur le **même VPS** (réseau interne) · GitHub Actions · pg_dump + rclone |
| Q13 | Volume | **Par instance** : 1 client (quelques comptes de lecture), ≤ 50 fonds ; ticks quotidiens déjà lancés par l'utilisateur/runner → dans l'UI, tick **manuel** par défaut (auto-tick en opt-in v1.1) |

**Points ouverts** — aucun ne bloque S1/S2 : le défaut indiqué s'applique tant que la réponse n'est pas là.

| # | Question | État · défaut appliqué | Bloque |
|---|---|---|---|
| 1 | Nom de marque, logo, couleur d'accent | **en attente** · placeholder « Portfolio », accent cyan `#22D3EE` | rien (S0/S1 avancent) |
| 2 | Domaine / sous-domaine (`app.<domaine>`), VPS, zone DNS | **en attente** · dev sur `localhost:8001`, le reste en placeholders | S3 seulement |
| 3 | SMTP (Postmark/Brevo/SES) et expéditeur | **en attente** · dev : backend `console`, `DEFAULT_FROM_EMAIL` placeholder | S2 (e-mails) / S3 |
| 4 | Devise | **tranché (2026-12-24)** : **USD + EUR** selon `Portfolio.base_currency`, aucune conversion côté UI | — |
| 5 | Tournoi visible par les clients ? | défaut : oui, activable par client (`Portfolio.show_tournament`) | — |
| 6 | Auto-tick dès la v1 ? | défaut : non — tick manuel côté admin (auto-tick en v1.1) | — |
| 7 | Alerte e-mail admin sur halt/drawdown | défaut : v1.1 (cf. Q10) | — |
| 8 | Univers mixte US + CAC 40 (conversion des marks et de la NAV) | **à trancher côté `ai-hedge-fund`** : l'API doit exposer la devise du fonds et convertir marks/NAV ; l'UI n'affiche que `base_currency` | S1 (le champ `base_currency` de `Portfolio`) |

---

## 14. Annexes

### A. Variables d'environnement (`.env.example`)

```dotenv
# Django
DJANGO_SETTINGS_MODULE=config.settings.prod
DJANGO_SECRET_KEY=change-me-64-chars
DJANGO_ALLOWED_HOSTS=app.example.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://app.example.com
DJANGO_ADMIN_EMAIL=admin@example.com
DJANGO_ADMIN_PASSWORD=change-me            # utilisé par `manage.py ensure_admin` (S1)

# Infra
DATABASE_URL=postgres://portfolio:***@db:5432/portfolio
REDIS_URL=redis://redis:6379/0

# API ai-hedge-fund (réseau interne)
HEDGE_FUND_API_URL=http://api:8000
HEDGE_FUND_API_TOKEN=                      # 64+ chars — python -c "import secrets; print(secrets.token_urlsafe(32))"
HEDGE_FUND_API_WRITE=1

# E-mail / supervision
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_HOST_USER=...
EMAIL_HOST_PASSWORD=...
DEFAULT_FROM_EMAIL=no-reply@example.com
SENTRY_DSN=
```

### B. Dépendances Python (proposition, à figer dans `pyproject.toml`)

```
django~=5.2            pydantic>=2.7          httpx>=0.27
psycopg[binary]>=3.2   dj-database-url        django-rq + rq (planificateur `rq.cron` inclus)
redis                  whitenoise            django-csp
django-axes            django-otp + django-otp-qr
sentry-sdk[django]     python-decouple (ou django-environ)
# dev : pytest pytest-django factory_boy respx freezegun ruff coverage django-debug-toolbar
```

### C. Extraits de contrat API utilisés (rappel)

- `GET /api/paper/funds` → `{root, funds:[{name, mandate, universe, cadence, capital, created, sessions, last_session, nav, halted, running}]}`
- `GET /api/paper/funds/{name}` → `FundSummary + {deployed, latest (SessionRecord), pending}`
- `GET /api/paper/funds/{name}/ledger` *(nouveau)* → `{name, count, points:[{session, nav, cash, benchmark, benchmark_close, rebalance, positions, marks, prev_hash, hash}]}`
- `GET /api/paper/funds/{name}/ledger/{session}` *(nouveau)* → `{name, session, record}`
- `POST /api/paper/funds/{name}/tick` → `{fund, record}` (ou `409`)
- `GET /api/tournament/leaderboard` → `{leaders:[{seat, trader, name, sessions, traded, right, winners, total, streak}], page}`

### D. Checklist mise en production (extrait)

- [ ] DNS propagé, Caddy obtient le certificat (HTTPS valide, note A sur SSL Labs)
- [ ] `python manage.py check --deploy` sans avertissement
- [ ] `DEBUG=False`, secrets dans `.env` (600), `.env` non versionné
- [ ] `migrate` + `ensure_admin` + premier `sync_portfolios` exécutés
- [ ] Invitation test de bout en bout reçue dans une vraie boîte mail
- [ ] `docker compose up -d` survit à un reboot du VPS (`restart: unless-stopped`)
- [ ] Backup manuel exécuté + **restauration testée** sur une base jetable
- [ ] `/healthz` surveillé (UptimeRobot), Sentry reçoit un événement de test
- [ ] Rotation du token API documentée ; `ufw status` (22/80/443 seulement) ; fail2ban actif
- [ ] Mentions légales, politique de confidentialité, disclaimer éducatif en ligne

---

*Fin du document — PRD v1.0. Toute modification de périmètre doit être répercutée ici (version + date) avant implémentation.*

