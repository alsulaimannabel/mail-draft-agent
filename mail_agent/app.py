"""Verdrahtung und Kommandozeile.

Befehle:
  serve        Endpunkt plus Arbeiter starten (Standard im Container)
  watch        users.watch fuer alle Konten jetzt erneuern
  stop-watch   users.stop fuer alle Konten (Push abschalten)
  init         Startpunkt (historyId) je Konto auf jetzt setzen, ohne Altmails
  sync         ein Konto einmal synchronisieren (wie ein Push)
  status       Zaehler aus der Datenbank
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from functools import lru_cache

from .calendar_ops import Kalender
from .config import AccountConfig, Settings, load_settings
from .google_clients import GmailOps, build_service
from .llm import AnthropicApiBackend, ClaudeCliBackend, LlmRouter
from .notify import Notifier
from .processor import Verarbeiter, maske
from .store import Store

log = logging.getLogger("mail_agent")


def build_llm(settings: Settings, store: Store) -> LlmRouter:
    primary = ClaudeCliBackend(
        binary=settings.claude_bin,
        model=settings.claude_model,
        timeout_s=settings.llm_timeout,
        limit_retry_s=settings.limit_retry_minuten * 60,
    )
    fallback = None
    if settings.api_fallback_aktiv:
        import os

        key = os.environ.get("ANTHROPIC_API_KEY", "")
        if key:
            fallback = AnthropicApiBackend(
                api_key=key, model=settings.api_model, store=store, cap_eur=settings.api_deckel_eur,
                price_in_usd_mtok=settings.api_preis_input_usd_mtok,
                price_out_usd_mtok=settings.api_preis_output_usd_mtok,
                eur_per_usd=settings.eur_pro_usd,
            )
        else:
            log.warning("API-Ausweichweg aktiv, aber kein ANTHROPIC_API_KEY gesetzt")
    return LlmRouter(primary, fallback)


def build_verarbeiter(settings: Settings, store: Store) -> Verarbeiter:
    own = settings.own_addresses()

    @lru_cache(maxsize=8)
    def service_for(token: str):  # noqa: ANN202
        return build_service("gmail", "v1", token)

    def gmail_factory(account: AccountConfig) -> GmailOps:
        return GmailOps(service_for(account.gmail_token), account.email, own)

    kalender = None
    if settings.calendar_aktiv and settings.calendar_token:
        kalender = Kalender(build_service("calendar", "v3", settings.calendar_token),
                            settings.calendar_id, settings.timezone)
    notifier = Notifier(settings.telegram_aktiv, settings.telegram_bot_token, settings.telegram_chat_id)
    return Verarbeiter(settings, store, gmail_factory, build_llm(settings, store), kalender, notifier)


def renew_watches(settings: Settings, store: Store, verarbeiter: Verarbeiter) -> None:
    if not settings.pubsub_topic:
        log.warning("Kein Pub/Sub-Topic gesetzt, Watch wird nicht erneuert")
        return
    for account in settings.accounts:
        gmail = verarbeiter.gmail_factory(account)
        history_id, expiration = gmail.watch(settings.pubsub_topic)
        store.set_watch(account.email, expiration)
        if store.get_history_id(account.email) is None:
            store.set_history_id(account.email, history_id, force=True)
        log.info("Watch erneuert fuer %s, laeuft bis %s", maske(account.email), expiration)
    # Nach der Erneuerung einmal nachholen, falls Pushes verloren gingen
    for account in settings.accounts:
        verarbeiter.sync_account(account.email)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mail-agent")
    parser.add_argument("befehl", choices=["serve", "watch", "stop-watch", "init", "sync", "status"])
    parser.add_argument("--konto", default="")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    store = Store(settings.db_path)

    if args.befehl == "status":
        print(json.dumps({"mails": store.counts(), "offene_jobs": store.open_jobs()}, ensure_ascii=False))
        return 0

    verarbeiter = build_verarbeiter(settings, store)
    if args.befehl == "serve":
        from .server import serve

        serve(settings, store, verarbeiter, lambda: renew_watches(settings, store, verarbeiter))
        return 0
    if args.befehl == "watch":
        renew_watches(settings, store, verarbeiter)
        return 0
    if args.befehl == "stop-watch":
        for account in settings.accounts:
            verarbeiter.gmail_factory(account).stop()
            log.info("Watch gestoppt fuer %s", maske(account.email))
        return 0
    if args.befehl == "init":
        for account in settings.accounts:
            store.set_history_id(account.email, verarbeiter.gmail_factory(account).current_history_id(), force=True)
            log.info("Startpunkt gesetzt fuer %s", maske(account.email))
        return 0
    if args.befehl == "sync":
        results = verarbeiter.sync_account(args.konto)
        print(json.dumps([r.__dict__ for r in results], ensure_ascii=False, default=str))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
