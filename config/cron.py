"""Configuration du planificateur RQ — `manage.py rqcron config.cron` (PRD §6.5, §9.7).

`rqcron` (django-rq) importe ce module puis enregistre chaque appel
`rq.cron.register(...)` auprès du planificateur de RQ : ce dernier n'exécute rien
lui-même, il empile le job sur la file indiquée au rythme demandé, et le worker
(`manage.py rqworker default long`) le joue.

Ici, deux jobs :

- la synchronisation des portefeuilles toutes les `SCHEDULER_SYNC_INTERVAL` secondes
  (15 min par défaut) — celle qu'aucun admin n'a déclenchée ;
- la vérification de la chaîne d'empreintes chaque jour à 06:00 (`0 6 * * *`, heure du
  processus planificateur) : un `Job` `verify` par portefeuille actif (PRD §9.7).

Pourquoi le planificateur de RQ (`rqcron`) plutôt que `rq-scheduler` : il est déjà là
(`rq.cron`, livré avec RQ 3 / django-rq 4), la déclaration vit dans ce fichier versionné
et non dans Redis, et elle est rejouée à chaque démarrage — rien à enregistrer à la main,
aucun job orphelin à nettoyer.
"""

from __future__ import annotations

from django.conf import settings
from rq import cron

from apps.portfolios import jobs
from apps.portfolios.scheduler import (
    BATCH_TIMEOUT,
    CRON_JOB_NAME,
    VERIFY_CRON_JOB_NAME,
    sync_pending_portfolios,
    verify_all_ledgers,
)

cron.register(
    sync_pending_portfolios,
    jobs.SYNC_QUEUE,
    interval=settings.SCHEDULER_SYNC_INTERVAL,
    job_timeout=BATCH_TIMEOUT,
    name=CRON_JOB_NAME,
)

cron.register(
    verify_all_ledgers,
    jobs.SYNC_QUEUE,
    cron="0 6 * * *",
    job_timeout=BATCH_TIMEOUT,
    name=VERIFY_CRON_JOB_NAME,
)
