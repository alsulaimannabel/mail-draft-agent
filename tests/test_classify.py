"""Vorpruefung: was zur KI geht, was uebersprungen wird."""

from __future__ import annotations

from conftest import ALSU, gmail_msg

from mail_agent.classify import KI, NUR_TERMINE, UEBERSPRINGEN, vorpruefung
from mail_agent.mail_parse import parse_message

OWN = {ALSU, "second@example.com", "official@bücher.example", "official@xn--bcher-kva.example"}


def check(**kw) -> str:
    return vorpruefung(parse_message(gmail_msg(**kw)), OWN).entscheidung


def test_echte_person_geht_zur_ki():
    assert check() == KI


def test_eigene_mail_wird_uebersprungen():
    assert check(sender=f"der Inhaber <{ALSU}>") == UEBERSPRINGEN
    assert check(sender="Beispiel <official@xn--bcher-kva.example>") == UEBERSPRINGEN


def test_gesendet_und_entwurf_werden_uebersprungen():
    assert check(labels=("SENT",)) == UEBERSPRINGEN
    assert check(labels=("DRAFT", "INBOX")) == UEBERSPRINGEN
    assert check(labels=("CATEGORY_PERSONAL",)) == UEBERSPRINGEN


def test_werbung_und_soziale_netzwerke():
    assert check(labels=("INBOX", "CATEGORY_PROMOTIONS")) == UEBERSPRINGEN
    assert check(labels=("INBOX", "CATEGORY_SOCIAL")) == UEBERSPRINGEN
    assert check(labels=("INBOX", "CATEGORY_FORUMS")) == UEBERSPRINGEN


def test_newsletter_ueber_kopfzeilen():
    assert check(extra_headers={"List-Unsubscribe": "<mailto:x@y>"}) == UEBERSPRINGEN
    assert check(extra_headers={"Precedence": "bulk"}) == UEBERSPRINGEN
    assert check(extra_headers={"List-Id": "<liste.example.org>"}) == UEBERSPRINGEN


def test_benachrichtigung_ohne_datum_wird_uebersprungen():
    assert check(sender="Service <noreply@bank.de>", body="Ihr Kontoauszug ist da.") == UEBERSPRINGEN
    assert check(extra_headers={"Auto-Submitted": "auto-replied"}, body="Bin im Urlaub.") == UEBERSPRINGEN


def test_benachrichtigung_mit_datum_nur_termine():
    result = check(sender="Praxis <no-reply@doctolib.de>", body="Ihr Termin am 05.11.2026 um 10:30 Uhr.")
    assert result == NUR_TERMINE


def test_updates_kategorie_von_person_geht_zur_ki():
    assert check(labels=("INBOX", "CATEGORY_UPDATES")) == KI
