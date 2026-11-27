"""SQLite-Zustand und HTTP-Endpunkt."""

from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from conftest import ALSU, settings

from mail_agent import store as st
from mail_agent.server import make_handler, parse_push
from mail_agent.store import Store


def test_claim_nur_einmal(tmp_path):
    store = Store(tmp_path / "db")
    assert store.claim_message(ALSU, "m1")
    assert not store.claim_message(ALSU, "m1")
    store.finish_message(ALSU, "m1", st.ENTWURF)
    assert not store.claim_message(ALSU, "m1")


def test_claim_parallel_nur_ein_gewinner(tmp_path):
    store = Store(tmp_path / "db")
    wins = []
    threads = [threading.Thread(target=lambda: wins.append(store.claim_message(ALSU, "m1"))) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wins.count(True) == 1


def test_warteschlange_faellig(tmp_path):
    store = Store(tmp_path / "db")
    store.claim_message(ALSU, "m1", now=100)
    store.defer_message(ALSU, "m1", retry_at=200, reason="Limit")
    assert not store.claim_message(ALSU, "m1", now=150)
    assert store.due_queue(now=150) == []
    assert store.due_queue(now=250) == [(ALSU, "m1")]
    assert store.claim_message(ALSU, "m1", now=250)
    assert store.get_message(ALSU, "m1").attempts == 2


def test_history_id_nur_vorwaerts(tmp_path):
    store = Store(tmp_path / "db")
    store.set_history_id(ALSU, 100)
    store.set_history_id(ALSU, 90)
    assert store.get_history_id(ALSU) == 100
    store.set_history_id(ALSU, 80, force=True)
    assert store.get_history_id(ALSU) == 80


def test_jobs_werden_zusammengefasst(tmp_path):
    store = Store(tmp_path / "db")
    for h in (1, 2, 3):
        store.add_job(ALSU, h)
    job_id, account = store.next_job()
    store.finish_jobs_for(account, 3)
    assert store.next_job() is None


def push_body(email: str, history: int = 123) -> bytes:
    data = base64.b64encode(json.dumps({"emailAddress": email, "historyId": history}).encode()).decode()
    return json.dumps({"message": {"data": data, "messageId": "1"}, "subscription": "s"}).encode()


def test_parse_push():
    assert parse_push(push_body("Owner@Example.com", 7)) == (ALSU, 7)


@pytest.fixture
def server(tmp_path):
    def start(**kw):
        s = settings(tmp_path, **kw)
        store = Store(s.db_path)
        wake = threading.Event()
        verifier = lambda token, aud: {"email": "push@p.iam.gserviceaccount.com", "email_verified": True} \
            if token == "gut" else (_ for _ in ()).throw(ValueError("schlecht"))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(s, store, wake, verifier))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}", store, wake

    servers: list = []
    yield start
    for httpd in servers:
        httpd.shutdown()


def call(url: str, body: bytes | None = None, headers: dict | None = None) -> int:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_health_und_push(server):
    base, store, wake = server()
    assert call(base + "/health") == 200
    assert call(base + "/pubsub/push/falsch", push_body(ALSU)) == 403
    assert call(base + "/pubsub/push/geheim123", b"kein json") == 400
    assert store.open_jobs() == 0
    assert call(base + "/pubsub/push/geheim123", push_body(ALSU)) == 204
    assert store.open_jobs() == 1 and wake.is_set()
    assert call(base + "/pubsub/push/geheim123", push_body("fremd@example.org")) == 204
    assert store.open_jobs() == 1


def test_ohne_geheimnis_ist_alles_gesperrt(server):
    base, store, _ = server(push_secret="")
    assert call(base + "/pubsub/push/", push_body(ALSU)) == 403


def test_oidc_pflicht(server):
    base, store, _ = server(oidc_audience="https://x/pubsub", oidc_email="push@p.iam.gserviceaccount.com")
    assert call(base + "/pubsub/push/geheim123", push_body(ALSU)) == 401
    assert call(base + "/pubsub/push/geheim123", push_body(ALSU), {"Authorization": "Bearer schlecht"}) == 401
    assert call(base + "/pubsub/push/geheim123", push_body(ALSU), {"Authorization": "Bearer gut"}) == 204
    assert store.open_jobs() == 1


def test_oidc_falsches_dienstkonto(server):
    base, store, _ = server(oidc_audience="a", oidc_email="anderes@p.iam.gserviceaccount.com")
    assert call(base + "/pubsub/push/geheim123", push_body(ALSU), {"Authorization": "Bearer gut"}) == 401
