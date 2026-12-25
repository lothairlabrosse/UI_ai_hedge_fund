"""Client de l'API `ai-hedge-fund` : les fonds paper et leur ledger (PRD §6.2).

Le token Bearer ne quitte jamais le serveur : ce module n'est appelé que par la
synchronisation (`apps.portfolios.sync`) et, plus tard, par les jobs admin. Un client
est créé **par appel** — `with HedgeFundClient() as api:` — jamais de client httpx
global : les réglages (`HEDGE_FUND_API_URL`, `HEDGE_FUND_API_TOKEN`, timeout) sont
toujours ceux du processus courant, et rien ne survit à une requête HTTP.

Les erreurs de l'API sont typées (`ApiUnavailable`, `ApiUnauthorized`, `ApiNotFound`,
`ApiConflict`, `ApiValidation`) : l'appelant décide du message et du code ; ce module
ne connaît ni `HttpResponse` ni template. Les GET sont réessayés une fois (backoff
200 ms) sur panne réseau ou 5xx ; aucun POST ne l'est.

Les lectures (`list_funds`, `get_fund`, `get_ledger`, `list_mandates`) servent la
synchronisation et le formulaire de déploiement ; les écritures livrées ici sont `tick`,
`halt_fund`, `resume_fund` et `deploy_fund` (les routes `--write` de l'API). Un POST n'est
**jamais** réessayé : une écriture rejouée d'elle-même ferait double emploi.
"""

from __future__ import annotations

import logging
import time
from typing import Any, TypeVar
from urllib.parse import quote

import httpx
from django.conf import settings
from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger(__name__)

FUNDS_PATH = "/api/paper/funds"
MANDATES_PATH = "/api/paper/mandates"
HEALTH_PATH = "/health"

RETRY_ATTEMPTS = 2  # un GET, deux essais au plus (PRD §6.2)
RETRY_BACKOFF = 0.2  # secondes avant le second essai
CONNECT_TIMEOUT = 2  # secondes pour ouvrir la connexion (la lecture a son propre délai)

ModelT = TypeVar("ModelT", bound=BaseModel)


# --- Erreurs ----------------------------------------------------------------


class ApiError(Exception):
    """Réponse ou panne de l'API : la base commune des erreurs typées ci-dessous."""

    def __init__(self, message: str, *, status_code: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class ApiUnavailable(ApiError):
    """Réseau coupé, délai dépassé ou 5xx : l'API n'a pas répondu ce qu'il fallait."""


class ApiUnauthorized(ApiError):
    """401/403 : token absent ou faux, ou routes `--write` non montées côté API."""


class ApiNotFound(ApiError):
    """404 : fonds (ou session) inconnu de l'API."""


class ApiConflict(ApiError):
    """409 : l'état du fonds refuse l'action (« rien à faire »)."""


class ApiValidation(ApiError):
    """422 : la requête a été refusée par le schéma — le pourquoi est dans `detail`."""


# --- Schémas (miroir de `hedge_fund/api/schemas.py`) -------------------------


class FundSummary(BaseModel):
    """Un fonds paper déployé, tel que `GET /api/paper/funds` le liste.

    `extra="ignore"` : l'API peut élargir son contrat (`Envelope`) sans casser la sync ;
    on ne garde que ce que les modèles Django savent écrire.
    """

    model_config = ConfigDict(extra="ignore")

    name: str
    mandate: str = ""
    universe: list[str] = Field(default_factory=list)
    cadence: str = ""
    capital: float = 0.0
    created: str = ""
    sessions: int = 0
    last_session: str | None = None
    nav: float | None = None
    halted: str | None = None
    running: bool = False


class FundsResponse(BaseModel):
    """`GET /api/paper/funds` : la racine des fonds et la liste."""

    model_config = ConfigDict(extra="ignore")

    root: str = ""
    funds: list[FundSummary] = Field(default_factory=list)


class FundDetail(FundSummary):
    """`GET /api/paper/funds/{name}` : le fonds entier — mandat déployé, dernier
    enregistrement, décision en attente."""

    deployed: dict[str, Any] = Field(default_factory=dict)
    latest: dict[str, Any] | None = None
    pending: dict[str, float] | None = None


class LedgerPoint(BaseModel):
    """Une session du ledger : le livre après la clôture, ses marks, sa place dans la chaîne."""

    model_config = ConfigDict(extra="ignore")

    session: str
    nav: float
    cash: float
    benchmark: str
    benchmark_close: float
    rebalance: bool = False
    positions: dict[str, int] = Field(default_factory=dict)
    marks: dict[str, float] = Field(default_factory=dict)
    prev_hash: str | None = None
    hash: str = ""


class LedgerResponse(BaseModel):
    """`GET /api/paper/funds/{name}/ledger?since=` : la chaîne, de la plus ancienne
    session à la plus récente (`since` est inclusif côté API)."""

    model_config = ConfigDict(extra="ignore")

    name: str = ""
    count: int = 0
    points: list[LedgerPoint] = Field(default_factory=list)


class MandateEntry(BaseModel):
    """Un mandate enregistré côté API : sa définition (le YAML en JSON), ou pourquoi il ne
    se charge pas (`error`). `spec` est gardé tel quel — le formulaire de déploiement
    l'affiche, rien ici ne l'interprète."""

    model_config = ConfigDict(extra="ignore")

    name: str
    path: str = ""
    spec: dict[str, Any] | None = None
    error: str | None = None


class MandatesResponse(BaseModel):
    """`GET /api/paper/mandates` : la racine des mandates et la liste."""

    model_config = ConfigDict(extra="ignore")

    root: str = ""
    mandates: list[MandateEntry] = Field(default_factory=list)


class TickResponse(BaseModel):
    """`POST /api/paper/funds/{name}/tick` : le fonds après le tick, et la session écrite
    (`SessionRecord` brut, gardé tel quel — l'UI n'en lit que `session` et `nav`)."""

    model_config = ConfigDict(extra="ignore")

    fund: FundSummary
    record: dict[str, Any] = Field(default_factory=dict)


# --- Client -----------------------------------------------------------------


class HedgeFundClient:
    """Le client HTTP de l'API : `with HedgeFundClient() as api: api.get_ledger(name)`.

    Le `httpx.Client` porte le `base_url` et l'en-tête `Authorization: Bearer …` : le
    token ne passe jamais par les URL (il finirait dans les journaux d'accès).
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = (base_url or settings.HEDGE_FUND_API_URL).rstrip("/")
        self.token = settings.HEDGE_FUND_API_TOKEN if token is None else token
        self.timeout = settings.HEDGE_FUND_API_TIMEOUT if timeout is None else timeout
        if not self.token:
            raise ApiUnauthorized("HEDGE_FUND_API_TOKEN n'est pas configuré : l'API refusera l'appel (401).")
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=httpx.Timeout(self.timeout, connect=CONNECT_TIMEOUT),
        )

    def __enter__(self) -> HedgeFundClient:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Ferme la connexion (le client n'est pas réutilisable après)."""
        self._client.close()

    # -- lectures (PRD §6.2) ------------------------------------------------

    def health(self) -> dict[str, Any]:
        """`GET /health` — l'état de l'API : statut, racine des fonds, compteurs."""
        return self._get(HEALTH_PATH).json()

    def list_funds(self) -> list[FundSummary]:
        """Les fonds déployés côté API (`GET /api/paper/funds`)."""
        return self._payload(self._get(FUNDS_PATH), FundsResponse).funds

    def get_fund(self, name: str) -> FundDetail:
        """Un fonds entier (`GET /api/paper/funds/{name}`)."""
        return self._payload(self._get(f"{FUNDS_PATH}/{_slug(name)}"), FundDetail)

    def get_ledger(self, name: str, since: str | None = None) -> LedgerResponse:
        """La chaîne d'un fonds (`GET …/{name}/ledger`), à partir de `since` inclus."""
        params = {"since": since} if since else None
        return self._payload(self._get(f"{FUNDS_PATH}/{_slug(name)}/ledger", params=params), LedgerResponse)

    def list_mandates(self) -> list[MandateEntry]:
        """Les mandates enregistrés (`GET /api/paper/mandates`) — les définitions déployables."""
        return self._payload(self._get(MANDATES_PATH), MandatesResponse).mandates

    # -- écritures (PRD §5.1.3 — routes `--write` de l'API) -----------------

    def tick(self, name: str, *, session: str | None = None, again: bool = False) -> TickResponse:
        """Avance le fonds d'une session (`POST …/{name}/tick`).

        `409` (`ApiConflict`) quand rien n'est dû : c'est la réponse normale d'un fonds
        déjà à jour, pas une panne. Le corps est vide par défaut — l'API prend alors la
        prochaine séance non enregistrée.
        """
        body: dict[str, Any] = {}
        if session:
            body["session"] = session
        if again:
            body["again"] = True
        path = f"{FUNDS_PATH}/{_slug(name)}/tick"
        return self._payload(self._post(path, json=body or None), TickResponse)

    def halt_fund(self, name: str, reason: str) -> FundSummary:
        """Met le kill-switch (`POST …/{name}/halt`) : les ticks refusent de trader."""
        path = f"{FUNDS_PATH}/{_slug(name)}/halt"
        return self._payload(self._post(path, json={"reason": reason}), FundSummary)

    def resume_fund(self, name: str) -> FundSummary:
        """Lève le kill-switch (`POST …/{name}/resume`) : le fonds peut retrader."""
        return self._payload(self._post(f"{FUNDS_PATH}/{_slug(name)}/resume"), FundSummary)

    def deploy_fund(self, name: str, mandate: str, universe: list[str]) -> FundDetail:
        """Déploie un mandate à un univers (`POST /api/paper/funds`) — jamais rejoué.

        `mandate` est le **nom** d'un mandate enregistré (`list_mandates`), jamais un chemin :
        le serveur ne lit pas un fichier choisi par l'appelant. `404` = mandate inconnu,
        `409` = un fonds de ce nom existe déjà, `422` = nom ou univers refusé.
        """
        body = {"name": name, "mandate": mandate, "universe": list(universe)}
        return self._payload(self._post(FUNDS_PATH, json=body), FundDetail)

    # -- interne ------------------------------------------------------------

    def _post(self, path: str, *, json: dict[str, Any] | None = None) -> httpx.Response:
        """POST sans second essai : une écriture ne se rejoue pas d'elle-même."""
        try:
            response = self._client.post(path, json=json)
        except httpx.HTTPError as exc:  # réseau coupé, délai dépassé, DNS…
            raise ApiUnavailable(f"API injoignable : {exc}") from exc
        return self._checked(response)

    def _get(self, path: str, *, params: dict[str, str] | None = None) -> httpx.Response:
        """GET avec deux essais au plus, sur panne réseau ou 5xx seulement."""
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            retry_left = attempt < RETRY_ATTEMPTS
            try:
                response = self._client.get(path, params=params)
            except httpx.HTTPError as exc:  # délai dépassé, connexion refusée, DNS…
                if retry_left:
                    logger.warning(
                        "API %s injoignable (essai %s/%s) : %s", path, attempt, RETRY_ATTEMPTS, exc
                    )
                    time.sleep(RETRY_BACKOFF * attempt)
                    continue
                raise ApiUnavailable(f"API injoignable : {exc}") from exc
            if response.status_code >= 500 and retry_left:
                logger.warning(
                    "API %s → %s (essai %s/%s)", path, response.status_code, attempt, RETRY_ATTEMPTS
                )
                time.sleep(RETRY_BACKOFF * attempt)
                continue
            return self._checked(response)
        raise ApiUnavailable(f"API injoignable : {path}")  # pragma: no cover - la boucle sort plus haut

    @staticmethod
    def _checked(response: httpx.Response) -> httpx.Response:
        """Renvoie la réponse si elle est un succès, lève l'erreur typée sinon."""
        if response.is_success:
            return response
        code = response.status_code
        detail = _detail(response)
        message = detail or f"l'API a répondu {code}"
        if code in (401, 403):
            raise ApiUnauthorized(message, status_code=code, detail=detail)
        if code == 404:
            raise ApiNotFound(message, status_code=code, detail=detail)
        if code == 409:
            raise ApiConflict(message, status_code=code, detail=detail)
        if code == 422:
            raise ApiValidation(message, status_code=code, detail=detail)
        if code >= 500:
            raise ApiUnavailable(message, status_code=code, detail=detail)
        raise ApiError(message, status_code=code, detail=detail)

    @staticmethod
    def _payload(response: httpx.Response, model: type[ModelT]) -> ModelT:
        """Valide le corps JSON contre le schéma ; un corps illisible est une `ApiError`."""
        try:
            return model.model_validate(response.json())
        except (ValueError, ValidationError) as exc:
            path = response.request.url.path
            raise ApiError(f"Réponse illisible de l'API pour {path} : {exc}") from exc


def _slug(name: str) -> str:
    """Le nom du fonds tel qu'il entre dans un chemin (un slug, jamais une traversée)."""
    return quote(name, safe="")


def _detail(response: httpx.Response) -> str:
    """Le message de l'API : `detail` (chaîne, ou liste de messages d'un 422), texte à défaut."""
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:200]
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail", "")
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):  # 422 FastAPI : [{loc, msg, type}, …]
        return "; ".join(
            str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail
        )
    return ""
