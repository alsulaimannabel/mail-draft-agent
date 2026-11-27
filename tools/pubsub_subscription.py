"""Legt die Pub/Sub-Push-Subscription an (ERST NACH des Inhabers "deploy" ausfuehren).

Nutzt das vorhandene Token mit cloud-platform-Scope (~/.gcloud_token_owner.json),
weil gcloud auf dem Mac nicht installiert ist.

  /opt/homebrew/opt/python@3.14/bin/python3.14 tools/pubsub_subscription.py \
      --endpunkt "https://mail-agent.example.com/pubsub/push/<MA_PUSH_SECRET>" \
      --dienstkonto "<SA>@your-gcp-project.iam.gserviceaccount.com"

Ohne --dienstkonto wird keine OIDC-Pruefung eingerichtet (dann schuetzt nur der
geheime Pfad). Mit --trocken wird nur angezeigt, was angelegt wuerde.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

PROJECT = "your-gcp-project"
TOPIC = f"projects/{PROJECT}/topics/gmail-eingang"
NAME = f"projects/{PROJECT}/subscriptions/gmail-eingang-mail-agent"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpunkt", required=True)
    parser.add_argument("--dienstkonto", default="")
    parser.add_argument("--token", default=str(Path.home() / ".gcloud_token_owner.json"))
    parser.add_argument("--trocken", action="store_true")
    args = parser.parse_args()

    push_config: dict = {"pushEndpoint": args.endpunkt}
    if args.dienstkonto:
        push_config["oidcToken"] = {"serviceAccountEmail": args.dienstkonto, "audience": args.endpunkt}
    body = {"topic": TOPIC, "pushConfig": push_config, "ackDeadlineSeconds": 30,
            "messageRetentionDuration": "86400s",
            "retryPolicy": {"minimumBackoff": "10s", "maximumBackoff": "600s"}}
    shown = json.loads(json.dumps(body))
    shown["pushConfig"]["pushEndpoint"] = args.endpunkt.rsplit("/", 1)[0] + "/<geheim>"
    if shown["pushConfig"].get("oidcToken"):
        shown["pushConfig"]["oidcToken"]["audience"] = shown["pushConfig"]["pushEndpoint"]
    print(json.dumps(shown, indent=2, ensure_ascii=False))
    if args.trocken:
        print("Trockenlauf: nichts angelegt.")
        return
    creds = Credentials.from_authorized_user_file(os.path.expanduser(args.token))
    creds.refresh(Request())
    req = urllib.request.Request(
        f"https://pubsub.googleapis.com/v1/{NAME}", data=json.dumps(body).encode(), method="PUT",
        headers={"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        print("Angelegt:", json.loads(resp.read()).get("name"))


if __name__ == "__main__":
    main()
