import base64
import os
import unittest
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import dspy
import httpx
from dspy.utils import DummyLM
from erp_mail_contracts import BillAssertion, ImportResult, Issue
from erp_mail_contracts.registry import CATALOGUE, binding_for
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import delete

from api.app.mail import mail_routes
from src.capabilities import GMAIL_SCOPE
from src.gmail import GoogleGmail
from src.mail_import import MailImport
from src.mail_inference import MailInference
from src.mail_reader import ImportMailbox, SourceIssue
from src.mail_review import source_spans
from src.mail_work import WorkStore, table
from src.oauth_store import OAuthStore
from src.pilot import Binding, Grant
from src.runtime import configure_local_keyring, verified_local_source


class Contracts(unittest.TestCase):
    def test_opted_in_pdf_supplies_page_evidence(self):
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 250 Td (Alba GmbH invoice S-4711) Tj ET")
        page.replace_contents(stream)
        buffer = BytesIO()
        writer.write(buffer)
        pdf = buffer.getvalue()
        reads = []

        def gmail(request):
            reads.append(request.url.path.rsplit("/", 1)[-1])
            if reads[-1] == "pdf1":
                return httpx.Response(200, json={"data": base64.urlsafe_b64encode(pdf).decode()})
            return httpx.Response(
                200,
                json={
                    "id": "m1",
                    "threadId": "t1",
                    "internalDate": "1795430100000",
                    "labelIds": ["INBOX"],
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "alba@example.org"},
                            {"name": "Subject", "value": "Invoice S-4711"},
                        ],
                        "mimeType": "multipart/mixed",
                        "parts": [
                            {"mimeType": "text/plain", "body": {"data": "QmlsbCBhdHRhY2hlZA=="}},
                            {
                                "mimeType": "application/pdf",
                                "filename": "Invoice.pdf",
                                "body": {"size": len(pdf), "attachmentId": "pdf1"},
                            },
                        ],
                    },
                },
            )

        mailbox = ImportMailbox(GoogleGmail(httpx.Client(transport=httpx.MockTransport(gmail))))
        args = ("fixture", "m1", "inbox", "Invoice S-4711", "buyer@example.org")
        self.assertEqual(set(mailbox.passages(*args, False, lambda: None)), {"subject", "body"})
        self.assertEqual(reads, ["m1"])
        passages = mailbox.passages(*args, True, lambda: None)
        self.assertEqual(reads, ["m1", "m1", "pdf1"])
        part = "pdf-1-page-1"
        self.assertIn("Alba GmbH invoice S-4711", passages[part])
        bill = BillAssertion(
            classification="finance.vendor_bill",
            record={},
            source_facts={"invoice_number": "S-4711"},
            evidence=[
                {"part": part, "path": "/classification", "quote": "invoice"},
                {"part": part, "path": "/source_facts/invoice_number", "quote": "S-4711"},
            ],
        )
        bill.verify(passages)
        span = source_spans(bill, passages)[1]
        self.assertEqual(passages[part][span["start"] : span["end"]], "S-4711")

    def test_optional_supplier_and_contradictory_due_date(self):
        assertion = BillAssertion(
            classification="finance.vendor_bill",
            source_facts={},
            record={"due_date": "2026-12-01"},
            evidence=[
                {"path": "/classification", "part": "body", "quote": "Invoice"},
                {"path": "/record/due_date", "part": "body", "quote": "Due 2026-12-15"},
            ],
        )
        self.assertIsNone(assertion.source_facts.supplier)
        lm = DummyLM(
            [
                {
                    "result": {
                        "disposition": "matched",
                        "events": [assertion.model_dump(mode="json", exclude_none=True)],
                    }
                }
            ],
            adapter=dspy.JSONAdapter(),
        )
        with self.assertRaises(SourceIssue):
            MailInference(lm).extract(
                {"body": "Invoice Due 2026-12-15"}, "inbox", "finance.vendor_bill"
            )

    def test_body_correction_respects_the_allowed_classes(self):
        selected = "finance.vendor_bill"
        corrected = "purchasing.supplier_quotation"
        reply = {"result": {"disposition": "mismatch", "corrected_class": corrected, "events": []}}
        lm = DummyLM(
            [reply, reply],
            adapter=dspy.JSONAdapter(),
        )
        inference = MailInference(lm)
        passages = {"body": "Here is our quotation for the pump service."}
        with self.assertRaisesRegex(ValueError, "outside the enabled workflow"):
            inference.extract(passages, "inbox", selected, (selected,))
        result = inference.extract(passages, "inbox", selected, (selected, corrected))
        self.assertEqual(result.corrected_class, corrected)

    def test_every_stream_binding_has_a_typed_record(self):
        self.assertEqual(len(CATALOGUE), 111)
        self.assertFalse(any(key.startswith("projects.") for key in CATALOGUE))
        for binding in CATALOGUE.values():
            binding.assertion_type().model_json_schema()
        with self.assertRaises(ValueError):
            binding_for("inbox", "finance.customer_invoice")
        with self.assertRaises(ValueError):
            binding_for("sent", "finance.vendor_bill")
        quotation = binding_for("inbox", "purchasing.supplier_quotation").assertion_type()
        observed = quotation(
            classification="purchasing.supplier_quotation",
            record={"lines": [{"quantity": "2"}]},
            evidence=[],
            source_facts={},
        )
        self.assertEqual(
            observed.record.model_dump(exclude_none=True), {"lines": [{"quantity": "2"}]}
        )
        with self.assertRaises(ValueError):
            quotation(
                classification="purchasing.supplier_quotation",
                record={"lines": [{"item_uid": str(uuid4())}]},
                evidence=[],
                source_facts={},
            )

    def test_dspy_classifies_only_admitted_classes(self):
        lm = DummyLM(
            [
                {
                    "decisions": [
                        {"id": 0, "decision": "inspect", "classes": ["finance.customer_invoice"]}
                    ]
                }
            ],
            adapter=dspy.JSONAdapter(),
        )
        with self.assertRaisesRegex(ValueError, "classification"):
            MailInference(lm).classify(["Invoice"], "inbox", ["finance.vendor_bill"])


@unittest.skipUnless(
    os.environ.get("ERP_USER_PREFERENCES_DATA_SOURCE_UID"), "Requires verified ERP local SQLite"
)
class MailboxImport(unittest.TestCase):
    def test_subject_to_selected_body_to_encrypted_review_and_resolution(self):
        self.exercise_invoice(scheduled=False)

    def test_scheduled_job_only_opens_the_selected_invoice_once(self):
        self.exercise_invoice(scheduled=True)

    def exercise_invoice(self, scheduled):
        source = verified_local_source()
        actor, installation = uuid4(), uuid4()
        configure_local_keyring(os.urandom(32))
        store = OAuthStore(source, installation, local_source=source)
        self.addCleanup(store.write, delete(table).filter_by(**store.attributes()))
        binding = Binding("test", source, installation, uuid4(), uuid4(), "test")
        grant = Grant(
            uuid4(), "fixture", 1, frozenset({GMAIL_SCOPE}), display_email="buyer@example.org"
        )
        peers = Mock()
        peers.may_use.return_value = 2

        def receive(key, command):
            if "bill.due_date" not in command.answers:
                return ImportResult(
                    status="needs_review",
                    issues=[Issue(path="bill.due_date", question="What is the due date?")],
                )
            if not command.execute:
                return ImportResult(status="ready")
            return ImportResult(
                status="created_after_review", invoice_uid=command.event_uid, party_uid=uuid4()
            )

        peers.import_event.side_effect = receive
        lifecycle = SimpleNamespace(
            peers=peers, active_grant=lambda *_: grant, refresh=lambda *_: "fixture"
        )
        now = int(datetime(2026, 11, 23, 12, tzinfo=timezone.utc).timestamp())
        received = now - 50
        body = "Alba GmbH issued invoice S-4711."
        titles = {"a": "Invoice S-4711", "b": "Lunch?", "c": "Our invoice"}
        reads = []

        def gmail(request):
            params = request.url.params
            path = request.url.path.rsplit("/", 1)[-1]
            if path == "messages":
                self.assertEqual(params["labelIds"], "INBOX")
                return httpx.Response(200, json={"messages": [{"id": k} for k in titles]})
            reads.append((path, params["format"]))
            headers = [{"name": "Subject", "value": titles[path]}]
            if params["format"] == "metadata":
                self.assertEqual(params["metadataHeaders"], "Subject")
                self.assertNotIn("snippet", params["fields"])
            else:
                self.assertEqual(path, "a")
                headers.append({"name": "From", "value": "alba@example.org"})
            return httpx.Response(
                200,
                json={
                    "id": path,
                    "threadId": path,
                    "internalDate": str(received * 1000),
                    "labelIds": ["INBOX", "SENT"] if path == "c" else ["INBOX"],
                    "payload": {
                        "headers": headers,
                        "mimeType": "text/plain",
                        "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
                    },
                },
            )

        assertion = {
            "classification": "finance.vendor_bill",
            "source_facts": {"supplier": {"name": "Alba GmbH"}},
            "record": {},
            "evidence": [
                {"path": p, "part": "body", "quote": q}
                for p, q in [
                    ("/classification", "issued invoice"),
                    ("/source_facts/supplier/name", "Alba GmbH"),
                ]
            ],
        }
        lm = DummyLM(
            [
                {
                    "decisions": [
                        {"id": 0, "decision": "inspect", "classes": ["finance.vendor_bill"]},
                        {"id": 1, "decision": "skip", "classes": []},
                    ]
                },
                {"result": {"disposition": "matched", "events": [assertion]}},
            ],
            adapter=dspy.JSONAdapter(),
        )
        service = MailImport(
            binding,
            lifecycle,
            ImportMailbox(GoogleGmail(httpx.Client(transport=httpx.MockTransport(gmail)))),
            MailInference(lm),
            WorkStore(store),
            "fixture-model",
            clock=lambda: now,
        )
        app = FastAPI()
        app.include_router(mail_routes(service, lambda: actor, lambda _, key: actor))
        client = TestClient(app)
        root = "/mail-import/"
        self.assertEqual(
            client.put(
                root + "enrollment/",
                json={"enabled": True, "processor": "fixture-model", "start": "2026-11-23"},
            ).status_code,
            200,
        )
        self.assertFalse(client.get(root + "enrollment/?stream=sent").json()["enabled"])
        if scheduled:
            from tests.mail_pages import extract_due
            from src.mail_schedule import DAY, daily_boundary
            from src.scheduled_extraction import run_batch

            def read(command):
                return run_batch(service, command)

            self.assertEqual(extract_due(read, daily_boundary(now)), 0)
            self.assertFalse(reads)
            now += DAY
            self.assertEqual(extract_due(read, daily_boundary(now)), 0)
            first_reads = list(reads)
            self.assertEqual(extract_due(read, daily_boundary(now)), 0)
            self.assertEqual(reads, first_reads)
        else:
            response = client.post(root + "run/")
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([x for x in reads if x[1] == "full"], [("a", "full")])
        pending = client.get(root + "reviews/").json()["items"]
        self.assertEqual(len(pending), 1)
        review = pending[0]
        self.assertEqual([x["path"] for x in review["issues"]], ["bill.due_date"])
        self.assertEqual(review["candidate"]["source_facts"]["supplier"]["name"], "Alba GmbH")
        response = client.post(
            root + "reviews/" + review["uid"] + "/resolve/",
            json={"version": review["version"], "answers": {"bill.due_date": "2026-12-01"}},
        )
        self.assertEqual(response.json()["status"], "created_after_review")
        self.assertEqual(client.get(root + "reviews/").json()["items"], [])
        self.assertEqual(peers.import_event.call_count, 3)
