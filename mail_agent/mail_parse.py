"""Zerlegt Gmail-API-Nachrichten (format=full) in ein einfaches Objekt."""

from __future__ import annotations

import base64
import html
import re
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

MAX_BODY_CHARS = 20000


@dataclass
class ParsedMail:
    """Die Teile einer Mail, die der Agent braucht."""

    id: str
    thread_id: str
    label_ids: list[str]
    headers: dict[str, list[str]]
    subject: str
    from_name: str
    from_addr: str
    reply_to: list[str]
    to: list[str]
    cc: list[str]
    message_id_header: str
    references: str
    date_header: str
    internal_date_ms: int
    body: str
    attachments: list[str] = field(default_factory=list)

    def header(self, name: str) -> str:
        values = self.headers.get(name.lower(), [])
        return values[0] if values else ""

    def recipient_headers(self) -> list[str]:
        """Alle Kopfzeilen, die einen Empfaenger nennen koennen."""
        names = ("to", "cc", "delivered-to", "x-original-to", "x-forwarded-to", "envelope-to")
        result: list[str] = []
        for name in names:
            result.extend(self.headers.get(name, []))
        return result


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:  # type: ignore[override]
        if tag in ("script", "style", "head"):
            self._skip += 1
        if tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw_html: str) -> str:
    """Sehr einfache HTML-zu-Text-Umwandlung ohne Fremdbibliothek."""
    parser = _TextExtractor()
    try:
        parser.feed(raw_html)
    except Exception:  # noqa: BLE001 (kaputtes HTML: Rohtext ohne Tags verwenden)
        return re.sub(r"<[^>]+>", " ", raw_html)
    text = html.unescape("".join(parser.parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _decode(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _walk(part: dict, plain: list[str], htmls: list[str], attachments: list[str]) -> None:
    mime = part.get("mimeType", "")
    body = part.get("body", {}) or {}
    filename = part.get("filename") or ""
    if filename:
        attachments.append(filename)
    elif mime == "text/plain" and body.get("data"):
        plain.append(_decode(body["data"]))
    elif mime == "text/html" and body.get("data"):
        htmls.append(_decode(body["data"]))
    for child in part.get("parts", []) or []:
        _walk(child, plain, htmls, attachments)


def _addresses(values: list[str]) -> list[str]:
    return [addr.lower() for _, addr in getaddresses(values) if addr]


def parse_message(msg: dict) -> ParsedMail:
    """Wandelt die Antwort von users.messages.get(format=full) um."""
    payload = msg.get("payload", {}) or {}
    headers: dict[str, list[str]] = {}
    for item in payload.get("headers", []) or []:
        headers.setdefault(item["name"].lower(), []).append(item["value"])

    plain: list[str] = []
    htmls: list[str] = []
    attachments: list[str] = []
    _walk(payload, plain, htmls, attachments)
    if plain:
        body = "\n".join(plain)
    elif htmls:
        body = html_to_text("\n".join(htmls))
    else:
        body = msg.get("snippet", "")
    body = body.replace("\r\n", "\n")[:MAX_BODY_CHARS]

    def first(name: str) -> str:
        values = headers.get(name, [])
        return values[0] if values else ""

    from_name, from_addr = parseaddr(first("from"))
    return ParsedMail(
        id=msg["id"],
        thread_id=msg.get("threadId", ""),
        label_ids=list(msg.get("labelIds", []) or []),
        headers=headers,
        subject=first("subject"),
        from_name=from_name,
        from_addr=from_addr.lower(),
        reply_to=_addresses(headers.get("reply-to", [])),
        to=_addresses(headers.get("to", [])),
        cc=_addresses(headers.get("cc", [])),
        message_id_header=first("message-id").strip(),
        references=first("references").strip(),
        date_header=first("date"),
        internal_date_ms=int(msg.get("internalDate", "0") or 0),
        body=body,
        attachments=attachments,
    )
