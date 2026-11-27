"""Kein-Senden-Garantie auf HTTP-Ebene.

Jeder Google-API-Aufruf des Agenten laeuft durch `GuardedHttpRequest`. Erlaubt
sind nur die Methoden in ALLOWED_METHODS. Alles andere, insbesondere
`gmail.users.messages.send` und `gmail.users.drafts.send`, wird schon beim
Bauen der Anfrage abgewiesen, bevor irgendetwas das Netz erreicht.

Wichtig: Der Scope `gmail.compose` wuerde Senden technisch erlauben. Die
Garantie kommt deshalb aus dieser Sperre (plus Tests), nicht aus dem Scope.
"""

from __future__ import annotations

import re
from typing import Any

from googleapiclient.http import HttpRequest

ALLOWED_METHODS = frozenset(
    {
        # Gmail: lesen, beobachten, Entwuerfe anlegen
        "gmail.users.getProfile",
        "gmail.users.watch",
        "gmail.users.stop",
        "gmail.users.history.list",
        "gmail.users.messages.get",
        "gmail.users.messages.list",
        "gmail.users.threads.get",
        "gmail.users.drafts.create",
        "gmail.users.drafts.get",
        "gmail.users.drafts.list",
        "gmail.users.settings.sendAs.list",
        "gmail.users.settings.sendAs.get",
        # Kalender: lesen und neue Termine eintragen
        "calendar.events.list",
        "calendar.events.insert",
        "calendar.freebusy.query",
        "calendar.calendarList.get",
    }
)

# Zweite, unabhaengige Sperre ueber die URL (falls methodId fehlt)
_SEND_URL = re.compile(r"/(messages|drafts)/send(\?|$|/)")


class SendBlockedError(RuntimeError):
    """Ein verbotener API-Aufruf (z. B. Senden) wurde abgefangen."""


def assert_allowed(method_id: str | None, uri: str) -> None:
    """Wirft SendBlockedError, wenn die Methode nicht freigegeben ist."""
    if _SEND_URL.search(uri or ""):
        raise SendBlockedError(f"Senden ist gesperrt: {method_id or uri}")
    if method_id not in ALLOWED_METHODS:
        raise SendBlockedError(f"API-Methode nicht freigegeben: {method_id}")


class GuardedHttpRequest(HttpRequest):
    """HttpRequest, der nur freigegebene Methoden zulaesst."""

    def __init__(
        self,
        http: Any,
        postproc: Any,
        uri: str,
        method: str = "GET",
        body: Any = None,
        headers: Any = None,
        methodId: str | None = None,  # noqa: N803 (Name von googleapiclient vorgegeben)
        resumable: Any = None,
    ) -> None:
        assert_allowed(methodId, uri)
        super().__init__(
            http,
            postproc,
            uri,
            method=method,
            body=body,
            headers=headers,
            methodId=methodId,
            resumable=resumable,
        )
