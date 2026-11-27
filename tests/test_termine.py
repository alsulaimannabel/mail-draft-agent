"""Termin-Erkennung: Datumsangaben, Belegpruefung, Farben, Kalender-Konflikte."""

from __future__ import annotations

from datetime import date

from conftest import FakeCalendarService

from mail_agent.calendar_ops import Kalender
from mail_agent.termine import (
    TerminVorschlag,
    event_body,
    farbe,
    finde_datumsangaben,
    pruefe_vorschlag,
)

REF = date(2026, 10, 30)


def vorschlag(**kw) -> TerminVorschlag:
    base = dict(titel="Gespräch Charité", start="2026-11-05T10:30", ende="", ganztags=False, ort="",
                art="termin", dringlichkeit="normal", beleg="am 05.11.2026 um 10:30 Uhr")
    base.update(kw)
    return TerminVorschlag.aus_dict(base)


def test_datumsformate():
    assert finde_datumsangaben("am 05.11.2026 um 10 Uhr", REF) == [date(2026, 11, 5)]
    assert finde_datumsangaben("am 5.11. passt", REF) == [date(2026, 11, 5)]
    assert finde_datumsangaben("bis zum 3. Dezember 2026", REF) == [date(2026, 12, 3)]
    assert finde_datumsangaben("am 12. Nov.", REF) == [date(2026, 11, 12)]
    assert finde_datumsangaben("on 2026-11-20", REF) == [date(2026, 11, 20)]
    assert finde_datumsangaben("Version 3.5 und 99.99.", REF) == []


def test_jahreswechsel():
    assert finde_datumsangaben("am 10.01.", REF) == [date(2027, 1, 10)]


def test_gueltiger_vorschlag():
    ok, _ = pruefe_vorschlag(vorschlag(), "Wir laden Sie ein am 05.11.2026 um 10:30 Uhr.", REF)
    assert ok


def test_erfundenes_datum_wird_verworfen():
    ok, grund = pruefe_vorschlag(vorschlag(start="2026-11-06T10:30"), "am 05.11.2026 um 10:30 Uhr", REF)
    assert not ok and "Belegstelle" in grund


def test_beleg_muss_woertlich_in_der_mail_stehen():
    ok, grund = pruefe_vorschlag(vorschlag(), "Treffen wir uns irgendwann im November?", REF)
    assert not ok and "woertlich" in grund


def test_relative_angabe():
    v = vorschlag(start="2026-10-31T09:00", beleg="morgen um 9 Uhr")
    assert pruefe_vorschlag(v, "Passt es morgen um 9 Uhr?", REF)[0]
    v_far = vorschlag(start="2026-12-31T09:00", beleg="morgen um 9 Uhr")
    assert not pruefe_vorschlag(v_far, "Passt es morgen um 9 Uhr?", REF)[0]


def test_uhrzeit_pflicht_und_vergangenheit():
    assert not pruefe_vorschlag(vorschlag(start="2026-11-05"), "am 05.11.2026 um 10:30 Uhr", REF)[0]
    old = vorschlag(start="2026-10-01T10:00", beleg="am 01.10.2026")
    assert not pruefe_vorschlag(old, "am 01.10.2026", REF)[0]


def test_farben_nach_dringlichkeit():
    assert farbe(vorschlag(dringlichkeit="dringend")) == "11"
    assert farbe(vorschlag(dringlichkeit="normal")) == "5"
    assert farbe(vorschlag(dringlichkeit="info")) == "10"
    assert farbe(vorschlag(art="frist", dringlichkeit="info")) == "11"
    assert farbe(vorschlag(dringlichkeit="unsinn")) == "5"


def test_event_body_mit_uhrzeit_und_frist():
    body = event_body(vorschlag(), "Europe/Berlin", "k1", "Betreff", "https://link")
    assert body["start"]["dateTime"].startswith("2026-11-05T10:30:00+01:00")
    assert body["end"]["dateTime"].startswith("2026-11-05T11:30:00+01:00")
    assert body["extendedProperties"]["private"]["mailAgentKey"] == "k1"
    frist = event_body(vorschlag(art="frist", start="2026-11-15", ganztags=True), "Europe/Berlin", "k2", "B", "L")
    assert frist["start"] == {"date": "2026-11-15"} and frist["end"] == {"date": "2026-11-16"}
    assert frist["summary"].startswith("Frist:") and frist["colorId"] == "11"


def busy(start: str, end: str, summary: str = "Privat") -> dict:
    return {"id": "b1", "summary": summary, "start": {"dateTime": start}, "end": {"dateTime": end}}


def test_kalender_traegt_ein_und_meldet_konflikt():
    svc = FakeCalendarService([busy("2026-11-05T10:00:00+01:00", "2026-11-05T11:00:00+01:00")])
    kal = Kalender(svc, "primary", "Europe/Berlin")
    result = kal.eintragen(vorschlag(), "k1", "Betreff", "L")
    assert result.status == "eingetragen"
    assert result.konflikte == ["05.11. 10:00 bis 11:00"]
    assert svc.inserted[0]["colorId"] == "5"


def test_kalender_keine_doppelten_eintraege():
    svc = FakeCalendarService()
    kal = Kalender(svc, "primary", "Europe/Berlin")
    assert kal.eintragen(vorschlag(), "k1", "B", "L").status == "eingetragen"
    assert kal.eintragen(vorschlag(), "k1", "B", "L").status == "vorhanden"
    assert len(svc.inserted) == 1


def test_kalender_erkennt_schon_eingetragenen_termin_am_titel():
    svc = FakeCalendarService([busy("2026-11-05T10:30:00+01:00", "2026-11-05T11:30:00+01:00",
                                    "Gespräch Charité Mitte")])
    result = Kalender(svc, "primary", "Europe/Berlin").eintragen(vorschlag(), "k9", "B", "L")
    assert result.status == "vorhanden" and not svc.inserted


def test_belegte_zeiten_ohne_titel():
    svc = FakeCalendarService([busy("2026-11-05T10:00:00+01:00", "2026-11-05T11:00:00+01:00", "Arzt geheim")])
    slots = Kalender(svc, "primary", "Europe/Berlin").belegte_zeiten([date(2026, 11, 5)])
    assert slots == {"2026-11-05": ["10:00 bis 11:00"]}
    assert "geheim" not in str(slots)


def test_freie_zeitfenster_ohne_titel_und_ohne_wochenende():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from conftest import FakeCalendarService

    from mail_agent.calendar_ops import Kalender

    cal = FakeCalendarService([
        {"summary": "Geheim", "start": {"dateTime": "2026-11-05T12:00:00+01:00"},
         "end": {"dateTime": "2026-11-05T14:00:00+01:00"}},
        {"summary": "Frist", "start": {"date": "2026-11-06"}, "end": {"date": "2026-11-07"}},
    ])
    jetzt = datetime(2026, 11, 4, 20, 0, tzinfo=ZoneInfo("Europe/Berlin"))  # Mittwoch
    frei = Kalender(cal, "primary", "Europe/Berlin").freie_zeitfenster(jetzt, tage=5)
    assert frei[0] == "Do 05.11.2026: 09:00 bis 12:00, 14:00 bis 18:00"
    assert frei[1] == "Fr 06.11.2026: 09:00 bis 18:00"  # ganztaegig blockiert nicht
    assert all(not f.startswith(("Sa", "So")) for f in frei)
    assert not any("Geheim" in f for f in frei)
