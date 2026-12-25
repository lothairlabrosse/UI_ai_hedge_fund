"""Client de l'API ai-hedge-fund (PRD §6.2) : schémas, Bearer, erreurs typées, réessais.

Aucun serveur n'est lancé : `respx` intercepte httpx et rend les réponses du moteur
(`hedge_fund/api/schemas.py`) telles qu'elles sortent de FastAPI.
"""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest
import respx

from apps.portfolios import api_client
from apps.portfolios.api_client import (
    ApiConflict,
    ApiError,
    ApiNotFound,
    ApiUnauthorized,
    ApiUnavailable,
    ApiValidation,
    HedgeFundClient,
)

API = "http://api.test"
TOKEN = "jeton-de-test-000"
NAME = "momentum-cac40"


def fund_row(**overrides) -> dict:
    """Une ligne de `GET /api/paper/funds`, telle que le moteur l'écrit."""
    row = {
        "name": NAME,
        "mandate": "momentum",
        "universe": ["AI.PA", "MC.PA"],
        "cadence": "weekly",
        "capital": 100000.0,
        "created": "2026-01-05T09:00:00",
        "sessions": 2,
        "last_session": "2026-01-12",
        "nav": 101250.5,
        "halted": None,
        "running": False,
    }
    row.update(overrides)
    return row


def chain(sessions: list[str], *, name: str = NAME, broken_at: str | None = None) -> dict:
    """Un ledger chaîné : le `prev_hash` d'un point est le `hash` du précédent."""
    points = []
    previous = None
    for index, session in enumerate(sessions):
        digest = hashlib.sha256(f"{name}:{session}".encode()).hexdigest()
        points.append(
            {
                "session": session,
                "nav": 100000.0 + index * 1250.0,
                "cash": 40000.0,
                "benchmark": "CAC40",
                "benchmark_close": 7500.0 + index,
                "rebalance": index == 0,
                "positions": {"AI.PA": 10},
                "marks": {"AI.PA": 150.0},
                "prev_hash": "0" * 64 if session == broken_at else previous,
                "hash": digest,
            }
        )
        previous = digest
    return {"name": name, "count": len(points), "points": points}


@pytest.fixture
def api(monkeypatch):
    """Un client branché sur une API de test, sans dormir pour de vrai entre deux essais."""
    monkeypatch.setattr(api_client.time, "sleep", lambda _seconds: None)
    with HedgeFundClient(base_url=API, token=TOKEN, timeout=1) as client:
        yield client


# --- Lectures ---------------------------------------------------------------


@respx.mock
def test_every_call_carries_the_bearer_token(api):
    route = respx.get(f"{API}/api/paper/funds").respond(200, json={"root": "/srv", "funds": []})

    assert api.list_funds() == []
    assert route.calls.last.request.headers["authorization"] == f"Bearer {TOKEN}"


@respx.mock
def test_list_funds_parses_each_row(api):
    respx.get(f"{API}/api/paper/funds").respond(200, json={"root": "/srv", "funds": [fund_row()]})

    funds = api.list_funds()

    assert [fund.name for fund in funds] == [NAME]
    assert funds[0].universe == ["AI.PA", "MC.PA"]
    assert funds[0].capital == 100000.0
    assert funds[0].sessions == 2 and funds[0].last_session == "2026-01-12"
    assert funds[0].halted is None and funds[0].running is False


@respx.mock
def test_get_fund_returns_the_whole_detail(api):
    payload = fund_row(
        deployed={"spec": {"name": "momentum"}}, latest={"nav": 101250.5}, pending={"AI.PA": 0.4}
    )
    payload["future_field"] = "l'API peut élargir son contrat"
    respx.get(f"{API}/api/paper/funds/{NAME}").respond(200, json=payload)

    fund = api.get_fund(NAME)

    assert fund.deployed == {"spec": {"name": "momentum"}}
    assert fund.latest == {"nav": 101250.5}
    assert fund.pending == {"AI.PA": 0.4}


@respx.mock
def test_get_ledger_sends_since_and_parses_the_points(api):
    route = respx.get(f"{API}/api/paper/funds/{NAME}/ledger").respond(
        200, json=chain(["2026-01-12", "2026-01-19"])
    )

    ledger = api.get_ledger(NAME, since="2026-01-12")

    assert route.calls.last.request.url.params["since"] == "2026-01-12"
    assert ledger.count == 2
    assert [point.session for point in ledger.points] == ["2026-01-12", "2026-01-19"]
    first = ledger.points[0]
    assert first.nav == 100000.0 and first.benchmark == "CAC40" and first.rebalance is True
    assert first.positions == {"AI.PA": 10} and first.marks == {"AI.PA": 150.0}
    assert first.prev_hash is None and len(first.hash) == 64


@respx.mock
def test_without_since_the_whole_chain_is_asked(api):
    route = respx.get(f"{API}/api/paper/funds/{NAME}/ledger").respond(200, json=chain(["2026-01-12"]))

    api.get_ledger(NAME)

    assert "since" not in route.calls.last.request.url.params


@respx.mock
def test_health_reads_the_api_status(api):
    respx.get(f"{API}/health").respond(200, json={"status": "ok", "root": "/srv", "sessions": 3})

    assert api.health()["status"] == "ok"


# --- Erreurs typées ---------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (401, "the write routes need a bearer token", ApiUnauthorized),
        (403, "forbidden", ApiUnauthorized),
        (404, f"no paper fund named {NAME!r}", ApiNotFound),
        (409, "nothing to do: no session is due", ApiConflict),
        (422, [{"loc": ["body", "name"], "msg": "field required", "type": "missing"}], ApiValidation),
    ],
)
@respx.mock
def test_http_refusals_become_typed_exceptions(api, status, detail, expected):
    respx.get(f"{API}/api/paper/funds").respond(status, json={"detail": detail})

    with pytest.raises(expected) as caught:
        api.list_funds()

    assert caught.value.status_code == status


@respx.mock
def test_a_422_keeps_the_field_messages_as_its_text(api):
    payload = {"detail": [{"loc": ["body", "name"], "msg": "field required", "type": "missing"}]}
    respx.get(f"{API}/api/paper/funds").respond(422, json=payload)

    with pytest.raises(ApiValidation) as caught:
        api.list_funds()

    assert "field required" in str(caught.value)


@respx.mock
def test_a_404_message_is_the_one_the_api_gave(api):
    respx.get(f"{API}/api/paper/funds/{NAME}").respond(404, json={"detail": "no paper fund named 'x'"})

    with pytest.raises(ApiNotFound) as caught:
        api.get_fund(NAME)

    assert str(caught.value) == "no paper fund named 'x'"


@respx.mock
def test_a_5xx_is_tried_twice_then_given_up(api):
    route = respx.get(f"{API}/api/paper/funds").respond(503, text="<html>gateway</html>")

    with pytest.raises(ApiUnavailable) as caught:
        api.list_funds()

    assert route.call_count == 2
    assert caught.value.status_code == 503
    assert "gateway" in str(caught.value)


@respx.mock
def test_a_single_5xx_is_absorbed_by_the_second_attempt(api):
    respx.get(f"{API}/api/paper/funds").mock(
        side_effect=[
            httpx.Response(502),
            httpx.Response(200, json={"root": "/srv", "funds": [fund_row()]}),
        ]
    )

    assert [fund.name for fund in api.list_funds()] == [NAME]


@respx.mock
def test_a_network_blip_is_retried(api):
    route = respx.get(f"{API}/api/paper/funds").mock(
        side_effect=[httpx.ConnectError("blip"), httpx.Response(200, json={"root": "", "funds": []})]
    )

    assert api.list_funds() == []
    assert route.call_count == 2


@respx.mock
def test_a_network_error_is_not_retried_forever(api):
    route = respx.get(f"{API}/api/paper/funds").mock(side_effect=httpx.ConnectError("connexion refusée"))

    with pytest.raises(ApiUnavailable) as caught:
        api.list_funds()

    assert route.call_count == 2
    assert "injoignable" in str(caught.value)


@respx.mock
def test_an_unexpected_body_is_a_plain_api_error(api):
    respx.get(f"{API}/api/paper/funds").respond(200, json=["pas", "un", "objet"])

    with pytest.raises(ApiError) as caught:
        api.list_funds()

    assert type(caught.value) is ApiError  # ni 5xx, ni refus : une réponse illisible
    assert "/api/paper/funds" in str(caught.value)


# --- Configuration ----------------------------------------------------------


def test_a_missing_token_is_refused_before_any_call(settings):
    settings.HEDGE_FUND_API_TOKEN = ""

    with pytest.raises(ApiUnauthorized):
        HedgeFundClient()


def test_the_client_takes_its_defaults_from_the_settings(settings):
    settings.HEDGE_FUND_API_URL = "http://api.interne:9000/"
    settings.HEDGE_FUND_API_TOKEN = "jeton-des-reglages"
    settings.HEDGE_FUND_API_TIMEOUT = 7

    with HedgeFundClient() as client:
        assert client.base_url == "http://api.interne:9000"
        assert client.token == "jeton-des-reglages"
        assert client.timeout == 7


def test_a_fund_name_cannot_walk_out_of_its_path():
    assert api_client._slug("../etc/passwd") == "..%2Fetc%2Fpasswd"


# --- Écritures (PRD §5.1.3 — routes `--write` de l'API) ---------------------


def tick_payload(session: str = "2026-01-19") -> dict:
    """`POST …/tick` : le fonds après le tick et la `SessionRecord` écrite."""
    return {
        "fund": fund_row(sessions=3, last_session=session, nav=102500.0),
        "record": {"session": session, "nav": 102500.0, "hash": "a" * 64},
    }


@respx.mock
def test_tick_posts_an_empty_body_and_reads_the_session(api):
    """Sans corps, l'API prend la prochaine séance non enregistrée ; `record` arrive brut."""
    route = respx.post(f"{API}/api/paper/funds/{NAME}/tick").respond(200, json=tick_payload())

    answer = api.tick(NAME)

    assert answer.fund.sessions == 3 and answer.fund.last_session == "2026-01-19"
    assert answer.record["session"] == "2026-01-19"
    request = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.content == b""


@respx.mock
def test_tick_can_ask_for_a_session_and_a_replay(api):
    route = respx.post(f"{API}/api/paper/funds/{NAME}/tick").respond(200, json=tick_payload())

    api.tick(NAME, session="2026-01-19", again=True)

    assert json.loads(route.calls.last.request.content) == {"session": "2026-01-19", "again": True}


@respx.mock
def test_a_409_on_tick_is_a_conflict_and_keeps_the_api_reason(api):
    """Rien de dû : un `409` typé, que le job traduit en message neutre (pas une panne)."""
    respx.post(f"{API}/api/paper/funds/{NAME}/tick").respond(409, json={"detail": "aucune session due"})

    with pytest.raises(ApiConflict) as caught:
        api.tick(NAME)

    assert "aucune session due" in str(caught.value)


@respx.mock
def test_halt_posts_the_reason_and_resume_posts_nothing(api):
    """`halt` envoie la raison (elle se relit dans `halted`) ; `resume` n'a rien à dire."""
    halt = respx.post(f"{API}/api/paper/funds/{NAME}/halt").respond(
        200, json=fund_row(halted="drawdown -8 %")
    )
    resume = respx.post(f"{API}/api/paper/funds/{NAME}/resume").respond(200, json=fund_row(halted=None))

    assert api.halt_fund(NAME, "drawdown -8 %").halted == "drawdown -8 %"
    assert json.loads(halt.calls.last.request.content) == {"reason": "drawdown -8 %"}
    assert api.resume_fund(NAME).halted is None
    assert resume.calls.last.request.content == b""


@respx.mock
def test_a_write_is_never_replayed_on_a_network_error(api):
    """Réseau coupé sur un POST : aucun second essai — rejouer doublerait la séance."""
    route = respx.post(f"{API}/api/paper/funds/{NAME}/tick").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(ApiUnavailable) as caught:
        api.tick(NAME)

    assert route.call_count == 1  # un GET, lui, aurait été tenté deux fois
    assert "injoignable" in str(caught.value)


@respx.mock
def test_a_5xx_on_a_write_is_not_retried_either(api):
    """Un 503 sur un POST n'est pas rejoué : le worker clôt le job en erreur, l'admin décide."""
    route = respx.post(f"{API}/api/paper/funds/{NAME}/resume").respond(503, json={"detail": "moteur en vrac"})

    with pytest.raises(ApiUnavailable):
        api.resume_fund(NAME)

    assert route.call_count == 1


@respx.mock
def test_a_write_on_a_missing_fund_is_a_404(api):
    respx.post(f"{API}/api/paper/funds/{NAME}/halt").respond(
        404, json={"detail": "fonds inconnu : momentum-cac40"}
    )

    with pytest.raises(ApiNotFound):
        api.halt_fund(NAME, "raison assez longue")


# --- Mandates et déploiement (PRD §5.1.3, §5.1.4) --------------------------


def mandate_row(name: str = "momentum", **overrides) -> dict:
    """Une ligne de `GET /api/paper/mandates` : nom, chemin, définition ou erreur."""
    row = {"name": name, "path": f"/mandates/{name}.yaml", "spec": {"name": name}, "error": None}
    row.update(overrides)
    return row


@respx.mock
def test_list_mandates_parses_each_row_and_keeps_the_broken_ones(api):
    """Un mandate illisible reste listé, avec la raison : le formulaire dit ce qui ne se déploie pas."""
    respx.get(f"{API}/api/paper/mandates").respond(
        200,
        json={
            "root": "/mandates",
            "mandates": [
                mandate_row("momentum"),
                mandate_row("casse", spec=None, error="strategies: field required"),
            ],
        },
    )

    mandates = api.list_mandates()

    assert [entry.name for entry in mandates] == ["momentum", "casse"]
    assert mandates[0].spec == {"name": "momentum"} and mandates[0].error is None
    assert mandates[1].spec is None and "strategies" in mandates[1].error


@respx.mock
def test_deploy_fund_posts_the_name_the_mandate_and_the_universe(api):
    """`POST /api/paper/funds` : le nom du mandate, pas un chemin ; la réponse est le fonds créé."""
    route = respx.post(f"{API}/api/paper/funds").respond(
        201, json={**fund_row(name="momentum-cac40", sessions=0, nav=None, last_session=None), "deployed": {}}
    )

    fund = api.deploy_fund("momentum-cac40", "momentum", ["AI.PA", "MC.PA"])

    assert fund.name == "momentum-cac40" and fund.sessions == 0
    body = json.loads(route.calls.last.request.content)
    assert body == {"name": "momentum-cac40", "mandate": "momentum", "universe": ["AI.PA", "MC.PA"]}
    assert route.calls.last.request.headers["authorization"] == f"Bearer {TOKEN}"


@respx.mock
def test_a_deploy_refusal_keeps_the_api_reason_as_a_typed_error(api):
    """409 fonds déjà déployé, 422 nom refusé, 404 mandate inconnu : trois erreurs typées."""
    respx.post(f"{API}/api/paper/funds").mock(
        side_effect=[
            httpx.Response(409, json={"detail": "paper fund 'x' already exists"}),
            httpx.Response(422, json={"detail": "universe is empty"}),
            httpx.Response(404, json={"detail": "inconnu: no saved mandate"}),
        ]
    )

    with pytest.raises(ApiConflict) as conflict:
        api.deploy_fund("x", "momentum", ["AI.PA"])
    assert "already exists" in str(conflict.value)

    with pytest.raises(ApiValidation) as invalid:
        api.deploy_fund("x", "momentum", [])
    assert "universe" in str(invalid.value)

    with pytest.raises(ApiNotFound):
        api.deploy_fund("x", "inconnu", ["AI.PA"])


@respx.mock
def test_a_deploy_failure_is_not_retried(api):
    """Réseau coupé sur le POST : un seul appel — rejouer pourrait créer deux fois le même fonds."""
    route = respx.post(f"{API}/api/paper/funds").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(ApiUnavailable):
        api.deploy_fund("nouveau", "momentum", ["AI.PA"])

    assert route.call_count == 1
