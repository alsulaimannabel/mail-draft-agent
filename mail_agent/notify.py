"""Telegram-Meldung bei wirklich Wichtigem (standardmaessig aus).

Die Meldung enthaelt keinen Mailinhalt, nur Konto, gekuerzten Betreff und
ob ein Entwurf angelegt wurde.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Callable

log = logging.getLogger("mail_agent.notify")


class Notifier:
    def __init__(
        self,
        aktiv: bool,
        bot_token: str,
        chat_id: str,
        opener: Callable = urllib.request.urlopen,
    ) -> None:
        self.aktiv = aktiv and bool(bot_token) and bool(chat_id)
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.opener = opener

    def melden(self, text: str) -> bool:
        if not self.aktiv:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        data = json.dumps({"chat_id": self.chat_id, "text": text[:500]}).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers={"content-type": "application/json"})
        try:
            with self.opener(request, timeout=15):
                return True
        except Exception as exc:  # noqa: BLE001 (Meldung darf Verarbeitung nie stoppen)
            log.warning("Telegram-Meldung fehlgeschlagen: %s", type(exc).__name__)
            return False
