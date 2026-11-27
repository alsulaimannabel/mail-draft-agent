"""Konfiguration aus Umgebungsvariablen und der Konten-Datei.

Alle Werte kommen aus der Umgebung (Server-.env) bzw. aus Dateien unter
/secrets. Im Code stehen keine Hostnamen, IDs oder Zugangsdaten fest.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "ja", "yes", "on")


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else default


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class AccountConfig:
    """Ein ueberwachtes Gmail-Postfach."""

    email: str
    gmail_token: str
    # Nur im Konto, in dem Mails an official@ ankommen, wird die
    # Absender-Regel official@ angewendet.
    official_route: bool = False


@dataclass(frozen=True)
class Settings:
    """Gesamte Laufzeit-Konfiguration."""

    data_dir: Path
    accounts: tuple[AccountConfig, ...]
    port: int = 8080
    timezone: str = "Europe/Berlin"

    # Push-Endpunkt
    push_secret: str = ""
    oidc_audience: str = ""
    oidc_email: str = ""
    pubsub_topic: str = ""

    # Kalender
    calendar_aktiv: bool = True
    calendar_token: str = ""
    calendar_id: str = "primary"

    # Absender-Regel official@
    official_address: str = "official@bücher.example"
    official_display: str = "Beispiel-Produkt"
    official_cc: str = "owner@example.com"
    owner_display: str = "Max Muster"

    # KI
    claude_bin: str = "claude"
    claude_model: str = "sonnet"
    llm_timeout: int = 240
    limit_retry_minuten: int = 30
    api_fallback_aktiv: bool = False
    api_model: str = "claude-haiku-4-5"
    api_deckel_eur: float = 5.0
    api_preis_input_usd_mtok: float = 1.0
    api_preis_output_usd_mtok: float = 5.0
    eur_pro_usd: float = 1.0

    # Telegram (standardmaessig aus)
    telegram_aktiv: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Nur fuer Tests: verarbeitet ausschliesslich Mails mit diesem Betreff-Anfang
    nur_betreff_prefix: str = ""

    # Betrieb
    watch_intervall_stunden: int = 24
    queue_intervall_minuten: int = 10
    max_versuche: int = 5
    extra_own_addresses: tuple[str, ...] = field(default_factory=tuple)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mail_agent.db"

    def own_addresses(self) -> set[str]:
        """Alle Adressen, die der Inhaber gehoeren (eigene Mails werden uebersprungen)."""
        addresses = {a.email.lower() for a in self.accounts}
        addresses.add(self.official_address.lower())
        addresses.add(to_ascii_address(self.official_address).lower())
        addresses.update(a.lower() for a in self.extra_own_addresses)
        return addresses


def to_ascii_address(address: str) -> str:
    """Wandelt den Domain-Teil einer Adresse in Punycode (IDNA) um."""
    if "@" not in address:
        return address
    local, domain = address.rsplit("@", 1)
    try:
        ascii_domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        ascii_domain = domain
    return f"{local}@{ascii_domain}"


def load_accounts(path: str) -> tuple[AccountConfig, ...]:
    """Liest die Konten-Datei (JSON-Liste)."""
    with open(path, encoding="utf-8") as handle:
        raw = json.load(handle)
    return tuple(
        AccountConfig(
            email=item["email"].lower(),
            gmail_token=item["gmail_token"],
            official_route=bool(item.get("official_route", False)),
        )
        for item in raw
    )


def load_settings() -> Settings:
    """Baut die Settings aus der Umgebung."""
    data_dir = Path(os.environ.get("MA_DATA_DIR", "./data"))
    accounts_file = os.environ.get("MA_ACCOUNTS_FILE", "./accounts.json")
    extra = tuple(
        a.strip() for a in os.environ.get("MA_EXTRA_OWN_ADDRESSES", "").split(",") if a.strip()
    )
    return Settings(
        data_dir=data_dir,
        accounts=load_accounts(accounts_file),
        port=_int("MA_PORT", 8080),
        timezone=os.environ.get("MA_TIMEZONE", "Europe/Berlin"),
        push_secret=os.environ.get("MA_PUSH_SECRET", ""),
        oidc_audience=os.environ.get("MA_OIDC_AUDIENCE", ""),
        oidc_email=os.environ.get("MA_OIDC_EMAIL", ""),
        pubsub_topic=os.environ.get("MA_PUBSUB_TOPIC", ""),
        calendar_aktiv=_bool("MA_CALENDAR_AKTIV", True),
        calendar_token=os.environ.get("MA_CALENDAR_TOKEN", ""),
        calendar_id=os.environ.get("MA_CALENDAR_ID", "primary"),
        official_address=os.environ.get("MA_OFFICIAL_ADDRESS", "official@bücher.example"),
        official_display=os.environ.get("MA_OFFICIAL_DISPLAY", "Beispiel-Produkt"),
        official_cc=os.environ.get("MA_OFFICIAL_CC", "owner@example.com"),
        owner_display=os.environ.get("MA_OWNER_DISPLAY", "Max Muster"),
        claude_bin=os.environ.get("MA_CLAUDE_BIN", "claude"),
        claude_model=os.environ.get("MA_CLAUDE_MODEL", "sonnet"),
        llm_timeout=_int("MA_LLM_TIMEOUT", 240),
        limit_retry_minuten=_int("MA_LIMIT_RETRY_MINUTEN", 30),
        api_fallback_aktiv=_bool("MA_API_FALLBACK_AKTIV", False),
        api_model=os.environ.get("MA_API_MODEL", "claude-haiku-4-5"),
        api_deckel_eur=_float("MA_API_DECKEL_EUR", 5.0),
        api_preis_input_usd_mtok=_float("MA_API_PREIS_INPUT_USD_MTOK", 1.0),
        api_preis_output_usd_mtok=_float("MA_API_PREIS_OUTPUT_USD_MTOK", 5.0),
        eur_pro_usd=_float("MA_EUR_PRO_USD", 1.0),
        telegram_aktiv=_bool("MA_TELEGRAM_AKTIV", False),
        telegram_bot_token=os.environ.get("MA_TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.environ.get("MA_TELEGRAM_CHAT_ID", ""),
        nur_betreff_prefix=os.environ.get("MA_NUR_BETREFF_PREFIX", ""),
        watch_intervall_stunden=_int("MA_WATCH_INTERVALL_STUNDEN", 24),
        queue_intervall_minuten=_int("MA_QUEUE_INTERVALL_MINUTEN", 10),
        max_versuche=_int("MA_MAX_VERSUCHE", 5),
        extra_own_addresses=extra,
    )
