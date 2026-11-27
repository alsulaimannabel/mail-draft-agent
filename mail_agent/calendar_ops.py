"""Kalender: belegte Zeiten lesen, Konflikte und Doppelungen erkennen, eintragen."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .termine import TerminVorschlag, aehnlicher_titel, event_body, zeitraum

log = logging.getLogger("mail_agent.calendar")


@dataclass
class KalenderErgebnis:
    """Was mit einem Terminvorschlag passiert ist."""

    status: str  # eingetragen | vorhanden | fehler
    event_id: str = ""
    konflikte: list[str] = field(default_factory=list)  # nur Uhrzeiten, keine Titel


class Kalender:
    def __init__(self, service: Any, calendar_id: str, tz_name: str) -> None:
        self.service = service
        self.calendar_id = calendar_id
        self.tz_name = tz_name

    def _events(self, start: datetime, end: datetime, **extra: Any) -> list[dict]:
        resp = (
            self.service.events()
            .list(
                calendarId=self.calendar_id,
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=250,
                **extra,
            )
            .execute()
        )
        return [e for e in resp.get("items", []) if e.get("status") != "cancelled"]

    def belegte_zeiten(self, tage: list[date]) -> dict[str, list[str]]:
        """Belegte Zeiten je Tag als "HH:MM bis HH:MM" (ohne Titel, Datensparsamkeit)."""
        tz = ZoneInfo(self.tz_name)
        result: dict[str, list[str]] = {}
        for tag in tage[:5]:
            start = datetime.combine(tag, datetime.min.time(), tz)
            slots: list[str] = []
            for event in self._events(start, start + timedelta(days=1)):
                if event.get("transparency") == "transparent":
                    continue
                s, e = event.get("start", {}), event.get("end", {})
                if "dateTime" in s:
                    s_dt = datetime.fromisoformat(s["dateTime"]).astimezone(tz)
                    e_dt = datetime.fromisoformat(e["dateTime"]).astimezone(tz)
                    slots.append(f"{s_dt:%H:%M} bis {e_dt:%H:%M}")
                else:
                    slots.append("ganztägig belegt")
            result[tag.isoformat()] = slots
        return result

    def freie_zeitfenster(
        self,
        jetzt: datetime,
        tage: int = 10,
        von: int = 9,
        bis: int = 18,
        mindestens_min: int = 60,
        max_tage: int = 7,
    ) -> list[str]:
        """Freie Zeitfenster an Werktagen ab morgen, z. B. "Do 05.11.2026: 09:00 bis 12:00, 14:00 bis 18:00".

        Nur Uhrzeiten, keine Titel. Ganztaegige Eintraege blockieren den Tag nicht
        (meist Fristen oder Erinnerungen), als frei markierte Termine zaehlen nicht.
        """
        tz = ZoneInfo(self.tz_name)
        start_tag = jetzt.astimezone(tz).date() + timedelta(days=1)
        ende_tag = start_tag + timedelta(days=tage)
        events = self._events(
            datetime.combine(start_tag, datetime.min.time(), tz),
            datetime.combine(ende_tag, datetime.min.time(), tz),
        )
        belegt: list[tuple[datetime, datetime]] = []
        for event in events:
            if event.get("transparency") == "transparent":
                continue
            s, e = event.get("start", {}), event.get("end", {})
            if "dateTime" in s and "dateTime" in e:
                belegt.append((datetime.fromisoformat(s["dateTime"]).astimezone(tz),
                               datetime.fromisoformat(e["dateTime"]).astimezone(tz)))
        kuerzel = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
        ergebnis: list[str] = []
        tag = start_tag
        while tag < ende_tag and len(ergebnis) < max_tage:
            if tag.weekday() < 5:
                beginn = datetime.combine(tag, datetime.min.time(), tz).replace(hour=von)
                schluss = beginn.replace(hour=bis)
                fenster: list[str] = []
                zeiger = beginn
                for b_start, b_ende in sorted(belegt):
                    if b_ende <= zeiger or b_start >= schluss:
                        continue
                    if (b_start - zeiger) >= timedelta(minutes=mindestens_min):
                        fenster.append(f"{zeiger:%H:%M} bis {b_start:%H:%M}")
                    zeiger = max(zeiger, b_ende)
                if (schluss - zeiger) >= timedelta(minutes=mindestens_min):
                    fenster.append(f"{zeiger:%H:%M} bis {schluss:%H:%M}")
                if fenster:
                    ergebnis.append(f"{kuerzel[tag.weekday()]} {tag:%d.%m.%Y}: " + ", ".join(fenster))
            tag += timedelta(days=1)
        return ergebnis

    def eintragen(
        self, vorschlag: TerminVorschlag, schluessel: str, betreff: str, gmail_link: str
    ) -> KalenderErgebnis:
        """Traegt den Termin ein, wenn er nicht schon existiert, und meldet Konflikte."""
        tz = ZoneInfo(self.tz_name)
        start, end = zeitraum(vorschlag, self.tz_name)

        # Schon vom Agenten eingetragen (Wiederholung derselben Mail)?
        existing = self._events(
            start - timedelta(days=1), end + timedelta(days=1),
            privateExtendedProperty=f"mailAgentKey={schluessel}",
        )
        if existing:
            return KalenderErgebnis(status="vorhanden", event_id=existing[0].get("id", ""))

        konflikte: list[str] = []
        for event in self._events(start, end):
            if event.get("transparency") == "transparent":
                continue
            s = event.get("start", {})
            same_title = aehnlicher_titel(event.get("summary", ""), vorschlag.titel)
            if same_title:
                return KalenderErgebnis(status="vorhanden", event_id=event.get("id", ""))
            if "dateTime" in s and not (vorschlag.ganztags or vorschlag.art == "frist"):
                s_dt = datetime.fromisoformat(s["dateTime"]).astimezone(tz)
                e_dt = datetime.fromisoformat(event["end"]["dateTime"]).astimezone(tz)
                konflikte.append(f"{s_dt:%d.%m. %H:%M} bis {e_dt:%H:%M}")

        body = event_body(vorschlag, self.tz_name, schluessel, betreff, gmail_link)
        created = self.service.events().insert(calendarId=self.calendar_id, body=body).execute()
        return KalenderErgebnis(status="eingetragen", event_id=created.get("id", ""), konflikte=konflikte)
