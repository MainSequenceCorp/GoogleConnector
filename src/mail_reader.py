"""Subject-only Gmail discovery and bounded reads of one eligible message at a time."""

import base64
import re
from io import BytesIO
from urllib.parse import quote

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from src.gmail import IDENTIFIER, header_map
from src.provider_http import ProviderReadError


class SourceIssue(ValueError):
    """A selected source requires a readable document or a human decision."""


def eligible(labels, stream):
    labels = set(labels)
    return not labels.intersection({"DRAFT", "SPAM", "TRASH"}) and (
        "SENT" in labels if stream == "sent" else "INBOX" in labels and "SENT" not in labels
    )


class ImportMailbox:
    def __init__(self, gmail):
        self.gmail = gmail

    def subjects(self, token, stream, start, end, cursor, check):
        label = "SENT" if stream == "sent" else "INBOX"
        check()
        page = self.gmail.get(
            token,
            "/messages",
            {
                "labelIds": label,
                "q": f"after:{start - 1} before:{end}",
                "maxResults": 12,
                "fields": "messages(id),nextPageToken",
                **({"pageToken": cursor} if cursor else {}),
            },
        )
        results = []
        for entry in page.get("messages", []):
            check()
            uid = IDENTIFIER.validate_python(entry["id"])
            metadata = self.metadata(token, uid, stream)
            if metadata and start <= metadata["received"] < end:
                results.append((uid, metadata["subject"], metadata["labels"]))
        return results, page.get("nextPageToken")

    def user_labels(self, token):
        payload = self.gmail.get(token, "/labels", {"fields": "labels(id,name,type)"})
        return sorted(
            (
                {"id": label["id"], "display_name": label["name"]}
                for label in payload.get("labels", [])
                if label["type"].lower() == "user"
            ),
            key=lambda label: (label["display_name"].casefold(), label["id"]),
        )

    def metadata(self, token, uid, stream):
        headers = self.gmail.get(
            token,
            f"/messages/{quote(uid, safe='')}",
            {
                "format": "metadata",
                "metadataHeaders": "Subject",
                "fields": "id,internalDate,labelIds,payload(headers)",
            },
        )
        labels = headers.get("labelIds", [])
        if (
            headers.get("id") != uid
            or not isinstance(labels, list)
            or any(not isinstance(label, str) for label in labels)
        ):
            raise ProviderReadError("Gmail returned invalid message metadata")
        if not eligible(labels, stream):
            return None
        try:
            received = int(headers["internalDate"]) // 1000
        except (KeyError, TypeError, ValueError):
            raise ProviderReadError("Gmail returned an invalid message date") from None
        title = header_map(headers.get("payload", {})).get("subject", "")[:300]
        if re.search(r"(one.time|verification|security|login) (code|password)", title, re.I):
            title = ""
        return {
            "subject": title,
            "labels": labels,
            "received": received,
        }

    def passages(self, token, uid, stream, title, email, allow_pdf, check, *, check_labels=None):
        check()
        doc = self.gmail.get(token, f"/messages/{quote(uid, safe='')}", {"format": "full"})
        if doc.get("id") != uid or not eligible(doc.get("labelIds", []), stream):
            raise ProviderReadError("The selected message left the enrolled stream")
        if header_map(doc["payload"]).get("subject", "")[:300] != title:
            raise ProviderReadError("The selected message changed after subject classification")
        if check_labels:
            check_labels(doc.get("labelIds", []))
        message = self.gmail.parse(token, doc, email, check)
        body = re.split(
            r"(?im)^\s*(?:On .{1,180} wrote:|-----Original Message-----|-- )\s*$",
            message["body_text"],
            maxsplit=1,
        )[0]
        body = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith(">"))
        if len(body) > 12000:
            raise SourceIssue("Select the relevant passages from this long message")
        result = {"subject": title, "body": body}

        def attachments(part):
            if part.get("mimeType") == "application/pdf":
                yield part
            for child in part.get("parts", []):
                yield from attachments(child)

        docs = list(attachments(doc["payload"]))
        if docs and allow_pdf:
            if len(docs) > 3:
                raise SourceIssue("Select the individual invoice documents")
            if len(docs) > 1 and any(
                not re.search(
                    r"invoice|rechnung|faktur|facture|quotation|quote|angebot|purchase.?order",
                    part.get("filename", ""),
                    re.I,
                )
                for part in docs
            ):
                raise SourceIssue("Select the relevant document from this message")
            for i, part in enumerate(docs):
                check()
                body = part.get("body", {})
                if not 0 < body.get("size", 0) <= 2_000_000:
                    raise SourceIssue("The invoice attachment exceeds the import size limit")
                data = body.get("data")
                if not data:
                    aid = body.get("attachmentId", "")
                    if not re.fullmatch(r"[A-Za-z0-9_=-]{1,2048}", aid):
                        raise SourceIssue("Invalid Gmail attachment reference")
                    data = self.gmail.get(token, f"/messages/{uid}/attachments/{aid}", {})["data"]
                try:
                    raw = base64.b64decode(
                        data + "=" * (-len(data) % 4), altchars=b"-_", validate=True
                    )
                except ValueError as exc:
                    raise SourceIssue("Invalid PDF encoding") from exc
                if len(raw) != body["size"] or not raw.startswith(b"%PDF-"):
                    raise SourceIssue("The selected document is not a valid PDF")
                try:
                    pdf = PdfReader(BytesIO(raw))
                except PdfReadError as exc:
                    raise SourceIssue("The PDF requires manual inspection") from exc
                if pdf.is_encrypted or len(pdf.pages) > 10:
                    raise SourceIssue("The PDF requires manual inspection")
                for j, page in enumerate(pdf.pages):
                    if sum(map(len, result.values())) >= 24000:
                        raise SourceIssue("Document evidence exceeds the enrollment budget")
                    try:
                        page_text = page.extract_text() or ""
                    except (PdfReadError, ValueError, NotImplementedError) as exc:
                        raise SourceIssue("Provide readable PDF text") from exc
                    if (
                        not page_text.strip()
                        or len(page_text) > 4000
                        or sum(map(len, result.values())) + len(page_text) > 24000
                    ):
                        raise SourceIssue(
                            "Select readable document passages within the evidence limit"
                        )
                    result[f"pdf-{i + 1}-page-{j + 1}"] = page_text
        return result
