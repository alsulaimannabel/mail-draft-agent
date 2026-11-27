"""KI-Anbindung: CLI-Aufruf ohne Werkzeuge und ohne API-Schluessel, Limit-Erkennung, API-Deckel."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from mail_agent.llm import (
    AnmeldungFehltError,
    AnthropicApiBackend,
    ClaudeCliBackend,
    LimitReachedError,
    LlmError,
    LlmRouter,
    cli_env,
)
from mail_agent.store import Store


class Runner:
    def __init__(self, stdout: str, code: int = 0, stderr: str = "") -> None:
        self.stdout, self.code, self.stderr = stdout, code, stderr
        self.kwargs: dict = {}
        self.cmd: list[str] = []

    def __call__(self, cmd, **kwargs):
        self.cmd, self.kwargs = cmd, kwargs
        return subprocess.CompletedProcess(cmd, self.code, self.stdout, self.stderr)


def ok_output(payload: dict) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": False,
                       "result": json.dumps(payload), "structured_output": payload})


def test_cli_ohne_werkzeuge_und_mit_schema(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-nicht-verwenden")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "x")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "abo-token")
    runner = Runner(ok_output({"antwort_noetig": False}))
    backend = ClaudeCliBackend(model="haiku", runner=runner)
    assert backend.run("sys", "prompt", {"type": "object"}) == {"antwort_noetig": False}
    cmd = runner.cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert "--bare" not in cmd  # --bare liest CLAUDE_CODE_OAUTH_TOKEN nicht (Doku)
    assert cmd[cmd.index("--model") + 1] == "haiku"
    env = runner.kwargs["env"]
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "abo-token"
    assert runner.kwargs["input"] == "prompt"  # Mail per stdin, nicht in der Prozessliste


def test_cli_env_laesst_nur_freigegebenes_durch():
    env = cli_env({"PATH": "/bin", "SECRET_X": "1", "ANTHROPIC_API_KEY": "k", "MA_PUSH_SECRET": "s"})
    assert env["PATH"] == "/bin" and "SECRET_X" not in env and "MA_PUSH_SECRET" not in env


def test_cli_limit_wird_erkannt():
    out = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                      "result": "Claude AI usage limit reached|1761901200", "api_error_status": None})
    with pytest.raises(LimitReachedError):
        ClaudeCliBackend(runner=Runner(out)).run("s", "p", {})
    out429 = json.dumps({"subtype": "error_during_execution", "is_error": True, "result": "x",
                         "api_error_status": 429})
    with pytest.raises(LimitReachedError):
        ClaudeCliBackend(runner=Runner(out429)).run("s", "p", {})


def test_cli_sonstiger_fehler():
    with pytest.raises(LlmError):
        ClaudeCliBackend(runner=Runner("", code=1, stderr="boom")).run("s", "p", {})
    bad = json.dumps({"subtype": "error_max_turns", "is_error": True, "result": "x"})
    with pytest.raises(LlmError):
        ClaudeCliBackend(runner=Runner(bad)).run("s", "p", {})


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_api_deckel_blockt_vor_dem_aufruf(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.add_api_spent("2026-10", 4.999)
    called = []
    backend = AnthropicApiBackend("k", "m", store, 5.0, 1.0, 5.0, 1.0,
                                  opener=lambda *a, **k: called.append(1), month=lambda: "2026-10")
    with pytest.raises(LimitReachedError):
        backend.run("s", "p", {})
    assert called == []


def test_api_verbrauch_wird_gezaehlt(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    data = {"content": [{"type": "tool_use", "input": {"antwort_noetig": True}}],
            "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}
    backend = AnthropicApiBackend("k", "m", store, 5.0, 1.0, 5.0, 1.0,
                                  opener=lambda *a, **k: FakeResp(json.dumps(data).encode()),
                                  month=lambda: "2026-10")
    assert backend.run("s", "p", {}) == {"antwort_noetig": True}
    assert store.api_spent_eur("2026-10") == pytest.approx(1.0)


class Fixed:
    def __init__(self, result, name="x"):
        self.result, self.name = result, name

    def run(self, *a):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_router_ohne_ausweichweg_wirft_limit():
    with pytest.raises(LimitReachedError):
        LlmRouter(Fixed(LimitReachedError("l", 10))).run("s", "p", {})


def test_router_mit_ausweichweg():
    assert LlmRouter(Fixed(LimitReachedError("l", 10)), Fixed({"ok": 1})).run("s", "p", {}) == {"ok": 1}


def test_fehlende_anmeldung_wartet_statt_fehler():
    out = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                      "result": "Not logged in \u00b7 Please run /login", "api_error_status": None})
    with pytest.raises(AnmeldungFehltError) as info:
        ClaudeCliBackend(runner=Runner(out)).run("s", "p", {})
    assert isinstance(info.value, LimitReachedError)
