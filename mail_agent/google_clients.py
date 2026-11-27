"""Gmail- und Kalender-Zugriff ueber die gesicherte Anfrage-Klasse.

Tokens liegen als Dateien (Rechte 600). Nach einer Token-Erneuerung wird die
Datei zurueckgeschrieben, damit der Refresh-Token erhalten bleibt.
"""

from __future__ import annotations

import base64
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .google_guard import GuardedHttpRequest

log = logging.getLogger("mail_agent.google")
_token_lock = threading.Lock()


class HistoryExpiredError(RuntimeError):
    """Die gespeicherte historyId ist zu alt (Gmail antwortet 404)."""


def load_credentials(token_path: str) -> Credentials:
    """Laedt ein OAuth-Token, erneuert es bei Bedarf und schreibt es zurueck."""
    with _token_lock:
        creds = Credentials.from_authorized_user_file(token_path)
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
            tmp = token_path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(creds.to_json())
            os.replace(tmp, token_path)
    return creds


def build_service(api: str, version: str, token_path: str) -> Any:
    """Baut einen Google-Dienst, der nur freigegebene Methoden ausfuehren kann."""
    creds = load_credentials(token_path)
    return build(
        api,
        version,
        credentials=creds,
        requestBuilder=GuardedHttpRequest,
        cache_discovery=False,
        static_discovery=True,
    )


@dataclass
class ThreadState:
    has_draft: bool
    last_from_self: bool
    message_count: int


class GmailOps:
    """Alle Gmail-Operationen des Agenten (nie senden)."""

    def __init__(self, service: Any, email: str, own_addresses: set[str]) -> None:
        self.service = service
        self.email = email
        self.own = own_addresses

    def current_history_id(self) -> int:
        profile = self.service.users().getProfile(userId="me").execute()
        return int(profile["historyId"])

    def watch(self, topic: str) -> tuple[int, int]:
        """Startet bzw. erneuert users.watch. Rueckgabe: (historyId, expiration_ms)."""
        body = {"topicName": topic, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}
        resp = self.service.users().watch(userId="me", body=body).execute()
        return int(resp["historyId"]), int(resp["expiration"])

    def stop(self) -> None:
        self.service.users().stop(userId="me").execute()

    def new_message_ids(self, start_history_id: int) -> tuple[list[str], int]:
        """Neue Mails im Posteingang seit start_history_id.

        Rueckgabe: (Liste der Message-IDs in Reihenfolge, neueste historyId).
        """
        ids: list[str] = []
        seen: set[str] = set()
        latest = start_history_id
        page_token = None
        while True:
            try:
                resp = (
                    self.service.users()
                    .history()
                    .list(
                        userId="me",
                        startHistoryId=str(start_history_id),
                        historyTypes=["messageAdded"],
                        labelId="INBOX",
                        pageToken=page_token,
                    )
                    .execute()
                )
            except HttpError as exc:
                if exc.resp is not None and int(exc.resp.status) == 404:
                    raise HistoryExpiredError(str(start_history_id)) from exc
                raise
            latest = max(latest, int(resp.get("historyId", latest)))
            for record in resp.get("history", []) or []:
                for added in record.get("messagesAdded", []) or []:
                    mid = added.get("message", {}).get("id")
                    if mid and mid not in seen:
                        seen.add(mid)
                        ids.append(mid)
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return ids, latest

    def get_message(self, message_id: str) -> dict | None:
        try:
            return (
                self.service.users()
                .messages()
                .get(userId="me", id=message_id, format="full")
                .execute()
            )
        except HttpError as exc:
            if exc.resp is not None and int(exc.resp.status) == 404:
                return None
            raise

    def thread_state(self, thread_id: str, message_id: str) -> ThreadState:
        """Prueft, ob im Thread schon ein Entwurf liegt oder der Inhaber bereits geantwortet hat."""
        thread = (
            self.service.users()
            .threads()
            .get(userId="me", id=thread_id, format="metadata", metadataHeaders=["From"])
            .execute()
        )
        messages = thread.get("messages", []) or []
        has_draft = any("DRAFT" in (m.get("labelIds") or []) for m in messages)
        last_from_self = False
        after_target = False
        for item in messages:
            if item.get("id") == message_id:
                after_target = True
                continue
            if not after_target or "DRAFT" in (item.get("labelIds") or []):
                continue
            from_value = next(
                (h["value"] for h in item.get("payload", {}).get("headers", []) if h["name"].lower() == "from"),
                "",
            ).lower()
            if any(addr in from_value for addr in self.own) or "SENT" in (item.get("labelIds") or []):
                last_from_self = True
        return ThreadState(has_draft=has_draft, last_from_self=last_from_self, message_count=len(messages))

    def create_draft(self, raw_bytes: bytes, thread_id: str) -> dict:
        raw = base64.urlsafe_b64encode(raw_bytes).decode("ascii")
        body = {"message": {"raw": raw, "threadId": thread_id}}
        return self.service.users().drafts().create(userId="me", body=body).execute()
