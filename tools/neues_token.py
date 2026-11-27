"""Erzeugt ein Gmail-Token NUR mit lesen + Entwuerfe (kein gmail.send, kein gmail.modify).

Der Inhaber fuehrt das einmal je Konto auf dem Mac aus (Browser-Freigabe noetig):
  /opt/homebrew/opt/python@3.14/bin/python3.14 tools/neues_token.py \
      --konto second@example.com --ziel ~/.gmail_token_second_agent.json

Hinweis: Auch gmail.compose erlaubt technisch das Senden von Entwuerfen. Die
Kein-Senden-Garantie kommt aus der Sperre im Code (google_guard.py). Das neue
Token entfernt aber gmail.send und gmail.modify, die das alte Token von
second noch hat.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--konto", required=True, help="nur als Hinweis im Browser (login_hint)")
    parser.add_argument("--ziel", required=True)
    parser.add_argument("--client", default=str(Path.home() / ".gmail_credentials.json"))
    args = parser.parse_args()

    flow = InstalledAppFlow.from_client_secrets_file(args.client, SCOPES)
    creds = flow.run_local_server(port=0, login_hint=args.konto, prompt="consent")
    target = Path(os.path.expanduser(args.ziel))
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(creds.to_json())
    granted = json.loads(creds.to_json()).get("scopes")
    print(f"Token gespeichert: {target} (Rechte 600), Scopes: {granted}")


if __name__ == "__main__":
    main()
