# Mail Agent

An inbox assistant that **drafts replies but can never send them**. It watches one or more Gmail inboxes, decides whether a new mail needs an answer, writes a reply draft in the owner's style inside the same thread, and puts dates it finds into Google Calendar after checking them against the mail text. A human reads every draft and decides.

Built as a personal tool and tested end to end against real Gmail and Calendar. Prompts and code comments are in German.

## How it works

1. Gmail `users.watch` publishes new mail to a Pub/Sub topic.
2. A push subscription calls `https://<domain>/pubsub/push/<MA_PUSH_SECRET>`. The endpoint checks the secret path (and optionally the Pub/Sub OIDC token), stores a job in SQLite and returns 204 immediately.
3. A single worker fetches everything since the last `historyId`. Duplicate pushes never create duplicate drafts (atomic claim per message).
4. A rule based pre-filter (`classify.py`) skips own mail, ads, social networks, newsletters (`List-Unsubscribe`, `Precedence: bulk`) without calling a model. Automated mail only goes to date detection, never to a draft.
5. Model call (`claude -p`, Claude Code CLI in headless mode, structured output via `--json-schema`, no tools, no MCP, no session): reply needed yes or no, draft in the owner's style (`mail_agent/stil.md`), dates with a verbatim quote as evidence.
6. **Dates are verified, not trusted:** the quote must appear word for word in the mail and contain the date, otherwise the date is dropped. Duplicates are detected, colours mark urgency, calendar conflicts appear as a note at the top of the draft.
7. Draft with correct `threadId`, `In-Reply-To`, `References` and `Re:` subject. If a draft already exists or the owner already replied, nothing new is created.
8. Optional send-as route: mail to a shared product address is answered from that address with the owner in Cc.

## No-send guarantee

- Every Google API call goes through `GuardedHttpRequest` (`mail_agent/google_guard.py`). Only an allow list of methods passes (read, watch, create draft, read and insert calendar events). `messages.send`, `drafts.send`, `drafts.update`, `drafts.delete`, `trash`, `modify`, `delete` and `events.delete` are rejected before any request reaches the network.
- `tests/test_no_send.py` builds the real Google clients and proves that sending raises, that no source file calls `send`, and that every service is built with the guard.
- The `gmail.compose` scope would technically allow sending. The guarantee comes from the code level guard, not from the scope.

## Model and cost

- Main path: Claude Code CLI in the container, authenticated with a long lived subscription token (`claude setup-token`). `ANTHROPIC_API_KEY` is removed for the CLI call so the subscription is used (tested).
- Rate limit reached: the mail waits in a queue and is retried later. No free third party models, because mails contain personal data.
- Optional and off by default: Anthropic API fallback with a hard monthly cap, and a Telegram ping for important mail (without mail content).

## Privacy in logs

Logs contain only message IDs, status, a masked account and the subject cut to 40 characters. No mail body, no draft text (`test_logs_ohne_mailinhalt`). Calendar conflicts are passed to the model without event titles.

## Project structure

```
mail_agent/
  app.py            Kommandozeile und Verdrahtung (serve, watch, stop-watch, init, sync, status)
  server.py         Push-Endpunkt, Arbeiter, tägliche Watch-Erneuerung, Warteschlange
  processor.py      Ablauf je Mail
  classify.py       regelbasierte Vorprüfung
  drafting.py       Entwurf als MIME (Thread-Kopfzeilen, Absender-Regel, ohne Gedankenstriche)
  termine.py        Datumsangaben, Belegprüfung, Farben, Kalender-Eintrag
  calendar_ops.py   Kalender lesen, Konflikte, Doppelungen, eintragen
  google_guard.py   Sperre aller nicht freigegebenen API-Methoden
  google_clients.py Gmail-Zugriff, Token-Erneuerung (Datei 600)
  llm.py            claude -p, optional API mit Deckel, Router
  prompt.py, stil.md  Prompt und Kurzfassung von des Inhabers Schreibstil
  store.py          SQLite (historyId, Mails, Jobs, API-Verbrauch)
tests/              Unit-Tests (pytest)
tools/e2e_gmail.py  End-to-End-Test gegen echtes Gmail und Kalender
tools/neues_token.py  Token nur mit readonly + compose erzeugen
tools/pubsub_subscription.py  Push-Subscription anlegen (erst nach Deploy)
```

## Run the tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q        # 82 unit tests
```

`tools/e2e_gmail.py` runs a full end to end test against real Gmail and Calendar. It only touches its own test mails (subject prefix `[MAILAGENT-TEST]`) and cleans up drafts and events afterwards.

## Configuration

Copy `.env.example` to `.env` and `accounts.example.json` to your secrets folder, then fill in your own values. Tokens and secrets never belong in the repository.

## Deploy

`docker-compose.yml` runs the agent read-only, without new privileges, with CPU and memory limits, behind Traefik with TLS. Build the image locally, load it on your server, mount `data/` and `secrets/`, run `python -m mail_agent.app init`, then `watch`.

## License

MIT
