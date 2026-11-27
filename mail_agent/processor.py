"""Verarbeitung: Push-Benachrichtigung -> neue Mails -> Entscheidung -> Entwurf und Termine.

Keine Mailinhalte in Logs: nur IDs, Status und Betreff gekuerzt.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import store as st
from .calendar_ops import Kalender
from .classify import KI, NUR_TERMINE, UEBERSPRINGEN, vorpruefung
from .config import AccountConfig, Settings
from .drafting import baue_entwurf, ging_an_official
from .google_clients import GmailOps, HistoryExpiredError
from .llm import AnmeldungFehltError, LimitReachedError, LlmError
from .mail_parse import ParsedMail, parse_message
from .notify import Notifier
from .prompt import SCHEMA, nutzer_prompt, system_prompt
from .termine import TerminVorschlag, finde_datumsangaben, pruefe_vorschlag

log = logging.getLogger("mail_agent.processor")


def kurz(text: str, laenge: int = 40) -> str:
    text = (text or "").replace("\n", " ")
    return text if len(text) <= laenge else text[: laenge - 3] + "..."


def maske(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:4]}***@{domain}"


@dataclass
class Ergebnis:
    status: str
    grund: str = ""
    draft_id: str = ""
    event_ids: tuple[str, ...] = ()


class Verarbeiter:
    def __init__(
        self,
        settings: Settings,
        store: st.Store,
        gmail_factory: Callable[[AccountConfig], GmailOps],
        llm: Any,
        kalender: Kalender | None,
        notifier: Notifier,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.store = store
        self.gmail_factory = gmail_factory
        self.llm = llm
        self.kalender = kalender
        self.notifier = notifier
        self.clock = clock
        self._system = system_prompt()
        self._accounts = {a.email: a for a in settings.accounts}

    def account(self, email: str) -> AccountConfig | None:
        return self._accounts.get((email or "").lower())

    # ---------- Push und Sync ----------

    def sync_account(self, email: str) -> list[Ergebnis]:
        """Holt alle neuen Mails seit der gespeicherten historyId und verarbeitet sie."""
        account = self.account(email)
        if account is None:
            log.warning("Push fuer unbekanntes Konto ignoriert")
            return []
        gmail = self.gmail_factory(account)
        start = self.store.get_history_id(account.email)
        if start is None:
            current = gmail.current_history_id()
            self.store.set_history_id(account.email, current, force=True)
            log.info("Konto %s: Startpunkt gesetzt (historyId %s), keine Altmails", maske(account.email), current)
            return []
        try:
            ids, latest = gmail.new_message_ids(start)
        except HistoryExpiredError:
            current = gmail.current_history_id()
            self.store.set_history_id(account.email, current, force=True)
            log.warning("Konto %s: historyId zu alt, neu gesetzt auf %s", maske(account.email), current)
            return []
        results = [self.process_message(account, gmail, mid) for mid in ids]
        # historyId erst nach der Verarbeitung vorwaerts setzen. Mails in der
        # Warteschlange gehen dabei nicht verloren, sie stehen in `messages`.
        self.store.set_history_id(account.email, latest)
        return [r for r in results if r is not None]

    def retry_queue(self) -> list[Ergebnis]:
        results: list[Ergebnis] = []
        for account_email, message_id in self.store.due_queue(self.clock()):
            account = self.account(account_email)
            if account is None:
                continue
            result = self.process_message(account, self.gmail_factory(account), message_id)
            if result is not None:
                results.append(result)
        return results

    # ---------- Einzelne Mail ----------

    def process_message(self, account: AccountConfig, gmail: GmailOps, message_id: str) -> Ergebnis | None:
        if not self.store.claim_message(account.email, message_id, self.clock()):
            return None
        try:
            result = self._process(account, gmail, message_id)
        except LimitReachedError as exc:
            if isinstance(exc, AnmeldungFehltError):
                log.error("KI nicht angemeldet: Token fehlt oder ist abgelaufen, Mails warten in der Warteschlange")
            retry = self.clock() + exc.retry_after_s
            self.store.defer_message(account.email, message_id, retry, str(exc))
            log.warning("mail %s: Limit, Warteschlange bis %s", message_id,
                        datetime.fromtimestamp(retry).strftime("%H:%M"))
            return Ergebnis(st.WARTESCHLANGE, str(exc))
        except Exception as exc:  # noqa: BLE001 (jede Mail einzeln absichern)
            return self._fehler(account, message_id, exc)
        if result is None:
            self.store.release_message(account.email, message_id)
            return None
        self.store.finish_message(
            account.email, message_id, result.status, result.grund,
            draft_id=result.draft_id or None,
            event_ids=",".join(result.event_ids) or None,
        )
        return result

    def _fehler(self, account: AccountConfig, message_id: str, exc: Exception) -> Ergebnis:
        row = self.store.get_message(account.email, message_id)
        attempts = row.attempts if row else 1
        art = type(exc).__name__
        if attempts >= self.settings.max_versuche:
            self.store.finish_message(account.email, message_id, st.FEHLER, f"{art} nach {attempts} Versuchen")
            log.error("mail %s: endgueltig fehlgeschlagen (%s)", message_id, art)
            self.notifier.melden(f"Mail-Agent: Verarbeitung fehlgeschlagen ({art}), Mail-ID {message_id}")
            return Ergebnis(st.FEHLER, art)
        backoff = min(3600, 60 * 2 ** attempts)
        self.store.defer_message(account.email, message_id, self.clock() + backoff, f"{art}, neuer Versuch")
        log.warning("mail %s: Fehler %s, neuer Versuch in %s s", message_id, art, backoff)
        return Ergebnis(st.WARTESCHLANGE, art)

    def _process(self, account: AccountConfig, gmail: GmailOps, message_id: str) -> Ergebnis | None:
        raw = gmail.get_message(message_id)
        if raw is None:
            return Ergebnis(st.UEBERSPRUNGEN, "Mail nicht mehr vorhanden")
        mail = parse_message(raw)

        prefix = self.settings.nur_betreff_prefix
        if prefix and not mail.subject.startswith(prefix):
            return None  # Testbetrieb: fremde Mails nicht anfassen, nicht vermerken

        own = self.settings.own_addresses()
        pre = vorpruefung(mail, own)
        if pre.entscheidung == UEBERSPRINGEN:
            log.info("mail %s konto=%s uebersprungen (%s) betreff=%r", message_id,
                     maske(account.email), pre.grund, kurz(mail.subject))
            return Ergebnis(st.UEBERSPRUNGEN, pre.grund)

        thread = gmail.thread_state(mail.thread_id, mail.id)
        darf_entwurf = pre.entscheidung == KI and not thread.has_draft and not thread.last_from_self
        nur_termine = not darf_entwurf

        tz = ZoneInfo(self.settings.timezone)
        jetzt = datetime.fromtimestamp(self.clock(), tz)
        mail_datum = (
            datetime.fromtimestamp(mail.internal_date_ms / 1000, tz).date() if mail.internal_date_ms else jetzt.date()
        )
        belegt: dict[str, list[str]] = {}
        if self.kalender is not None:
            tage = [d for d in finde_datumsangaben(f"{mail.subject}\n{mail.body}", mail_datum)
                    if mail_datum - timedelta(days=1) <= d <= mail_datum + timedelta(days=365)]
            if tage:
                belegt = self.kalender.belegte_zeiten(tage)
        frei: list[str] = []
        if self.kalender is not None and darf_entwurf:
            try:
                frei = self.kalender.freie_zeitfenster(jetzt)
            except Exception as exc:  # Kalender darf den Entwurf nie verhindern
                log.warning("mail %s: freie Zeitfenster nicht lesbar (%s)", message_id, type(exc).__name__)

        ist_official = account.official_route and ging_an_official(mail, self.settings.official_address)
        prompt = nutzer_prompt(mail, account.email, ist_official, nur_termine, belegt, jetzt, frei)
        antwort = self.llm.run(self._system, prompt, SCHEMA)
        if not isinstance(antwort, dict):
            raise LlmError("Antwort hat falsches Format")

        event_ids, hinweise = self._termine(account, mail, antwort, mail_datum)

        status, grund, draft_id = st.KEIN_BEDARF, str(antwort.get("grund", ""))[:120], ""
        entwurf = str(antwort.get("entwurf", "") or "").strip()
        if darf_entwurf and antwort.get("antwort_noetig") and entwurf:
            hinweis = ""
            if hinweise:
                hinweis = "[MAIL-AGENT, vor dem Senden löschen: " + " ".join(hinweise) + "]"
            raw_bytes, _ = baue_entwurf(mail, account, self.settings, entwurf, hinweis)
            draft = gmail.create_draft(raw_bytes, mail.thread_id)
            draft_id = draft.get("id", "")
            status = st.ENTWURF
        elif not darf_entwurf and pre.entscheidung == KI:
            grund = "Entwurf oder Antwort im Thread schon vorhanden"
        elif pre.entscheidung == NUR_TERMINE:
            grund = "automatische Nachricht, nur Termine"

        log.info("mail %s konto=%s status=%s termine=%d betreff=%r", message_id,
                 maske(account.email), status, len(event_ids), kurz(mail.subject))

        if antwort.get("wichtig_melden"):
            self.notifier.melden(
                f"Mail-Agent: wichtige Mail in {maske(account.email)}, Betreff: {kurz(mail.subject, 50)}"
                + (", Entwurf liegt bereit" if status == st.ENTWURF else "")
            )
        return Ergebnis(status, grund, draft_id, tuple(event_ids))

    def _termine(
        self, account: AccountConfig, mail: ParsedMail, antwort: dict, mail_datum: Any
    ) -> tuple[list[str], list[str]]:
        """Prueft Terminvorschlaege und traegt gueltige ein. Rueckgabe: (Event-IDs, Hinweise)."""
        event_ids: list[str] = []
        hinweise: list[str] = []
        if self.kalender is None:
            return event_ids, hinweise
        text = f"{mail.subject}\n{mail.body}"
        for index, raw in enumerate((antwort.get("termine") or [])[:5]):
            if not isinstance(raw, dict):
                continue
            vorschlag = TerminVorschlag.aus_dict(raw)
            ok, warum = pruefe_vorschlag(vorschlag, text, mail_datum)
            if not ok:
                log.info("mail %s: Terminvorschlag %d verworfen (%s)", mail.id, index, warum)
                continue
            schluessel = f"{account.email}:{mail.id}:{index}"
            link = f"https://mail.google.com/mail/u/{account.email}/#all/{mail.id}"
            ergebnis = self.kalender.eintragen(vorschlag, schluessel, mail.subject, link)
            if ergebnis.event_id:
                event_ids.append(ergebnis.event_id)
            if ergebnis.konflikte:
                hinweise.append(
                    f"Achtung, Konflikt im Kalender: zur selben Zeit ist schon belegt ({', '.join(ergebnis.konflikte)})."
                )
        return event_ids, hinweise
