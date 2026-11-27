"""Gesamtablauf mit Fakes: Entwurf, Doppelverarbeitung, Warteschlange, Termine, kein Senden."""

from __future__ import annotations

import logging

from conftest import ALSU, FakeCalendarService, FakeGmail, FakeLlm, gmail_msg

from mail_agent import store as st
from mail_agent.calendar_ops import Kalender
from mail_agent.google_clients import ThreadState
from mail_agent.llm import LimitReachedError
from mail_agent.notify import Notifier
from mail_agent.processor import Verarbeiter
from mail_agent.store import Store

ANTWORT = {"antwort_noetig": True, "grund": "Frage", "dringlichkeit": "normal", "wichtig_melden": False,
           "termine": [], "entwurf": "Liebe Frau Dr. Beispiel,\n\nvielen Dank.\n\nMit freundlichen Grüßen\nder Inhaber"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def make(tmp_settings, gmail, llm, kalender=None, clock=None):
    store = Store(tmp_settings.db_path)
    store.set_history_id(ALSU, 50, force=True)
    proc = Verarbeiter(tmp_settings, store, lambda acc: gmail, llm, kalender,
                       Notifier(False, "", ""), clock=clock or Clock())
    return proc, store


def test_entwurf_wird_angelegt_und_nie_gesendet(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg()})
    proc, store = make(tmp_settings, gmail, FakeLlm([ANTWORT]))
    results = proc.sync_account(ALSU)
    assert [r.status for r in results] == [st.ENTWURF]
    assert len(gmail.drafts) == 1 and gmail.drafts[0]["threadId"] == "t1"
    assert not any("send" in c for c in gmail.calls)
    assert store.get_history_id(ALSU) == 60


def test_doppelte_pushes_erzeugen_keinen_zweiten_entwurf(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg()})
    llm = FakeLlm([ANTWORT])
    proc, store = make(tmp_settings, gmail, llm)
    proc.sync_account(ALSU)
    proc.sync_account(ALSU)
    proc.sync_account(ALSU)
    assert len(gmail.drafts) == 1 and len(llm.calls) == 1


def test_newsletter_ohne_ki_aufruf(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg(extra_headers={"List-Unsubscribe": "<mailto:u@x>"})})
    llm = FakeLlm([ANTWORT])
    proc, store = make(tmp_settings, gmail, llm)
    assert proc.sync_account(ALSU)[0].status == st.UEBERSPRUNGEN
    assert llm.calls == [] and gmail.drafts == []


def test_ki_sagt_keine_antwort_noetig(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg()})
    proc, _ = make(tmp_settings, gmail, FakeLlm([dict(ANTWORT, antwort_noetig=False, entwurf="")]))
    assert proc.sync_account(ALSU)[0].status == st.KEIN_BEDARF and gmail.drafts == []


def test_vorhandener_entwurf_im_thread_wird_nicht_ueberschrieben(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg()}, thread_state=ThreadState(True, False, 2))
    proc, _ = make(tmp_settings, gmail, FakeLlm([ANTWORT]))
    result = proc.sync_account(ALSU)[0]
    assert result.status == st.KEIN_BEDARF and gmail.drafts == []


def test_abo_limit_legt_in_warteschlange_und_holt_spaeter_nach(tmp_settings):
    clock = Clock()
    gmail = FakeGmail({"m1": gmail_msg()})
    llm = FakeLlm([LimitReachedError("Limit", 1800), ANTWORT])
    proc, store = make(tmp_settings, gmail, llm, clock=clock)
    assert proc.sync_account(ALSU)[0].status == st.WARTESCHLANGE
    assert gmail.drafts == []
    assert proc.retry_queue() == []  # noch nicht faellig
    clock.now += 1801
    results = proc.retry_queue()
    assert [r.status for r in results] == [st.ENTWURF] and len(gmail.drafts) == 1
    assert store.get_message(ALSU, "m1").status == st.ENTWURF


def test_fehler_mit_backoff_und_endgueltig(tmp_settings):
    clock = Clock()
    gmail = FakeGmail({"m1": gmail_msg()})
    proc, store = make(tmp_settings, gmail, FakeLlm([RuntimeError("kaputt")]), clock=clock)
    proc.sync_account(ALSU)
    for _ in range(10):
        clock.now += 4000
        proc.retry_queue()
    assert store.get_message(ALSU, "m1").status == st.FEHLER


def test_testfilter_fasst_fremde_mails_nicht_an(tmp_path):
    from conftest import settings

    s = settings(tmp_path, nur_betreff_prefix="[MAILAGENT-TEST]")
    gmail = FakeGmail({"m1": gmail_msg(subject="Echte Mail"), "m2": gmail_msg(mid="m2", subject="[MAILAGENT-TEST] x")})
    llm = FakeLlm([ANTWORT])
    proc, store = make(s, gmail, llm)
    results = proc.sync_account(ALSU)
    assert [r.status for r in results] == [st.ENTWURF]
    assert store.get_message(ALSU, "m1") is None  # nicht einmal vermerkt
    assert len(llm.calls) == 1


def test_termin_wird_eingetragen_und_konflikt_steht_im_entwurf(tmp_settings):
    body = "Hätten Sie am 05.11.2026 um 10:30 Uhr Zeit für ein Gespräch?"
    gmail = FakeGmail({"m1": gmail_msg(body=body)})
    termin = {"titel": "Gespräch", "start": "2026-11-05T10:30", "ende": "", "ganztags": False, "ort": "",
              "art": "termin", "dringlichkeit": "normal", "beleg": "am 05.11.2026 um 10:30 Uhr"}
    cal = FakeCalendarService([{"id": "x", "summary": "Zahnarzt", "start": {"dateTime": "2026-11-05T10:00:00+01:00"},
                                "end": {"dateTime": "2026-11-05T11:00:00+01:00"}}])
    llm = FakeLlm([dict(ANTWORT, termine=[termin])])
    proc, _ = make(tmp_settings, gmail, llm, Kalender(cal, "primary", "Europe/Berlin"))
    result = proc.sync_account(ALSU)[0]
    assert result.status == st.ENTWURF and result.event_ids == ("e1",)
    assert cal.inserted[0]["colorId"] == "5"
    text = gmail.drafts[0]["msg"].get_content()
    assert text.startswith("[MAIL-AGENT, vor dem Senden löschen:") and "Konflikt" in text
    assert "Zahnarzt" not in text
    # Die KI hat die belegten Zeiten (ohne Titel) im Prompt bekommen
    assert "10:00 bis 11:00" in llm.calls[0] and "Zahnarzt" not in llm.calls[0]


def test_erfundener_termin_wird_nicht_eingetragen(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg(body="Melden Sie sich gern.")})
    termin = {"titel": "Phantasie", "start": "2026-11-05T10:30", "ganztags": False, "art": "termin",
              "dringlichkeit": "normal", "beleg": "am 05.11.2026"}
    cal = FakeCalendarService()
    proc, _ = make(tmp_settings, gmail, FakeLlm([dict(ANTWORT, termine=[termin])]),
                   Kalender(cal, "primary", "Europe/Berlin"))
    proc.sync_account(ALSU)
    assert cal.inserted == []


def test_benachrichtigung_mit_datum_nur_kalender_kein_entwurf(tmp_settings):
    body = "Ihr Termin am 05.11.2026 um 10:30 Uhr ist bestätigt."
    gmail = FakeGmail({"m1": gmail_msg(sender="Praxis <noreply@praxis.de>", body=body)})
    termin = {"titel": "Arzttermin", "start": "2026-11-05T10:30", "ganztags": False, "art": "termin",
              "dringlichkeit": "normal", "beleg": "am 05.11.2026 um 10:30 Uhr"}
    cal = FakeCalendarService()
    llm = FakeLlm([dict(ANTWORT, termine=[termin])])  # KI will trotzdem antworten
    proc, _ = make(tmp_settings, gmail, llm, Kalender(cal, "primary", "Europe/Berlin"))
    proc.sync_account(ALSU)
    assert gmail.drafts == [] and len(cal.inserted) == 1
    assert "MODUS NUR TERMINE" in llm.calls[0]


def test_erster_lauf_setzt_startpunkt_ohne_altmails(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg()})
    store = Store(tmp_settings.db_path)
    proc = Verarbeiter(tmp_settings, store, lambda acc: gmail, FakeLlm([ANTWORT]), None, Notifier(False, "", ""))
    assert proc.sync_account(ALSU) == []
    assert store.get_history_id(ALSU) == 100 and gmail.drafts == []


def test_logs_ohne_mailinhalt(tmp_settings, caplog):
    geheim = "Meine Diagnose ist streng vertraulich XYZ123"
    gmail = FakeGmail({"m1": gmail_msg(body=geheim)})
    proc, _ = make(tmp_settings, gmail, FakeLlm([ANTWORT]))
    with caplog.at_level(logging.DEBUG):
        proc.sync_account(ALSU)
    assert "XYZ123" not in caplog.text
    assert "vielen Dank" not in caplog.text
    assert ALSU not in caplog.text


def test_official_mail_bekommt_official_absender(tmp_settings):
    gmail = FakeGmail({"m1": gmail_msg(to="official@bücher.example")})
    llm = FakeLlm([ANTWORT])
    proc, _ = make(tmp_settings, gmail, llm)
    proc.sync_account(ALSU)
    msg = gmail.drafts[0]["msg"]
    assert "official@xn--bcher-kva.example" in msg["From"] and msg["Cc"] == ALSU
    assert "official@bücher.example (Produkt" in llm.calls[0]
