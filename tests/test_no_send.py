"""Kein-Senden-Garantie: kein Code-Pfad darf messages.send oder drafts.send ausfuehren."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from google.auth.credentials import AnonymousCredentials
from googleapiclient.discovery import build

from mail_agent.google_guard import ALLOWED_METHODS, GuardedHttpRequest, SendBlockedError, assert_allowed

PACKAGE = Path(__file__).resolve().parents[1] / "mail_agent"


def guarded(api: str = "gmail", version: str = "v1"):
    return build(api, version, credentials=AnonymousCredentials(), requestBuilder=GuardedHttpRequest,
                 static_discovery=True, cache_discovery=False)


def test_messages_send_wird_vor_dem_netz_abgewiesen():
    svc = guarded()
    with pytest.raises(SendBlockedError):
        svc.users().messages().send(userId="me", body={"raw": "eA"})


def test_drafts_send_wird_vor_dem_netz_abgewiesen():
    svc = guarded()
    with pytest.raises(SendBlockedError):
        svc.users().drafts().send(userId="me", body={"id": "r1"})


@pytest.mark.parametrize("method", ["delete", "trash", "modify", "insert", "import_", "batchDelete", "batchModify"])
def test_veraendernde_mail_methoden_sind_gesperrt(method):
    svc = guarded()
    kwargs = {"userId": "me"}
    if method in ("delete", "trash", "modify"):
        kwargs["id"] = "x"
    if method in ("modify", "insert", "import_", "batchDelete", "batchModify"):
        kwargs["body"] = {}
    with pytest.raises(SendBlockedError):
        getattr(svc.users().messages(), method)(**kwargs)


def test_entwuerfe_aendern_oder_loeschen_ist_gesperrt():
    svc = guarded()
    with pytest.raises(SendBlockedError):
        svc.users().drafts().update(userId="me", id="r1", body={})
    with pytest.raises(SendBlockedError):
        svc.users().drafts().delete(userId="me", id="r1")


def test_erlaubte_methoden_lassen_sich_bauen():
    svc = guarded()
    req = svc.users().drafts().create(userId="me", body={"message": {"raw": "eA", "threadId": "t"}})
    assert req.methodId == "gmail.users.drafts.create"
    assert svc.users().history().list(userId="me", startHistoryId="1").methodId == "gmail.users.history.list"
    cal = guarded("calendar", "v3")
    assert cal.events().insert(calendarId="primary", body={}).methodId == "calendar.events.insert"
    with pytest.raises(SendBlockedError):
        cal.events().delete(calendarId="primary", eventId="e1")


def test_url_sperre_greift_auch_ohne_method_id():
    with pytest.raises(SendBlockedError):
        assert_allowed(None, "https://gmail.googleapis.com/gmail/v1/users/me/messages/send?alt=json")
    with pytest.raises(SendBlockedError):
        assert_allowed("gmail.users.drafts.create", "https://x/gmail/v1/users/me/drafts/send")


def test_keine_sendemethode_in_der_freigabeliste():
    assert not any(m.endswith(".send") for m in ALLOWED_METHODS)


def test_quelltext_ruft_nirgends_send_auf():
    pattern = re.compile(r"(messages|drafts)\(\)\s*\.\s*send\s*\(|\.send\(\s*userId", re.MULTILINE)
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not pattern.search(text), f"Senden im Quelltext gefunden: {path.name}"


def test_alle_dienste_werden_mit_sperre_gebaut():
    text = (PACKAGE / "google_clients.py").read_text(encoding="utf-8")
    assert "requestBuilder=GuardedHttpRequest" in text
    for path in PACKAGE.rglob("*.py"):
        if path.name == "google_clients.py":
            continue
        assert "discovery import build" not in path.read_text(encoding="utf-8"), path.name
