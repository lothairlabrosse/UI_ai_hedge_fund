"""Configuration du planificateur RQ — `manage.py rqcron config.cron` (PRD §6.5, §9.7).

`rqcron` (django-rq) importe ce module puis enregistre chaque appel
`rq.cron.register(...)` auprès du planificateur de RQ : ce dernier n'exécute rien
lui-même, il empile le job sur la file indiquée au rythme demandé, et le worker
(`manage.py rqworker default long`) le joue.

Ici, un seul job pour l'instant : la synchronisation des portefeuilles toutes les
`SCHEDULER_SYNC_INTERVAL` secondes (15 min par défaut) — celle qu'aucun admin n'a
déclenchée.

Pourquoi le planificateur de RQ (`rqcron`) plutôt que `rq-scheduler` : il est déjà là
(`rq.cron`, livré avec RQ 3 / django-rq 4), la déclaration vit dans ce fichier versionné
et non dans Redis, et elle est rejouée à chaque démarrage — rien à enregistrer à la main,
aucun job orphelin à nettoyer.
"""

from __future__ import annotations

from django.conf import settings
from rq import cron

from apps.portfolios import jobs
from apps.portfolios.scheduler import BATCH_TIMEOUT, CRON_JOB_NAME, sync_pending_portfolios

cron.register(
    sync_pending_portfolios,
    jobs.SYNC_QUEUE,
    interval=settings.SCHEDULER_SYNC_INTERVAL,
    job_timeout=BATCH_TIMEOUT,
    name=CRON_JOB_NAME,
)
