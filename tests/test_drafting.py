"""Entwurfsbau: Thread-Kopfzeilen, Betreff, Absender-Regel official@, keine Gedankenstriche."""

from __future__ import annotations

from email import message_from_bytes
from email.header import decode_header, make_header
from email.policy import default as default_policy

import pytest
from conftest import ALSU, SECOND, gmail_msg

from mail_agent.drafting import (
    antwort_betreff,
    baue_entwurf,
    ging_an_official,
    ohne_gedankenstriche,
    references_kette,
)
from mail_agent.mail_parse import parse_message


def parsed(raw: bytes):
    return message_from_bytes(raw, policy=default_policy)


def test_betreff_bekommt_re():
    assert antwort_betreff("Termin am Montag") == "Re: Termin am Montag"
    assert antwort_betreff("Re: Termin") == "Re: Termin"
    assert antwort_betreff("AW: Termin") == "AW: Termin"
    assert antwort_betreff("re[2]: Termin") == "re[2]: Termin"
    assert antwort_betreff("") == "Re:"


def test_references_kette():
    assert references_kette("", "<a@x>") == "<a@x>"
    assert references_kette("<1@x> <2@x>", "<3@x>") == "<1@x> <2@x> <3@x>"
    assert references_kette("<1@x> <3@x>", "<3@x>") == "<1@x> <3@x>"
    long_chain = " ".join(f"<{i}@x>" for i in range(30))
    result = references_kette(long_chain, "<neu@x>").split()
    assert result[0] == "<0@x>" and result[-1] == "<neu@x>" and len(result) == 11


def test_antwort_im_selben_thread(tmp_settings):
    mail = parse_message(gmail_msg(extra_headers={"References": "<alt@example.org>"}))
    raw, absender = baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, "Hallo Anna, gerne.")
    msg = parsed(raw)
    assert msg["In-Reply-To"] == "<m1@example.org>"
    assert msg["References"] == "<alt@example.org> <m1@example.org>"
    assert msg["Subject"] == "Re: Frage zu Ihrem Projekt"
    assert msg["To"] == "anna@example.org"
    assert msg["Cc"] is None
    assert ALSU in msg["From"] and not absender.ist_official


def test_reply_to_hat_vorrang(tmp_settings):
    mail = parse_message(gmail_msg(extra_headers={"Reply-To": "buero@example.org"}))
    msg = parsed(baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, "Text")[0])
    assert msg["To"] == "buero@example.org"


def test_official_regel_unicode_und_punycode(tmp_settings):
    for to in ("official@bücher.example", '"official@xn--bcher-kva.example" <official@bücher.example>',
               "Official <official@xn--bcher-kva.example>"):
        mail = parse_message(gmail_msg(to=to))
        assert ging_an_official(mail, tmp_settings.official_address)
        raw, absender = baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, "Text")
        msg = parsed(raw)
        assert absender.ist_official
        assert "official@xn--bcher-kva.example" in msg["From"]
        assert str(make_header(decode_header(msg["From"]))).startswith("Beispiel-Produkt")
        assert msg["Cc"] == ALSU


def test_official_regel_ueber_delivered_to(tmp_settings):
    mail = parse_message(gmail_msg(to=ALSU, extra_headers={"Delivered-To": "official@xn--bcher-kva.example"}))
    assert ging_an_official(mail, tmp_settings.official_address)


def test_official_regel_nur_im_richtigen_konto(tmp_settings):
    mail = parse_message(gmail_msg(to="official@bücher.example"))
    raw, absender = baue_entwurf(mail, tmp_settings.accounts[1], tmp_settings, "Text")
    assert not absender.ist_official
    assert SECOND in parsed(raw)["From"]


def test_normale_mail_kein_official(tmp_settings):
    mail = parse_message(gmail_msg(to=ALSU))
    assert not ging_an_official(mail, tmp_settings.official_address)


def test_eigene_adresse_nie_als_empfaenger(tmp_settings):
    mail = parse_message(gmail_msg(extra_headers={"Reply-To": ALSU}))
    with pytest.raises(ValueError):
        baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, "Text")


def test_keine_gedankenstriche_im_entwurf(tmp_settings):
    text = "Danke \u2014 das passt. Termin 10\u201312 Uhr \u2013 gerne."
    assert ohne_gedankenstriche(text) == "Danke, das passt. Termin 10 bis 12 Uhr, gerne."
    mail = parse_message(gmail_msg())
    msg = parsed(baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, text, hinweis="[A \u2014 B]")[0])
    body = msg.get_content()
    antwort = body.split("schrieb")[0]
    assert "\u2014" not in antwort and "\u2013" not in antwort


def test_zitat_der_originalmail_haengt_an(tmp_settings):
    mail = parse_message(gmail_msg(body="Zeile eins\nZeile zwei"))
    body = parsed(baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, "Antwort")[0]).get_content()
    assert "> Zeile eins" in body and body.startswith("Antwort")


def test_feste_signatur_ersetzt_ki_gruss(tmp_settings):
    from mail_agent.drafting import SIGNATUR
    mail = parse_message(gmail_msg())
    raw, absender = baue_entwurf(mail, tmp_settings.accounts[0], tmp_settings, "Hallo Anna,\n\nDonnerstag 10 Uhr passt.\n\nViele Grüße\n\nMax")
    body = parsed(raw).get_content().replace("\r\n", "\n")
    assert not absender.ist_official
    assert "Viele Grüße" not in body
    assert "passt.\n\n" + SIGNATUR in body
    assert body.count("Best regards") == 1
