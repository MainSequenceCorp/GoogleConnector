"""Gmail metadata, exact reviewed body retrieval, and normalized message text."""

import base64
import hashlib
import json
import re
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import quote, urlencode

import httpx
from pydantic import BaseModel, TypeAdapter

from src.contacts import ContactCandidate
from src.gmail_contract import (
    Address,
    GmailCorrespondents,
    GmailIdentifier,
    GmailSearch,
    MessageFields,
)
from src.provider_http import ProviderReadError, google_json, page_token

ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"
METADATA_FIELDS = "id,threadId,internalDate"
THREAD_FIELDS = "id,messages(id,threadId,internalDate)"
IDENTIFIER = TypeAdapter(GmailIdentifier)
MAX_THREAD_MESSAGES = 1000


class TextFromHtml(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "head"}:
            self.hidden += 1
        elif not self.hidden and tag in {"p", "br", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "head"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def fingerprint(message):
    return hashlib.sha256(
        json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def publication_message(message):
    """Use a stable UTC timestamp across the reviewed payload and CRM storage."""
    if not message.get("sent_at"):
        return message
    stamp = datetime.fromisoformat(message["sent_at"]).astimezone(UTC)
    return {**message, "sent_at": stamp.isoformat().replace("+00:00", "Z")}


def header_map(payload):
    result = {}
    for header in payload.get("headers") or []:
        if not isinstance(header, dict):
            continue
        name, value = header.get("name"), header.get("value")
        if isinstance(name, str) and isinstance(value, str):
            name = name.lower()
            try:
                decoded = str(make_header(decode_header(value)))
            except (LookupError, UnicodeError, ValueError):
                decoded = value
            result[name] = result.get(name, "") + (", " if name in result else "") + decoded
    return result


def addresses(value):
    output = []
    for name, email in getaddresses([value]):
        if email:
            output.append(Address(email=email, name=name or None).model_dump(mode="json"))
    return output


class GmailCorrespondentPage(BaseModel):
    items: list[ContactCandidate]
    next_page_token: str | None


class GoogleGmail:
    def __init__(self, http: httpx.Client):
        self.http = http

    def get(self, access: str, path: str, params: dict) -> dict:
        return google_json(self.http, ROOT + path, access, params)

    def _search_page(self, access: str, query: GmailSearch):
        selection = f"({query.query.strip()}) after:{int(query.time_min.timestamp())} before:{int(query.time_max.timestamp())}"
        return self.get(
            access,
            "/messages",
            {
                "q": selection,
                "maxResults": 25,
                **({"pageToken": query.page_token} if query.page_token else {}),
            },
        )

    def _search_headers(self, access, query, headers):
        page = self._search_page(access, query)
        result = []
        entries = page.get("messages") or []
        if not isinstance(entries, list):
            raise ProviderReadError("Google returned invalid Gmail search data")
        for item in entries[:25]:
            try:
                identifier = IDENTIFIER.validate_python(item["id"])
                raw = self.get(
                    access,
                    f"/messages/{identifier}",
                    {"format": "metadata", "metadataHeaders": headers},
                )
                if raw.get("id", identifier) != identifier:
                    raise ValueError
                result.append((identifier, header_map(raw.get("payload", {}))))
            except (KeyError, ValueError, TypeError, AttributeError):
                raise ProviderReadError("Google returned invalid Gmail search metadata") from None
        return result, page_token(page)

    def search(self, access: str, query: GmailSearch):
        messages, token = self._search_headers(access, query, ["From", "To", "Subject", "Date"])
        return {
            "items": [
                {
                    "message_id": identifier,
                    "subject": headers.get("subject", ""),
                    "from": headers.get("from", ""),
                    "date": headers.get("date", ""),
                }
                for identifier, headers in messages
            ],
            "next_page_token": token,
        }

    def correspondents(self, access: str, query: GmailCorrespondents, grant):
        messages, token = self._search_headers(access, query.search(), ["From", "To", "Cc"])
        own_email = (grant.display_email or "").casefold()
        people = {}
        for _, headers in messages:
            addresses = getaddresses([headers.get(key, "") for key in ("from", "to", "cc")])
            for name, address in addresses:
                email = address.strip().casefold()
                if (
                    not email
                    or "@" not in email
                    or len(email) > 320
                    or email == own_email
                    or email in people
                ):
                    continue
                parts = name.strip().split(None, 1)
                people[email] = ContactCandidate(
                    external_id=f"gmail:{email}",
                    source="gmail",
                    first_name=parts[0][:255] if parts else None,
                    last_name=parts[1][:255] if len(parts) > 1 else None,
                    email=email,
                    emails=[email],
                )
        # Only ContactsPage enforces 50 results. Keep a complete Gmail source page of 25 messages.
        return GmailCorrespondentPage(items=list(people.values()), next_page_token=token)

    def message(self, access, message_id, display_email, *, authorize_inline=None):
        raw = self.get(access, "/messages/" + quote(message_id, safe=""), {"format": "full"})
        if raw.get("id") != message_id:
            raise ProviderReadError("Google returned a different email")
        try:
            return self.parse(access, raw, display_email, authorize_inline)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ProviderReadError(
                "Selected email cannot be captured completely within supported text limits"
            ) from None

    def parse(self, access, raw, display_email, authorize_inline):
        message_id = IDENTIFIER.validate_python(raw["id"])
        thread_id = IDENTIFIER.validate_python(raw["threadId"])
        payload = raw.get("payload", {})
        headers = header_map(payload)
        sender = addresses(headers.get("from", ""))
        if len(sender) != 1:
            raise ProviderReadError("Selected email needs one identifiable sender")
        plain, html = [], []
        visited = 0

        def parts(part):
            nonlocal visited
            visited += 1
            if visited > 1000:
                raise ProviderReadError("Email MIME structure is too large")
            mime = part.get("mimeType", "").lower()
            if mime in {"text/plain", "text/html"} and not part.get("filename"):
                body = part.get("body", {})
                data = body.get("data")
                attachment = body.get("attachmentId")
                if not data and attachment:
                    if not isinstance(attachment, str) or not re.fullmatch(
                        r"[A-Za-z0-9_=-]{1,2048}", attachment
                    ):
                        raise ValueError("Invalid Gmail inline text ID")
                    if authorize_inline is not None:
                        authorize_inline()
                    data = self.get(
                        access,
                        f"/messages/{message_id}/attachments/{quote(attachment, safe='')}",
                        {},
                    ).get("data")
                if data:
                    if not isinstance(data, str) or len(data) > 1000000:
                        raise ProviderReadError("Selected email body is too large")
                    decoded = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
                    content_type = Message()
                    content_type["Content-Type"] = header_map(part).get("content-type", mime)
                    text = decoded.decode(
                        content_type.get_content_charset() or "utf-8", errors="strict"
                    )
                    (plain if mime == "text/plain" else html).append(text)
            for child in part.get("parts", []):
                parts(child)

        try:
            parts(payload)
            if plain:
                body_text = "\n".join(plain)
            else:
                parser = TextFromHtml()
                parser.feed("\n".join(html))
                body_text = "".join(parser.parts).strip()
            date = None
            if headers.get("date"):
                try:
                    date = parsedate_to_datetime(headers["date"])
                    if date.tzinfo is None:
                        date = None
                except (ValueError, TypeError, OverflowError):
                    pass
            rfc = headers.get("message-id") or None
            if rfc and len(rfc) > 1000:
                raise ValueError("Message ID too long")
            url = "https://mail.google.com/mail/?" + urlencode({"authuser": display_email})
            url += (
                "#search/" + quote("rfc822msgid:" + rfc.strip("<>"), safe="")
                if rfc
                else "#all/" + quote(thread_id, safe="")
            )
            content = MessageFields(
                sender=sender[0],
                to=addresses(headers.get("to", "")),
                cc=addresses(headers.get("cc", "")),
                subject=headers.get("subject", ""),
                sent_at=date,
                body_text=body_text,
                body_state="complete" if plain or html else "unavailable",
                original_url=url,
            )
            internal = int(raw["internalDate"])
            if internal < 0:
                raise ValueError("Invalid Gmail date")
            return {
                **content.model_dump(mode="json"),
                "provider_message_id": message_id,
                "provider_thread_id": thread_id,
                "internal_date_ms": internal,
                "rfc_message_id": rfc,
            }
        except (ValueError, LookupError, UnicodeError, KeyError, RecursionError) as exc:
            raise ProviderReadError(
                "Selected email cannot be captured completely within supported text limits"
            ) from exc

    def metadata(self, access: str, message_id: str):
        raw = self.get(
            access, f"/messages/{message_id}", {"format": "metadata", "fields": METADATA_FIELDS}
        )
        try:
            if raw["id"] != message_id:
                raise ValueError
            occurred = int(raw["internalDate"])
            if occurred < 0:
                raise ValueError
            return {
                "message_id": message_id,
                "thread_id": IDENTIFIER.validate_python(raw["threadId"]),
                "internal_date_ms": occurred,
            }
        except (KeyError, TypeError, ValueError):
            raise ProviderReadError("Google returned invalid Gmail message metadata") from None

    def thread(self, access: str, thread_id: str) -> list[dict]:
        raw = self.get(
            access, f"/threads/{thread_id}", {"format": "metadata", "fields": THREAD_FIELDS}
        )
        try:
            if raw["id"] != thread_id or not isinstance(raw.get("messages"), list):
                raise ValueError
            if len(raw["messages"]) > MAX_THREAD_MESSAGES:
                raise ProviderReadError(
                    "Conversation exceeds 1000 messages; review individual messages"
                )
            seen = set()
            items = []
            for item in raw["messages"]:
                identifier = IDENTIFIER.validate_python(item["id"])
                occurred = int(item["internalDate"])
                if item["threadId"] != thread_id or occurred < 0 or identifier in seen:
                    raise ValueError
                seen.add(identifier)
                items.append({"message_id": identifier, "internal_date_ms": occurred})
            return sorted(items, key=lambda item: (item["internal_date_ms"], item["message_id"]))
        except (KeyError, TypeError, ValueError):
            raise ProviderReadError("Google returned invalid Gmail conversation metadata") from None
