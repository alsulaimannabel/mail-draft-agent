"""KI-Anbindung.

Hauptweg: Claude Code CLI im Headless-Modus (`claude -p`) ueber des Inhabers Abo.
Auf dem Server authentifiziert sich die CLI ueber die Umgebungsvariable
CLAUDE_CODE_OAUTH_TOKEN (erzeugt mit `claude setup-token`, ein Jahr gueltig,
Quelle: https://code.claude.com/docs/en/authentication, Abschnitt
"Generate a long-lived token"). Werkzeuge, Einstellungen und MCP sind aus,
die Mail ist reiner Text.

ANTHROPIC_API_KEY und ANTHROPIC_AUTH_TOKEN werden fuer den CLI-Aufruf
entfernt: sie haetten laut Doku Vorrang vor dem Abo-Token und wuerden sonst
unbemerkt ueber die API abrechnen.

Ausweichweg (standardmaessig AUS): Anthropic-API mit hartem Monatsdeckel.
Ist das Abo-Limit erreicht und kein Ausweichweg aktiv, bleibt die Mail in
der Warteschlange. Kein Gratis-Anbieter: Mails enthalten Personendaten.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Protocol

log = logging.getLogger("mail_agent.llm")

# Variablen, die an die CLI weitergereicht werden duerfen (alles andere nicht)
_PASS_ENV = (
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ", "TMPDIR",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE",
)
_LIMIT_WORDS = ("usage limit", "rate limit", "limit reached", "limit exceeded", "hit your limit",
                "out of extra usage", "quota", "too many requests", "overloaded")


class LimitReachedError(RuntimeError):
    """Abo- oder API-Limit erreicht: spaeter erneut versuchen."""

    def __init__(self, message: str, retry_after_s: float) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class AnmeldungFehltError(LimitReachedError):
    """CLI nicht angemeldet oder Token abgelaufen: Mails warten, bis der Inhaber den Token erneuert."""


_AUTH_WORDS = ("not logged in", "please run /login", "login expired", "invalid api key",
               "authentication_error", "oauth token has expired", "invalid bearer token")


def ist_anmeldefehler(text: str) -> bool:
    lowered = (text or "").lower()
    return any(word in lowered for word in _AUTH_WORDS)


class LlmError(RuntimeError):
    """Sonstiger Fehler der KI (wird mit Backoff wiederholt)."""


class LlmBackend(Protocol):
    name: str

    def run(self, system: str, prompt: str, schema: dict) -> dict: ...


def cli_env(source: dict[str, str] | None = None) -> dict[str, str]:
    """Minimale Umgebung fuer die CLI, ohne API-Schluessel."""
    source = dict(os.environ if source is None else source)
    env = {k: v for k, v in source.items() if k in _PASS_ENV}
    env["DISABLE_AUTOUPDATER"] = "1"
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["DISABLE_TELEMETRY"] = "1"
    return env


def ist_limit(text: str, status: Any) -> bool:
    if status in (429, 529, "429", "529"):
        return True
    lowered = (text or "").lower()
    return any(word in lowered for word in _LIMIT_WORDS)


class ClaudeCliBackend:
    """claude -p mit strukturierter JSON-Ausgabe."""

    name = "claude_cli"

    def __init__(
        self,
        binary: str = "claude",
        model: str = "sonnet",
        timeout_s: int = 240,
        limit_retry_s: float = 1800,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ) -> None:
        self.binary = binary
        self.model = model
        self.timeout_s = timeout_s
        self.limit_retry_s = limit_retry_s
        self.runner = runner

    def command(self, system: str, schema: dict) -> list[str]:
        return [
            self.binary, "-p",
            "--model", self.model,
            "--output-format", "json",
            "--tools", "",
            "--setting-sources", "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--system-prompt", system,
            "--json-schema", json.dumps(schema, ensure_ascii=False),
        ]

    def run(self, system: str, prompt: str, schema: dict) -> dict:
        with tempfile.TemporaryDirectory(prefix="ma-") as workdir:
            try:
                proc = self.runner(
                    self.command(system, schema),
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                    env=cli_env(),
                    cwd=workdir,
                )
            except subprocess.TimeoutExpired as exc:
                raise LlmError("Zeitueberschreitung der CLI") from exc
        stdout = (proc.stdout or "").strip()
        try:
            data = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            data = {}
        if not data:
            stderr = (proc.stderr or "")[-300:]
            if ist_limit(stderr, None):
                raise LimitReachedError("Abo-Limit (stderr)", self.limit_retry_s)
            raise LlmError(f"CLI ohne JSON, Code {proc.returncode}")
        if data.get("is_error") or data.get("subtype") not in (None, "success"):
            text = str(data.get("result", ""))
            if ist_anmeldefehler(text):
                raise AnmeldungFehltError("Claude-CLI nicht angemeldet (CLAUDE_CODE_OAUTH_TOKEN pruefen)", 3600)
            if ist_limit(text, data.get("api_error_status")):
                raise LimitReachedError("Abo-Limit erreicht", self.limit_retry_s)
            raise LlmError(f"CLI-Fehler: {data.get('subtype')} {data.get('api_error_status')}")
        output = data.get("structured_output")
        if not isinstance(output, dict):
            try:
                output = json.loads(data.get("result", ""))
            except (TypeError, json.JSONDecodeError) as exc:
                raise LlmError("Antwort ist kein JSON") from exc
        return output


def _month() -> str:
    return time.strftime("%Y-%m")


class AnthropicApiBackend:
    """Anthropic Messages API mit hartem Monatsdeckel in EUR (standardmaessig aus)."""

    name = "anthropic_api"
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(
        self,
        api_key: str,
        model: str,
        store: Any,
        cap_eur: float,
        price_in_usd_mtok: float,
        price_out_usd_mtok: float,
        eur_per_usd: float,
        max_tokens: int = 2000,
        opener: Callable[..., Any] = urllib.request.urlopen,
        month: Callable[[], str] = _month,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.store = store
        self.cap_eur = cap_eur
        self.price_in = price_in_usd_mtok
        self.price_out = price_out_usd_mtok
        self.eur_per_usd = eur_per_usd
        self.max_tokens = max_tokens
        self.opener = opener
        self.month = month

    def kosten_eur(self, input_tokens: int, output_tokens: int) -> float:
        usd = input_tokens / 1e6 * self.price_in + output_tokens / 1e6 * self.price_out
        return usd * self.eur_per_usd

    def run(self, system: str, prompt: str, schema: dict) -> dict:
        month = self.month()
        spent = self.store.api_spent_eur(month)
        # Vorab-Schaetzung: grob 1 Token je 3 Zeichen, plus volle Ausgabe
        estimate = self.kosten_eur((len(system) + len(prompt)) // 3 + 500, self.max_tokens)
        if spent + estimate > self.cap_eur:
            raise LimitReachedError(f"API-Monatsdeckel {self.cap_eur} EUR erreicht", 6 * 3600)
        payload = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "tools": [{"name": "ergebnis", "description": "Ergebnis der Mail-Analyse",
                       "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": "ergebnis"},
        }
        request = urllib.request.Request(
            self.URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )
        try:
            with self.opener(request, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 529):
                raise LimitReachedError("API ausgelastet", 900) from exc
            raise LlmError(f"API-Fehler {exc.code}") from exc
        usage = data.get("usage", {})
        cost = self.kosten_eur(
            int(usage.get("input_tokens", 0)) + int(usage.get("cache_creation_input_tokens", 0)),
            int(usage.get("output_tokens", 0)),
        )
        self.store.add_api_spent(month, cost)
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                return dict(block.get("input", {}))
        raise LlmError("API-Antwort ohne Ergebnis")


class LlmRouter:
    """Erst das Abo, bei Limit optional die API, sonst Warteschlange."""

    def __init__(self, primary: LlmBackend, fallback: LlmBackend | None = None) -> None:
        self.primary = primary
        self.fallback = fallback

    def run(self, system: str, prompt: str, schema: dict) -> dict:
        try:
            return self.primary.run(system, prompt, schema)
        except LimitReachedError:
            if self.fallback is None:
                raise
            log.warning("Abo-Limit erreicht, Ausweichweg %s", self.fallback.name)
            return self.fallback.run(system, prompt, schema)
