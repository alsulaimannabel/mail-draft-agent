"""Regelbasierte Vorpruefung: was gar nicht erst zur KI geht.

Ergebnis je Mail:
- "ueberspringen": eigene Mails, Werbung, soziale Netzwerke, Newsletter usw.
- "nur_termine": automatische Benachrichtigung ohne Antwortmoeglichkeit, aber
  mit Datumsangabe (z. B. Terminbestaetigung). Die KI darf hier nur Termine
  erkennen, ein Entwurf entsteht nie.
- "ki": die KI entscheidet, ob eine Antwort noetig ist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .mail_parse import ParsedMail
from .termine import finde_datumsangaben

UEBERSPRINGEN = "ueberspringen"
NUR_TERMINE = "nur_termine"
KI = "ki"

SKIP_LABELS = {"SENT", "DRAFT", "SPAM", "TRASH", "CHAT"}
SKIP_CATEGORIES = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_FORUMS"}

_NOREPLY = re.compile(
    r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|notifications?|notify|mailer[-_.]?daemon|"
    r"postmaster|bounces?|newsletter|news|alerts?|automated|system|support[-_.]?noreply)([+._-].*)?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Vorpruefung:
    entscheidung: str
    grund: str


def ist_eigene_mail(mail: ParsedMail, own_addresses: set[str]) -> bool:
    return mail.from_addr.lower() in own_addresses


def ist_automatisch(mail: ParsedMail) -> str:
    """Grund, wenn die Mail automatisch erzeugt wurde, sonst ''."""
    auto = mail.header("auto-submitted").strip().lower()
    if auto and auto != "no":
        return "automatisch erzeugt (Auto-Submitted)"
    local = mail.from_addr.split("@", 1)[0]
    if _NOREPLY.match(local):
        return "Absender ohne Antwortmoeglichkeit"
    if mail.header("x-autoreply") or mail.header("x-autorespond"):
        return "automatische Antwort"
    return ""


def ist_massenmail(mail: ParsedMail) -> str:
    """Grund, wenn es ein Newsletter oder eine Verteilerliste ist, sonst ''."""
    if mail.header("list-unsubscribe") or mail.header("list-id"):
        return "Newsletter oder Verteiler"
    precedence = mail.header("precedence").strip().lower()
    if precedence in ("bulk", "list", "junk"):
        return "Massenversand"
    return ""


def vorpruefung(mail: ParsedMail, own_addresses: set[str]) -> Vorpruefung:
    """Entscheidet regelbasiert, ob und wie eine Mail weiterverarbeitet wird."""
    labels = set(mail.label_ids)
    if labels & SKIP_LABELS:
        return Vorpruefung(UEBERSPRINGEN, "kein eingehender Posteingang")
    if "INBOX" not in labels:
        return Vorpruefung(UEBERSPRINGEN, "nicht im Posteingang")
    if ist_eigene_mail(mail, own_addresses):
        return Vorpruefung(UEBERSPRINGEN, "eigene Mail")
    if labels & SKIP_CATEGORIES:
        return Vorpruefung(UEBERSPRINGEN, "Werbung, soziale Netzwerke oder Foren")
    grund = ist_massenmail(mail)
    if grund:
        return Vorpruefung(UEBERSPRINGEN, grund)
    grund = ist_automatisch(mail)
    if grund:
        if finde_datumsangaben(f"{mail.subject}\n{mail.body}"):
            return Vorpruefung(NUR_TERMINE, grund + ", enthaelt Datum")
        return Vorpruefung(UEBERSPRINGEN, grund)
    return Vorpruefung(KI, "Person schreibt")
