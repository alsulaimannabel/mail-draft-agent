"""HTTP-Endpunkt fuer Pub/Sub-Push plus Hintergrund-Arbeiter.

Ablauf: Pub/Sub schickt POST /pubsub/push/<geheimer Pfad>. Der Endpunkt prueft
Pfad und (falls konfiguriert) das OIDC-Token von Pub/Sub, legt einen Job in
SQLite an und antwortet sofort mit 204. Ein einzelner Arbeiter-Thread
verarbeitet die Jobs nacheinander (1 vCPU auf dem Server), erneuert taeglich
users.watch und arbeitet die Warteschlange ab.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from .config import Settings
from .store import Store

log = logging.getLogger("mail_agent.server")
MAX_BODY = 64 * 1024


def verify_oidc(auth_header: str, audience: str, email: str, verifier: Callable | None = None) -> bool:
    """Prueft das OIDC-Token, das Pub/Sub im Authorization-Kopf mitschickt."""
    if not auth_header.startswith("Bearer "):
        return False
    token = auth_header[len("Bearer "):].strip()
    try:
        if verifier is None:
            from google.auth.transport.requests import Request
            from google.oauth2 import id_token

            claims = id_token.verify_oauth2_token(token, Request(), audience=audience)
        else:
            claims = verifier(token, audience)
    except Exception as exc:  # noqa: BLE001 (jedes ungueltige Token abweisen)
        log.warning("OIDC-Token abgewiesen: %s", type(exc).__name__)
        return False
    if email and (claims.get("email") != email or not claims.get("email_verified")):
        return False
    return True


def parse_push(body: bytes) -> tuple[str, int | None]:
    """Liest emailAddress und historyId aus einer Pub/Sub-Push-Nachricht."""
    envelope = json.loads(body.decode("utf-8"))
    data_b64 = envelope["message"]["data"]
    data = json.loads(base64.b64decode(data_b64).decode("utf-8"))
    history = data.get("historyId")
    return str(data["emailAddress"]).lower(), int(history) if history is not None else None


def make_handler(settings: Settings, store: Store, wake: threading.Event,
                 oidc_verifier: Callable | None = None) -> type[BaseHTTPRequestHandler]:
    known = {a.email for a in settings.accounts}
    push_prefix = "/pubsub/push/"

    class Handler(BaseHTTPRequestHandler):
        server_version = "mail-agent"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # keine Pfade (Geheimnis) loggen
            return

        def _reply(self, code: int, payload: dict | None = None) -> None:
            data = json.dumps(payload).encode("utf-8") if payload is not None else b""
            self.send_response(code)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if data:
                self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._reply(200, {"ok": True})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self.path.startswith(push_prefix):
                self._reply(404, {"error": "not found"})
                return
            secret = self.path[len(push_prefix):].split("?", 1)[0]
            if not settings.push_secret or not hmac.compare_digest(
                secret.encode(), settings.push_secret.encode()
            ):
                self._reply(403, {"error": "forbidden"})
                return
            if settings.oidc_audience and not verify_oidc(
                self.headers.get("Authorization", ""), settings.oidc_audience,
                settings.oidc_email, oidc_verifier,
            ):
                self._reply(401, {"error": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > MAX_BODY:
                self._reply(400, {"error": "bad request"})
                return
            try:
                email, history_id = parse_push(self.rfile.read(length))
            except (ValueError, KeyError, TypeError):
                self._reply(400, {"error": "bad request"})
                return
            if email not in known:
                log.warning("Push fuer unbekanntes Konto, bestaetigt und ignoriert")
                self._reply(204)
                return
            store.add_job(email, history_id)
            wake.set()
            self._reply(204)

    return Handler


class Worker(threading.Thread):
    """Ein Arbeiter: Jobs, Warteschlange und taegliche Watch-Erneuerung."""

    def __init__(self, settings: Settings, store: Store, verarbeiter: Any,
                 watch_renew: Callable[[], None] | None, wake: threading.Event) -> None:
        super().__init__(daemon=True, name="mail-agent-worker")
        self.settings = settings
        self.store = store
        self.verarbeiter = verarbeiter
        self.watch_renew = watch_renew
        self.wake = wake
        self.stop_event = threading.Event()
        self._last_watch = 0.0
        self._last_queue = 0.0

    def tick(self) -> None:
        now = time.time()
        if self.watch_renew and now - self._last_watch >= self.settings.watch_intervall_stunden * 3600:
            self._last_watch = now
            try:
                self.watch_renew()
            except Exception as exc:  # noqa: BLE001
                log.error("Watch-Erneuerung fehlgeschlagen: %s", type(exc).__name__)
                self._last_watch = now - self.settings.watch_intervall_stunden * 3600 + 900
        job = self.store.next_job()
        while job is not None:
            job_id, account = job
            try:
                self.verarbeiter.sync_account(account)
            except Exception as exc:  # noqa: BLE001
                log.error("Sync fehlgeschlagen (%s), Job bleibt offen", type(exc).__name__)
                return
            self.store.finish_jobs_for(account, job_id)
            job = self.store.next_job()
        if now - self._last_queue >= self.settings.queue_intervall_minuten * 60:
            self._last_queue = now
            try:
                self.verarbeiter.retry_queue()
            except Exception as exc:  # noqa: BLE001
                log.error("Warteschlange fehlgeschlagen: %s", type(exc).__name__)

    def run(self) -> None:
        recovered = self.store.recover_stale()
        if recovered:
            log.warning("%d haengende Mails zurueck in die Warteschlange", recovered)
        while not self.stop_event.is_set():
            self.tick()
            self.wake.wait(timeout=60)
            self.wake.clear()


def serve(settings: Settings, store: Store, verarbeiter: Any,
          watch_renew: Callable[[], None] | None, host: str = "0.0.0.0") -> None:
    wake = threading.Event()
    worker = Worker(settings, store, verarbeiter, watch_renew, wake)
    worker.start()
    httpd = ThreadingHTTPServer((host, settings.port), make_handler(settings, store, wake))
    log.info("Mail-Agent lauscht auf Port %s", settings.port)
    try:
        httpd.serve_forever()
    finally:
        worker.stop_event.set()
        wake.set()
