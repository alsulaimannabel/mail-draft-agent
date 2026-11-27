"""Termine: Datumsangaben finden, KI-Vorschlaege pruefen, Kalender-Eintraege bauen.

Prinzip: Ein Termin wird nur eingetragen, wenn die KI eine woertliche Belegstelle
aus der Mail liefert und das Datum in dieser Stelle tatsaechlich vorkommt
(oder es eine relative Angabe wie "morgen" ist). Erfundene Termine fallen so raus.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MONATE = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "maerz": 3, "märz": 3, "mär": 3, "mrz": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7, "august": 8,
    "aug": 8, "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10, "november": 11,
    "nov": 11, "dezember": 12, "dez": 12,
    "january": 1, "february": 2, "march": 3, "may": 5, "june": 6, "july": 7, "october": 10,
    "oct": 10, "december": 12, "dec": 12,
}

_RE_NUMERIC = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.(?:\s?(\d{2,4}))?(?!\d)")
_RE_ISO = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_RE_WORD = re.compile(
    r"\b(\d{1,2})\.?\s+(" + "|".join(sorted(MONATE, key=len, reverse=True)) + r")\.?(?:\s+(\d{4}))?\b",
    re.IGNORECASE,
)
_RELATIV = re.compile(
    r"\b(heute|morgen|übermorgen|uebermorgen|montag|dienstag|mittwoch|donnerstag|freitag|"
    r"samstag|sonntag|nächste[nr]?\s+woche|naechste[nr]?\s+woche|tomorrow|today|monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)

DRINGLICHKEITEN = ("dringend", "normal", "info")
# Google-Kalender-Farben: 11 Tomate (rot), 5 Banane (gelb), 10 Basilikum (gruen)
FARBE = {"dringend": "11", "normal": "5", "info": "10"}


def _year_for(day: int, month: int, year_raw: str | None, ref: date) -> int:
    if year_raw:
        year = int(year_raw)
        return year + 2000 if year < 100 else year
    candidate = ref.year
    try:
        if date(candidate, month, day) < ref - timedelta(days=60):
            candidate += 1
    except ValueError:
        pass
    return candidate


def finde_datumsangaben(text: str, referenz: date | None = None) -> list[date]:
    """Findet konkrete Datumsangaben (deutsch, englisch, ISO) in einem Text."""
    ref = referenz or date.today()
    found: list[date] = []

    def add(day: int, month: int, year: int) -> None:
        try:
            value = date(year, month, day)
        except ValueError:
            return
        if value not in found:
            found.append(value)

    for match in _RE_ISO.finditer(text):
        add(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    for match in _RE_NUMERIC.finditer(text):
        day, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            add(day, month, _year_for(day, month, match.group(3), ref))
    for match in _RE_WORD.finditer(text):
        month = MONATE[match.group(2).lower()]
        day = int(match.group(1))
        add(day, month, _year_for(day, month, match.group(3), ref))
    return found


def hat_relative_angabe(text: str) -> bool:
    return bool(_RELATIV.search(text))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


@dataclass
class TerminVorschlag:
    """Ein Termin, wie ihn die KI aus der Mail gelesen hat."""

    titel: str
    start: str
    ende: str
    ganztags: bool
    ort: str
    art: str
    dringlichkeit: str
    beleg: str

    @classmethod
    def aus_dict(cls, raw: dict) -> "TerminVorschlag":
        dringlichkeit = str(raw.get("dringlichkeit", "normal")).lower()
        if dringlichkeit not in DRINGLICHKEITEN:
            dringlichkeit = "normal"
        art = str(raw.get("art", "termin")).lower()
        if art not in ("termin", "frist"):
            art = "termin"
        return cls(
            titel=str(raw.get("titel", "")).strip()[:120] or "Termin aus Mail",
            start=str(raw.get("start", "")).strip(),
            ende=str(raw.get("ende", "") or "").strip(),
            ganztags=bool(raw.get("ganztags", False)),
            ort=str(raw.get("ort", "") or "").strip()[:200],
            art=art,
            dringlichkeit=dringlichkeit,
            beleg=str(raw.get("beleg", "") or "").strip(),
        )

    def start_datum(self) -> date | None:
        try:
            return date.fromisoformat(self.start[:10])
        except ValueError:
            return None


def farbe(vorschlag: TerminVorschlag) -> str:
    """Farbe nach Dringlichkeit: Fristen sind immer rot."""
    if vorschlag.art == "frist":
        return FARBE["dringend"]
    return FARBE[vorschlag.dringlichkeit]


def pruefe_vorschlag(vorschlag: TerminVorschlag, mailtext: str, mail_datum: date) -> tuple[bool, str]:
    """Rechnet den Vorschlag gegen die Mail nach. Rueckgabe: (gueltig, grund)."""
    start = vorschlag.start_datum()
    if start is None:
        return False, "Startdatum unlesbar"
    if not vorschlag.ganztags and len(vorschlag.start) < 16:
        return False, "Uhrzeit fehlt bei Termin mit Uhrzeit"
    if start < mail_datum - timedelta(days=1):
        return False, "Termin liegt vor der Mail"
    if start > mail_datum + timedelta(days=730):
        return False, "Termin liegt unplausibel weit in der Zukunft"
    beleg = _norm(vorschlag.beleg)
    if not beleg or beleg not in _norm(mailtext):
        return False, "Belegstelle steht nicht woertlich in der Mail"
    daten = finde_datumsangaben(vorschlag.beleg, mail_datum)
    if start in daten:
        return True, "Datum in der Belegstelle gefunden"
    if hat_relative_angabe(vorschlag.beleg) and start <= mail_datum + timedelta(days=14):
        return True, "relative Angabe innerhalb von 14 Tagen"
    return False, "Datum steht nicht in der Belegstelle"


def zeitraum(vorschlag: TerminVorschlag, tz_name: str) -> tuple[datetime, datetime]:
    """Start und Ende als Zeitpunkte mit Zeitzone (Standarddauer 60 Minuten)."""
    tz = ZoneInfo(tz_name)
    if vorschlag.ganztags or vorschlag.art == "frist":
        start_day = vorschlag.start_datum() or date.today()
        start = datetime.combine(start_day, datetime.min.time(), tz)
        return start, start + timedelta(days=1)
    start = datetime.fromisoformat(vorschlag.start)
    if start.tzinfo is None:
        start = start.replace(tzinfo=tz)
    end: datetime | None = None
    if vorschlag.ende:
        try:
            end = datetime.fromisoformat(vorschlag.ende)
            if end.tzinfo is None:
                end = end.replace(tzinfo=tz)
        except ValueError:
            end = None
    if end is None or end <= start:
        end = start + timedelta(minutes=60)
    return start, end


def event_body(
    vorschlag: TerminVorschlag, tz_name: str, schluessel: str, betreff: str, gmail_link: str
) -> dict:
    """Baut den Kalender-Eintrag (Google Calendar events.insert)."""
    start, end = zeitraum(vorschlag, tz_name)
    titel = vorschlag.titel if vorschlag.art == "termin" else f"Frist: {vorschlag.titel}"
    body: dict = {
        "summary": titel,
        "description": f"Vom Mail-Agenten eingetragen.\nMail: {betreff[:80]}\n{gmail_link}",
        "colorId": farbe(vorschlag),
        "extendedProperties": {"private": {"mailAgentKey": schluessel}},
    }
    if vorschlag.ort:
        body["location"] = vorschlag.ort
    if vorschlag.ganztags or vorschlag.art == "frist":
        body["start"] = {"date": start.date().isoformat()}
        body["end"] = {"date": end.date().isoformat()}
    else:
        body["start"] = {"dateTime": start.isoformat(), "timeZone": tz_name}
        body["end"] = {"dateTime": end.isoformat(), "timeZone": tz_name}
    return body


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-zäöüß0-9]{3,}", text.lower())}


def aehnlicher_titel(a: str, b: str) -> bool:
    """Grobe Pruefung, ob zwei Termin-Titel dasselbe meinen."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.5
