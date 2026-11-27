"""Baut den Antwort-Entwurf als MIME-Nachricht im selben Thread.

Regeln:
- Betreff mit "Re: " (ausser er beginnt schon mit Re/AW/Antw).
- In-Reply-To = Message-ID der Originalmail, References = alte Kette plus diese ID.
- Antwort an Reply-To bzw. den Absender, nie an eigene Adressen.
- Mails, die an official@ gingen (Konto mit official_route): Absender official@,
  owner@example.com in Cc.
- Keine langen Gedankenstriche oder Halbgeviertstriche im Text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from email.header import Header
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, getaddresses

from .config import AccountConfig, Settings, to_ascii_address
from .mail_parse import ParsedMail

_RE_PREFIX = re.compile(r"^\s*(re|aw|antw|wg)\s*(\[\d+\])?\s*:", re.IGNORECASE)
MAX_QUOTE_CHARS = 6000

# Feste Signatur fuer alle Antworten aus des Inhabers eigenen Postfaechern (01.11.2026)
SIGNATUR = (
    "Best regards\n"
    "Max Muster\n"
    "Gründer\n"
    "www.example.com\n"
    "owner@example.com"
)
_GRUSS_ZEILE = re.compile(
    r"^\s*(viele|beste|liebe|herzliche|freundliche)?\s*gr(ü|ue)(ß|ss)e.*$|^\s*mit freundlichen gr.*$|"
    r"^\s*(best|kind|warm)\s+regards.*$|^\s*(lg|vg|cheers)\W*$|^\s*max(\s+muster)?\W*$",
    re.IGNORECASE,
)


def mit_signatur(text: str) -> str:
    """Entfernt einen Schlussgruss, den die KI doch geschrieben hat, und haengt die feste Signatur an."""
    zeilen = text.rstrip().splitlines()
    while zeilen and (not zeilen[-1].strip() or _GRUSS_ZEILE.match(zeilen[-1])):
        zeilen.pop()
    return "\n".join(zeilen).rstrip() + "\n\n" + SIGNATUR


@dataclass(frozen=True)
class Absender:
    from_header: str
    from_address: str
    cc: tuple[str, ...]
    ist_official: bool


def antwort_betreff(subject: str) -> str:
    subject = (subject or "").strip()
    if _RE_PREFIX.match(subject):
        return subject
    return f"Re: {subject}" if subject else "Re:"


def references_kette(references: str, message_id: str) -> str:
    """Neue References-Kopfzeile: alte Kette plus Message-ID, ohne Doppelungen."""
    ids = re.findall(r"<[^>]+>", references or "")
    if message_id and message_id not in ids:
        ids.append(message_id)
    # Sehr lange Ketten kuerzen: erste ID behalten, dann die letzten 10
    if len(ids) > 12:
        ids = ids[:1] + ids[-10:]
    return " ".join(ids)


def ging_an_official(mail: ParsedMail, official_address: str) -> bool:
    """True, wenn die Mail an official@ (Unicode oder Punycode) adressiert war."""
    targets = {official_address.lower(), to_ascii_address(official_address).lower()}
    for value in mail.recipient_headers():
        lowered = value.lower()
        for _, addr in getaddresses([value]):
            if addr.lower() in targets or to_ascii_address(addr).lower() in targets:
                return True
        if any(t in lowered for t in targets):
            return True
    return False


def waehle_absender(mail: ParsedMail, account: AccountConfig, settings: Settings) -> Absender:
    """Absender-Regel: official@ mit Cc, sonst das Konto selbst."""
    if account.official_route and ging_an_official(mail, settings.official_address):
        address = to_ascii_address(settings.official_address)
        header = formataddr((str(Header(settings.official_display, "utf-8")), address))
        return Absender(header, address, (settings.official_cc,), True)
    header = formataddr((str(Header(settings.owner_display, "utf-8")), account.email))
    return Absender(header, account.email, (), False)


def empfaenger(mail: ParsedMail, own_addresses: set[str]) -> list[str]:
    """Antwort geht an Reply-To, sonst an den Absender. Eigene Adressen nie."""
    candidates = mail.reply_to or [mail.from_addr]
    result = [a for a in candidates if a and a.lower() not in own_addresses]
    return result


def ohne_gedankenstriche(text: str) -> str:
    """Ersetzt lange Gedankenstriche und Halbgeviertstriche (harte Regel)."""
    text = re.sub(r"(\d)\s*[\u2013\u2014]\s*(\d)", r"\1 bis \2", text)
    text = re.sub(r"\s*[\u2014\u2013]\s*", ", ", text)
    text = re.sub(r",\s*,", ",", text)
    return text


def zitat(mail: ParsedMail) -> str:
    body = mail.body.strip()
    if len(body) > MAX_QUOTE_CHARS:
        body = body[:MAX_QUOTE_CHARS] + "\n[...]"
    absender = mail.from_name or mail.from_addr
    quoted = "\n".join("> " + line for line in body.splitlines())
    return f"\n\n{mail.date_header} schrieb {absender}:\n{quoted}\n"


def baue_entwurf(
    mail: ParsedMail,
    account: AccountConfig,
    settings: Settings,
    text: str,
    hinweis: str = "",
) -> tuple[bytes, Absender]:
    """Erzeugt die rohe MIME-Nachricht fuer drafts.create."""
    absender = waehle_absender(mail, account, settings)
    to = empfaenger(mail, settings.own_addresses())
    if not to:
        raise ValueError("kein externer Empfaenger fuer die Antwort")

    body = ohne_gedankenstriche(text.strip())
    if not absender.ist_official:
        body = mit_signatur(body)
    if hinweis:
        body = ohne_gedankenstriche(hinweis.strip()) + "\n\n" + body
    body += zitat(mail)

    msg = EmailMessage(policy=SMTP)
    msg["From"] = absender.from_header
    msg["To"] = ", ".join(to)
    if absender.cc:
        msg["Cc"] = ", ".join(absender.cc)
    msg["Subject"] = antwort_betreff(mail.subject)
    if mail.message_id_header:
        msg["In-Reply-To"] = mail.message_id_header
        msg["References"] = references_kette(mail.references, mail.message_id_header)
    msg["X-Mail-Agent"] = "entwurf"
    msg.set_content(body, charset="utf-8")
    return msg.as_bytes(), absender
