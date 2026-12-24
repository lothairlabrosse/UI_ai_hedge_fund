"""`manage.py sync_portfolios` — synchronise le ledger des portefeuilles (PRD §6.5).

    manage.py sync_portfolios                      # tous les portefeuilles actifs, en auto_sync
    manage.py sync_portfolios --portfolio alpha    # un portefeuille précis (répétable)
    manage.py sync_portfolios --verify             # vérifie la chaîne d'empreintes

Le déclencheur normal est le planificateur (`manage.py rqcron config.cron`, toutes les
15 min, cf. `apps/portfolios/scheduler.py`), ou un cron système. Cette commande reste la
main pour un rattrapage (`--portfolio`) ou une vérification de chaîne (`--verify`).
Un échec n'arrête pas le lot : chaque portefeuille a son `SyncRun`, la commande sort en
erreur (`CommandError`, code 1) s'il y en a au moins un — de quoi alerter le cron.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.portfolios import api_client
from apps.portfolios.models import Portfolio, SyncRun
from apps.portfolios.sync import pending_portfolios, sync_portfolio


class Command(BaseCommand):
    help = "Synchronise les portefeuilles depuis l'API ai-hedge-fund (fonds + ledger)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--portfolio",
            dest="portfolios",
            action="append",
            default=[],
            metavar="NOM",
            help="Portefeuille à synchroniser (répétable) — par défaut, les actifs en auto_sync.",
        )
        parser.add_argument(
            "--verify",
            action="store_true",
            help="Vérifie la chaîne d'empreintes (prev_hash == hash précédent) de chaque point.",
        )

    def handle(self, *args, **options) -> None:
        verify = bool(options["verify"])
        portfolios = self._selected(options["portfolios"])
        if not portfolios:
            self.stdout.write("Aucun portefeuille à synchroniser.")
            return

        failures: list[str] = []
        try:
            with api_client.HedgeFundClient() as api:
                for portfolio in portfolios:
                    run = sync_portfolio(portfolio, api=api, verify_chain=verify)
                    self._report(portfolio, run)
                    if run.status == SyncRun.Status.ERROR:
                        failures.append(portfolio.name)
        except api_client.ApiError as exc:  # token absent : rien à tenter, on le dit
            raise CommandError(str(exc)) from exc

        if failures:
            raise CommandError(f"Synchronisation en échec pour : {', '.join(failures)}")

    def _selected(self, names: list[str]) -> list[Portfolio]:
        """Les portefeuilles visés : ceux qu'on nomme, sinon le lot de la sync planifiée."""
        if not names:
            return pending_portfolios()
        portfolios = list(Portfolio.objects.filter(name__in=names).order_by("name"))
        unknown = sorted(set(names) - {portfolio.name for portfolio in portfolios})
        if unknown:
            raise CommandError(f"Portefeuille(s) inconnu(s) : {', '.join(unknown)}")
        return portfolios

    def _report(self, portfolio: Portfolio, run: SyncRun) -> None:
        """Une ligne par portefeuille : ce que la sync a fait, ou pourquoi elle n'a pas pu."""
        if run.status == SyncRun.Status.ERROR:
            self.stdout.write(self.style.ERROR(f"erreur   {portfolio.name} : {run.error}"))
            return
        line = f"{portfolio.name} : {run.points_added} point(s) ajouté(s)"
        if run.status == SyncRun.Status.PARTIAL:
            self.stdout.write(self.style.WARNING(f"partiel  {line} — {run.error}"))
        else:
            self.stdout.write(self.style.SUCCESS(f"ok       {line}"))
