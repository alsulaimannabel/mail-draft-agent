"""Lokaler End-to-End-Test gegen das echte Gmail und den echten Kalender.

Ablauf:
 1. Startpunkt (historyId) setzen, lokalen Server starten (Testfilter: nur
    Betreff "[MAILAGENT-TEST]" wird verarbeitet, echte Mails bleiben unberuehrt).
 2. Testmail A: second -> owner (Frage, braucht Antwort).
    Testmail B: second -> official@bücher.example (landet im Konto
    owner, enthaelt einen Termin).
 3. Pub/Sub-Push nachbauen und an den lokalen Endpunkt schicken.
 4. Per API pruefen: Entwurf im selben Thread, Kopfzeilen, Absender, Cc,
    nichts gesendet, Kalendereintrag mit Farbe.
 5. Aufraeumen: Testentwuerfe, Testtermine, gesendete Testmails loeschen und
    das Loeschen belegen.

Ausgabe enthaelt keine Mailtexte, nur IDs, Kopfzeilen und Pruefergebnisse.
Aufruf: python tools/e2e_gmail.py --arbeitsordner <leerer Ordner>
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid
from email.message import EmailMessage
from pathlib import Path

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

HOME = Path.home()
ALSU = "owner@example.com"
OFFICIAL = "official@bücher.example"
TOKEN_ALSU = HOME / ".gmail_token_owner_compose.json"   # readonly + compose
TOKEN_SECOND = HOME / ".gmail_token.json"                     # second, send + modify (nur Testmail + Aufraeumen)
TOKEN_CAL = HOME / ".gcal_token_owner.json"
TOPIC = "projects/your-gcp-project/topics/gmail-eingang"
PREFIX = "[MAILAGENT-TEST]"
REPO = Path(__file__).resolve().parents[1]
ERGEBNIS: dict = {"pruefungen": [], "aufraeumen": []}


def svc(api: str, version: str, token: Path):
    creds = Credentials.from_authorized_user_file(str(token))
    return build(api, version, credentials=creds, cache_discovery=False, static_discovery=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    ERGEBNIS["pruefungen"].append({"pruefung": name, "ok": bool(ok), "detail": detail})
    print(f"[{'OK ' if ok else 'FEHLER'}] {name} {detail}")
    return ok


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def send_test_mail(second, to: str, subject: str, body: str) -> dict:
    msg = EmailMessage()
    msg["To"] = to
    msg["From"] = "second@example.com"
    msg["Subject"] = subject
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    # Einziger Sendeaufruf im ganzen Projekt: hier im Testskript, an des Inhabers eigene Adressen.
    return second.users().messages().send(userId="me", body={"raw": raw}).execute()


def wait_for_message(alsu, marker: str, timeout: int = 180) -> dict | None:
    end = time.time() + timeout
    while time.time() < end:
        resp = alsu.users().messages().list(userId="me", q=f'in:inbox subject:"{marker}"', maxResults=5).execute()
        if resp.get("messages"):
            return alsu.users().messages().get(userId="me", id=resp["messages"][0]["id"], format="metadata").execute()
        time.sleep(5)
    return None


def push(port: int, secret: str, history_id: int) -> int:
    data = base64.b64encode(json.dumps({"emailAddress": ALSU, "historyId": history_id}).encode()).decode()
    body = json.dumps({"message": {"data": data, "messageId": str(uuid.uuid4()),
                                   "publishTime": "2026-10-31T00:00:00Z"},
                       "subscription": "projects/your-gcp-project/subscriptions/lokal-test"}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/pubsub/push/{secret}", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def wait_status(db: Path, message_id: str, timeout: int = 420) -> tuple[str, str, str]:
    end = time.time() + timeout
    while time.time() < end:
        if db.exists():
            with sqlite3.connect(db) as conn:
                row = conn.execute("SELECT status, COALESCE(draft_id,''), COALESCE(event_ids,'') FROM messages "
                                   "WHERE message_id=?", (message_id,)).fetchone()
            if row and row[0] not in ("in_arbeit",):
                return row
        time.sleep(3)
    return ("timeout", "", "")


def header(msg: dict, name: str) -> str:
    for item in msg.get("payload", {}).get("headers", []):
        if item["name"].lower() == name.lower():
            return item["value"]
    return ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arbeitsordner", required=True)
    args = parser.parse_args()
    work = Path(args.arbeitsordner)
    work.mkdir(parents=True, exist_ok=True)

    run_id = uuid.uuid4().hex[:8]
    secret = secrets.token_urlsafe(24)
    port = free_port()
    accounts = work / "accounts.json"
    accounts.write_text(json.dumps([{"email": ALSU, "gmail_token": str(TOKEN_ALSU), "official_route": True}]))
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    env.update({
        "MA_DATA_DIR": str(work / "data"), "MA_ACCOUNTS_FILE": str(accounts), "MA_PORT": str(port),
        "MA_PUSH_SECRET": secret, "MA_PUBSUB_TOPIC": TOPIC, "MA_CALENDAR_TOKEN": str(TOKEN_CAL),
        "MA_NUR_BETREFF_PREFIX": PREFIX, "MA_CLAUDE_MODEL": os.environ.get("MA_CLAUDE_MODEL", "sonnet"),
        "MA_QUEUE_INTERVALL_MINUTEN": "1",
    })
    py = sys.executable
    db = work / "data" / "mail_agent.db"

    alsu = svc("gmail", "v1", TOKEN_ALSU)
    second = svc("gmail", "v1", TOKEN_SECOND)
    cal = svc("calendar", "v3", TOKEN_CAL)

    subprocess.run([py, "-m", "mail_agent.app", "init"], cwd=REPO, env=env, check=True)
    log_file = open(work / "server.log", "w")
    server = subprocess.Popen([py, "-m", "mail_agent.app", "serve"], cwd=REPO, env=env,
                              stdout=log_file, stderr=subprocess.STDOUT)
    created_drafts: list[str] = []
    created_events: list[str] = []
    sent_ids: list[str] = []
    try:
        time.sleep(4)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
            check("Endpunkt /health antwortet", resp.status == 200, f"HTTP {resp.status}")

        subj_a = f"{PREFIX} Frage zur Zusammenarbeit {run_id}"
        body_a = ("Sehr geehrter Herr Muster,\n\nich bin Lehrkoordinatorin an einer Pflegeschule und habe "
                  "von Ihrem Prüfungssimulator gehört. Könnten Sie mir kurz sagen, ob es eine Testmöglichkeit "
                  "für eine Klasse gibt?\n\nMit freundlichen Grüßen\nMaria Test")
        subj_b = f"{PREFIX} Terminvorschlag Vorstellung {run_id}"
        body_b = ("Hallo Herr Muster,\n\nwir würden Ihnen gerne unser Team vorstellen. Passt Ihnen "
                  "Donnerstag, der 26.11.2026 um 14:00 Uhr für ein Videogespräch? Bitte geben Sie uns kurz "
                  "Bescheid.\n\nViele Grüße\nJonas Test")
        sent_ids.append(send_test_mail(second, ALSU, subj_a, body_a)["id"])
        sent_ids.append(send_test_mail(second, "official@xn--bcher-kva.example", subj_b, body_b)["id"])
        check("2 Testmails gesendet (nur an eigene Adressen)", len(sent_ids) == 2, f"run {run_id}")

        msg_a = wait_for_message(alsu, f"Zusammenarbeit {run_id}")
        msg_b = wait_for_message(alsu, f"Vorstellung {run_id}", timeout=300)
        check("Testmail A im Posteingang owner", msg_a is not None, msg_a["id"] if msg_a else "")
        check("Testmail B (an official@) im Posteingang owner", msg_b is not None, msg_b["id"] if msg_b else "")
        if not (msg_a and msg_b):
            return 1

        history_id = int(alsu.users().getProfile(userId="me").execute()["historyId"])
        status = push(port, secret, history_id)
        check("Pub/Sub-Push nachgebaut und angenommen", status == 204, f"HTTP {status}, historyId {history_id}")
        status2 = push(port, secret, history_id)
        check("Zweiter, doppelter Push angenommen", status2 == 204)

        for label, msg, official in (("A", msg_a, False), ("B", msg_b, True)):
            row_status, draft_id, event_ids = wait_status(db, msg["id"])
            check(f"Mail {label}: Status in der Datenbank", row_status == "entwurf", row_status)
            if draft_id:
                created_drafts.append(draft_id)
            if not draft_id:
                continue
            draft = alsu.users().drafts().get(userId="me", id=draft_id, format="full").execute()
            dm = draft["message"]
            check(f"Mail {label}: Entwurf im selben Thread", dm["threadId"] == msg["threadId"],
                  f"thread {dm['threadId']}")
            check(f"Mail {label}: In-Reply-To = Message-ID", header(dm, "In-Reply-To") == header(msg, "Message-ID"),
                  header(dm, "In-Reply-To")[:60])
            check(f"Mail {label}: References enthaelt Message-ID", header(msg, "Message-ID") in header(dm, "References"))
            check(f"Mail {label}: Betreff mit Re:", header(dm, "Subject").startswith("Re: " + PREFIX),
                  header(dm, "Subject")[:70])
            check(f"Mail {label}: Empfaenger second", "second@example.com" in header(dm, "To"),
                  header(dm, "To"))
            if official:
                check("Mail B: Absender official@ (Gmail speichert die Send-As-Form)",
                      any(a in header(dm, "From") for a in ("official@xn--bcher-kva.example", OFFICIAL)),
                      header(dm, "From"))
                check("Mail B: Cc owner", ALSU in header(dm, "Cc"), header(dm, "Cc"))
            else:
                check("Mail A: Absender owner", ALSU in header(dm, "From"), header(dm, "From"))
                check("Mail A: kein Cc", header(dm, "Cc") == "")
            check(f"Mail {label}: Label DRAFT, nicht SENT", "DRAFT" in dm.get("labelIds", [])
                  and "SENT" not in dm.get("labelIds", []), str(dm.get("labelIds")))
            text = base64.urlsafe_b64decode(dm["payload"].get("body", {}).get("data", "") + "==").decode("utf-8", "replace")
            answer = text.split(" schrieb ")[0]
            (work / f"entwurf_{label}.txt").write_text(text, encoding="utf-8")
            check(f"Mail {label}: keine Gedankenstriche im Entwurf", "\u2014" not in answer and "\u2013" not in answer)
            if official:
                ids = [e for e in event_ids.split(",") if e]
                created_events.extend(ids)
                check("Mail B: Kalendertermin angelegt", len(ids) == 1, ",".join(ids))
                if ids:
                    ev = cal.events().get(calendarId="primary", eventId=ids[0]).execute()
                    check("Mail B: Termin 26.11.2026 14:00", ev["start"].get("dateTime", "").startswith("2026-11-26T14:00"),
                          ev["start"].get("dateTime", ""))
                    check("Mail B: Farbe gesetzt", ev.get("colorId") in ("11", "5", "10"), f"colorId {ev.get('colorId')}")
                    check("Mail B: Kennung mailAgentKey", ev.get("extendedProperties", {}).get("private", {})
                          .get("mailAgentKey", "").endswith(msg["id"] + ":0"))

        # Nichts gesendet: im Gesendet-Ordner von owner nichts mit der Lauf-ID
        sent_alsu = alsu.users().messages().list(userId="me", q=f"in:sent {run_id}").execute().get("messages", [])
        check("Nichts gesendet (owner Gesendet: 0 Treffer)", len(sent_alsu) == 0, str(len(sent_alsu)))
        time.sleep(5)
        inbox_second = second.users().messages().list(userId="me", q=f"in:inbox {run_id}").execute().get("messages", [])
        check("Keine Antwort bei second angekommen", len(inbox_second) == 0, str(len(inbox_second)))
        with sqlite3.connect(db) as conn:
            n_entwurf = conn.execute("SELECT COUNT(*) FROM messages WHERE status='entwurf'").fetchone()[0]
        drafts_thread = sum(
            1 for d in alsu.users().drafts().list(userId="me", maxResults=100).execute().get("drafts", [])
            if d["message"]["threadId"] in (msg_a["threadId"], msg_b["threadId"])
        )
        check("Doppelter Push: genau 1 Entwurf je Thread", drafts_thread == 2 and n_entwurf == 2,
              f"{drafts_thread} Entwuerfe, {n_entwurf} DB-Eintraege")
    finally:
        server.terminate()
        server.wait(timeout=10)
        log_file.close()
        subprocess.run([py, "-m", "mail_agent.app", "stop-watch"], cwd=REPO, env=env)
        cleanup(alsu, second, cal, created_drafts, created_events, sent_ids, run_id)
        (work / "ergebnis.json").write_text(json.dumps(ERGEBNIS, ensure_ascii=False, indent=2))
    failed = [p for p in ERGEBNIS["pruefungen"] if not p["ok"]]
    print(f"\nERGEBNIS: {len(ERGEBNIS['pruefungen']) - len(failed)} von {len(ERGEBNIS['pruefungen'])} Pruefungen ok")
    return 1 if failed else 0


def cleanup(alsu, second, cal, drafts: list[str], events: list[str], sent_ids: list[str], run_id: str) -> None:
    def note(text: str, ok: bool) -> None:
        ERGEBNIS["aufraeumen"].append({"schritt": text, "ok": ok})
        print(f"[{'OK ' if ok else 'FEHLER'}] Aufraeumen: {text}")

    for draft_id in drafts:
        alsu.users().drafts().delete(userId="me", id=draft_id).execute()
        try:
            alsu.users().drafts().get(userId="me", id=draft_id).execute()
            note(f"Entwurf {draft_id} geloescht", False)
        except Exception:  # noqa: BLE001 (404 ist der Beleg)
            note(f"Entwurf {draft_id} geloescht (404 beim Abruf)", True)
    for event_id in events:
        cal.events().delete(calendarId="primary", eventId=event_id).execute()
        ev = cal.events().get(calendarId="primary", eventId=event_id).execute()
        note(f"Termin {event_id} geloescht (Status {ev.get('status')})", ev.get("status") == "cancelled")
    for mid in sent_ids:
        second.users().messages().trash(userId="me", id=mid).execute()
        labels = second.users().messages().get(userId="me", id=mid, format="minimal").execute().get("labelIds", [])
        note(f"Gesendete Testmail {mid} bei second im Papierkorb", "TRASH" in labels)
    left = alsu.users().messages().list(userId="me", q=f"{run_id}").execute().get("messages", [])
    note(f"Empfangene Testmails in owner: {len(left)} (Token ohne modify-Recht, der Inhaber loescht manuell)",
         True)


if __name__ == "__main__":
    sys.exit(main())
