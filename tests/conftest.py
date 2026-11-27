"""Gemeinsame Test-Hilfen: Beispielmails, Fake-Gmail, Fake-KI, Fake-Kalender."""

from __future__ import annotations

import base64
import sys
from datetime import datetime
from email import message_from_bytes
from email.policy import default as default_policy
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mail_agent.config import AccountConfig, Settings  # noqa: E402
from mail_agent.google_clients import ThreadState  # noqa: E402

ALSU = "owner@example.com"
SECOND = "second@example.com"
TZ = ZoneInfo("Europe/Berlin")


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def gmail_msg(
    mid: str = "m1",
    thread: str = "t1",
    subject: str = "Frage zu Ihrem Projekt",
    sender: str = "Dr. Anna Beispiel <anna@example.org>",
    to: str = ALSU,
    body: str = "Hallo Herr Muster, haben Sie Zeit für ein Gespräch?",
    labels: tuple[str, ...] = ("INBOX", "CATEGORY_PERSONAL"),
    extra_headers: dict[str, str] | None = None,
    internal_date: datetime | None = None,
) -> dict:
    headers = [
        {"name": "From", "value": sender},
        {"name": "To", "value": to},
        {"name": "Subject", "value": subject},
        {"name": "Date", "value": "Fri, 30 Oct 2026 10:00:00 +0100"},
        {"name": "Message-ID", "value": f"<{mid}@example.org>"},
    ]
    for key, value in (extra_headers or {}).items():
        headers.append({"name": key, "value": value})
    stamp = internal_date or datetime(2026, 10, 30, 10, 0, tzinfo=TZ)
    return {
        "id": mid,
        "threadId": thread,
        "labelIds": list(labels),
        "internalDate": str(int(stamp.timestamp() * 1000)),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": headers,
            "parts": [{"mimeType": "text/plain", "body": {"data": b64(body)}}],
        },
    }


def settings(tmp_path: Path, **kw) -> Settings:
    base = dict(
        data_dir=tmp_path,
        accounts=(
            AccountConfig(email=ALSU, gmail_token="x", official_route=True),
            AccountConfig(email=SECOND, gmail_token="y"),
        ),
        push_secret="geheim123",
        pubsub_topic="projects/p/topics/t",
    )
    base.update(kw)
    return Settings(**base)


class FakeGmail:
    """Ersetzt GmailOps. Zeichnet jeden Aufruf auf."""

    def __init__(self, messages: dict[str, dict], history: list[str] | None = None,
                 thread_state: ThreadState | None = None) -> None:
        self.messages = messages
        self.history = history if history is not None else list(messages)
        self.calls: list[str] = []
        self.drafts: list[dict] = []
        self._thread_state = thread_state or ThreadState(False, False, 1)
        self.history_id = 100

    def current_history_id(self) -> int:
        self.calls.append("getProfile")
        return self.history_id

    def new_message_ids(self, start: int):
        self.calls.append("history.list")
        return list(self.history), start + 10

    def get_message(self, mid: str):
        self.calls.append("messages.get")
        return self.messages.get(mid)

    def thread_state(self, thread_id: str, message_id: str) -> ThreadState:
        self.calls.append("threads.get")
        return self._thread_state

    def create_draft(self, raw_bytes: bytes, thread_id: str) -> dict:
        self.calls.append("drafts.create")
        parsed = message_from_bytes(raw_bytes, policy=default_policy)
        draft = {"id": f"d{len(self.drafts) + 1}", "threadId": thread_id, "msg": parsed}
        self.drafts.append(draft)
        return {"id": draft["id"]}


class FakeLlm:
    def __init__(self, antworten: list) -> None:
        self.antworten = list(antworten)
        self.calls: list[str] = []

    def run(self, system: str, prompt: str, schema: dict) -> dict:
        self.calls.append(prompt)
        item = self.antworten.pop(0) if len(self.antworten) > 1 else self.antworten[0]
        if isinstance(item, Exception):
            raise item
        return item


class FakeCalendarService:
    """Minimaler Ersatz fuer den Google-Kalender-Dienst."""

    def __init__(self, items: list[dict] | None = None) -> None:
        self.items = list(items or [])
        self.inserted: list[dict] = []

    def events(self):
        return self

    def list(self, **kw):
        prop = kw.get("privateExtendedProperty")
        t_min = datetime.fromisoformat(kw["timeMin"])
        t_max = datetime.fromisoformat(kw["timeMax"])

        def overlaps(event: dict) -> bool:
            s, e = event["start"], event["end"]
            if "dateTime" in s:
                es, ee = datetime.fromisoformat(s["dateTime"]), datetime.fromisoformat(e["dateTime"])
            else:
                es = datetime.fromisoformat(s["date"] + "T00:00:00+01:00")
                ee = datetime.fromisoformat(e["date"] + "T00:00:00+01:00")
            return es < t_max and ee > t_min

        result = []
        for event in self.items + self.inserted:
            if prop:
                key = prop.split("=", 1)[1]
                if event.get("extendedProperties", {}).get("private", {}).get("mailAgentKey") != key:
                    continue
            if overlaps(event):
                result.append(event)
        return _Exec({"items": result})

    def insert(self, calendarId: str, body: dict):  # noqa: N803
        event = dict(body, id=f"e{len(self.inserted) + 1}")
        self.inserted.append(event)
        return _Exec(event)


class _Exec:
    def __init__(self, value: dict) -> None:
        self.value = value

    def execute(self) -> dict:
        return self.value


@pytest.fixture
def tmp_settings(tmp_path):
    return settings(tmp_path)
