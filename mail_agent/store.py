"""SQLite-Zustand: historyId je Konto, verarbeitete Mails, Warteschlange, API-Verbrauch.

Die Tabelle `messages` verhindert Doppelverarbeitung: eine Mail wird nur
verarbeitet, wenn ihr Datensatz neu angelegt oder aus der Warteschlange
faellig ist (atomar per SQL).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS account_state (
    email TEXT PRIMARY KEY,
    history_id INTEGER,
    watch_expiration_ms INTEGER,
    watch_renewed_at REAL,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
    account TEXT NOT NULL,
    message_id TEXT NOT NULL,
    thread_id TEXT,
    status TEXT NOT NULL,
    reason TEXT,
    draft_id TEXT,
    event_ids TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (account, message_id)
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    history_id INTEGER,
    created_at REAL NOT NULL,
    done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS api_usage (
    month TEXT PRIMARY KEY,
    eur REAL NOT NULL DEFAULT 0
);
"""

# Status-Werte einer Mail
IN_ARBEIT = "in_arbeit"
ENTWURF = "entwurf"
KEIN_BEDARF = "kein_bedarf"
UEBERSPRUNGEN = "uebersprungen"
WARTESCHLANGE = "warteschlange"
FEHLER = "fehler"

FINAL_STATES = {ENTWURF, KEIN_BEDARF, UEBERSPRUNGEN, FEHLER}


@dataclass
class MessageRow:
    account: str
    message_id: str
    status: str
    attempts: int
    draft_id: str | None
    reason: str | None


class Store:
    """Duenne, thread-sichere Schicht ueber SQLite."""

    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        self._lock = threading.RLock()

    # ---------- Konten ----------

    def get_history_id(self, account: str) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT history_id FROM account_state WHERE email=?", (account,)
            ).fetchone()
        return int(row[0]) if row and row[0] is not None else None

    def set_history_id(self, account: str, history_id: int, force: bool = False) -> None:
        """Setzt die historyId; ohne force nur vorwaerts (nie zurueck)."""
        with self._lock:
            current = self.get_history_id(account)
            if current is not None and not force and int(history_id) <= current:
                return
            self._conn.execute(
                "INSERT INTO account_state(email, history_id, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(email) DO UPDATE SET history_id=excluded.history_id, "
                "updated_at=excluded.updated_at",
                (account, int(history_id), time.time()),
            )

    def set_watch(self, account: str, expiration_ms: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO account_state(email, watch_expiration_ms, watch_renewed_at, updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(email) DO UPDATE SET "
                "watch_expiration_ms=excluded.watch_expiration_ms, "
                "watch_renewed_at=excluded.watch_renewed_at, updated_at=excluded.updated_at",
                (account, int(expiration_ms), time.time(), time.time()),
            )

    def get_watch(self, account: str) -> tuple[int | None, float | None]:
        with self._lock:
            row = self._conn.execute(
                "SELECT watch_expiration_ms, watch_renewed_at FROM account_state WHERE email=?",
                (account,),
            ).fetchone()
        if not row:
            return None, None
        return row[0], row[1]

    # ---------- Mails ----------

    def claim_message(self, account: str, message_id: str, now: float | None = None) -> bool:
        """Beansprucht eine Mail zur Verarbeitung.

        True, wenn die Mail neu ist oder in der Warteschlange faellig war.
        False, wenn sie schon verarbeitet ist oder gerade bearbeitet wird.
        """
        now = time.time() if now is None else now
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO messages(account, message_id, status, attempts, updated_at) "
                "VALUES(?,?,?,1,?)",
                (account, message_id, IN_ARBEIT, now),
            )
            if cur.rowcount == 1:
                return True
            cur = self._conn.execute(
                "UPDATE messages SET status=?, attempts=attempts+1, updated_at=? "
                "WHERE account=? AND message_id=? AND status=? "
                "AND (next_attempt_at IS NULL OR next_attempt_at<=?)",
                (IN_ARBEIT, now, account, message_id, WARTESCHLANGE, now),
            )
            return cur.rowcount == 1

    def release_message(self, account: str, message_id: str) -> None:
        """Gibt eine beanspruchte Mail wieder frei (z. B. Testfilter)."""
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages WHERE account=? AND message_id=? AND status=?",
                (account, message_id, IN_ARBEIT),
            )

    def finish_message(
        self,
        account: str,
        message_id: str,
        status: str,
        reason: str = "",
        thread_id: str | None = None,
        draft_id: str | None = None,
        event_ids: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET status=?, reason=?, thread_id=COALESCE(?, thread_id), "
                "draft_id=COALESCE(?, draft_id), event_ids=COALESCE(?, event_ids), "
                "next_attempt_at=NULL, updated_at=? WHERE account=? AND message_id=?",
                (status, reason[:200], thread_id, draft_id, event_ids, time.time(), account, message_id),
            )

    def defer_message(self, account: str, message_id: str, retry_at: float, reason: str) -> None:
        """Legt eine Mail in die Warteschlange (z. B. Abo-Limit erreicht)."""
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET status=?, reason=?, next_attempt_at=?, updated_at=? "
                "WHERE account=? AND message_id=?",
                (WARTESCHLANGE, reason[:200], retry_at, time.time(), account, message_id),
            )

    def get_message(self, account: str, message_id: str) -> MessageRow | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT account, message_id, status, attempts, draft_id, reason FROM messages "
                "WHERE account=? AND message_id=?",
                (account, message_id),
            ).fetchone()
        return MessageRow(*row) if row else None

    def due_queue(self, now: float | None = None) -> list[tuple[str, str]]:
        now = time.time() if now is None else now
        with self._lock:
            rows = self._conn.execute(
                "SELECT account, message_id FROM messages WHERE status=? "
                "AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY updated_at",
                (WARTESCHLANGE, now),
            ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def recover_stale(self, older_than_s: float = 600) -> int:
        """Mails, die bei einem Absturz in Arbeit haengen blieben, zurueck in die Warteschlange."""
        limit = time.time() - older_than_s
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET status=?, next_attempt_at=NULL, reason='nach Absturz' "
                "WHERE status=? AND updated_at<?",
                (WARTESCHLANGE, IN_ARBEIT, limit),
            )
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) FROM messages GROUP BY status"
            ).fetchall()
        return {r[0]: r[1] for r in rows}

    # ---------- Jobs (Push-Benachrichtigungen) ----------

    def add_job(self, account: str, history_id: int | None) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO jobs(account, history_id, created_at) VALUES(?,?,?)",
                (account, history_id, time.time()),
            )
        return int(cur.lastrowid)

    def next_job(self) -> tuple[int, str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, account FROM jobs WHERE done=0 ORDER BY id LIMIT 1"
            ).fetchone()
        return (int(row[0]), row[1]) if row else None

    def finish_jobs_for(self, account: str, up_to_id: int) -> None:
        """Erledigt alle offenen Jobs eines Kontos bis einschliesslich up_to_id.

        Mehrere Pushes fuer dasselbe Konto werden so mit einem Sync abgedeckt.
        """
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET done=1 WHERE account=? AND id<=? AND done=0", (account, up_to_id)
            )

    def open_jobs(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM jobs WHERE done=0").fetchone()[0])

    # ---------- API-Verbrauch ----------

    def api_spent_eur(self, month: str) -> float:
        with self._lock:
            row = self._conn.execute("SELECT eur FROM api_usage WHERE month=?", (month,)).fetchone()
        return float(row[0]) if row else 0.0

    def add_api_spent(self, month: str, eur: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO api_usage(month, eur) VALUES(?,?) "
                "ON CONFLICT(month) DO UPDATE SET eur=eur+excluded.eur",
                (month, eur),
            )
