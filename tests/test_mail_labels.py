"""Gmail and LLM fixtures; connector state uses the verified local MetaTables database."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from erp_mail_contracts import FINANCE_MAIL
from erp_mail_contracts.commands import PURCHASING_MAIL
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete

from api.app.mail import mail_routes
from api.app.main import create_app
from src.capabilities import GMAIL_SCOPE
from src.mail_import import MailImport
from src.mail_labels import Routing, rule_uid
from src.mail_reader import ImportMailbox
from src.mail_schedule import DAY, daily_boundary
from src.mail_work import WorkStore, table
from src.oauth_store import OAuthStore, connection
from src.pilot import Binding, Grant, Principal
from src.provider_http import ProviderReadError
from src.runtime import configure_local_keyring, verified_local_source

BILL = "finance.vendor_bill"
QUOTE = "purchasing.supplier_quotation"
BASE_URL = "/mail-import/label-rules/"


def rule(label, mode, *classes):
    return {"label_id": label, "mode": mode, "class_keys": list(classes)}


class Decisions(unittest.TestCase):
    def test_precedence_depends_on_effective_matches_only(self):
        rules = [
            rule("a", "direct", BILL),
            rule("b", "direct", BILL),
            rule("c", "suggest", QUOTE),
            rule("d", "direct", QUOTE),
        ]
        routing = Routing({"revision": "v", "rules": rules}, (BILL, QUOTE))
        for labels, mode, keys in [
            ([], "subject", []),
            (["a", "b"], "direct", [BILL]),
            (["c"], "suggest", [QUOTE]),
            (["a", "c"], "suggest", [BILL, QUOTE]),
            (["a", "d"], "suggest", [BILL, QUOTE]),
        ]:
            result = routing.match(labels)
            self.assertEqual((result["mode"], result["keys"]), (mode, keys))
            self.assertEqual(result, routing.match([*labels, "unrelated"]))
        finance = Routing(routing.book, (BILL,))
        self.assertEqual(finance.match(["c"]), finance.match([]))
        self.assertEqual(finance.match(["a", "c"]), finance.match(["a"]))


@unittest.skipUnless(
    os.environ.get("ERP_USER_PREFERENCES_DATA_SOURCE_UID"), "Requires verified ERP local SQLite"
)
class LabelRouting(unittest.TestCase):
    def setUp(self):
        self.source = verified_local_source()
        configure_local_keyring(os.urandom(32))
        self.actor, self.install = uuid4(), uuid4()
        self.store = OAuthStore(self.source, self.install, local_source=self.source)
        for tbl in (connection, table):
            self.addCleanup(self.store.write, delete(tbl).filter_by(**self.store.attributes()))
        self.grant = Grant(
            uuid4(),
            "fixture-subject",
            1,
            frozenset({GMAIL_SCOPE}),
            display_email="owner@example.org",
        )
        self.store.create_connection(self.actor, self.grant.connection_uid)
        self.store.update_connection(
            self.store.get_connection(self.actor),
            status="connected",
            generation=1,
            subject=self.grant.subject,
        )
        self.admitted = {FINANCE_MAIL, PURCHASING_MAIL}
        peers = Mock()
        peers.may_use.side_effect = lambda b, _: int(b.key in self.admitted)
        lifecycle = SimpleNamespace(
            peers=peers, active_grant=lambda *_: self.grant, refresh=lambda *_: "token"
        )
        self.labels = {"a": "Invoices", "b": "Supplier", "c": "Quotes"}
        self.messages = {}
        self.reads = []
        self.label_hook = lambda mid, fmt, labels: labels
        self.inference = Mock()
        self.inference.extract.return_value = SimpleNamespace(disposition="ordinary")
        self.gmail = Mock()
        self.gmail.get.side_effect = self.get_google
        self.gmail.parse.return_value = {"body_text": "Synthetic selected body"}
        self.now = 1795431000
        self.received = self.now - 10
        binding = Binding(
            FINANCE_MAIL, self.source, self.install, uuid4(), uuid4(), "finance.mail-import"
        )
        self.service = MailImport(
            binding,
            lifecycle,
            ImportMailbox(self.gmail),
            self.inference,
            WorkStore(self.store),
            "fixture",
            clock=lambda: self.now,
        )
        app = FastAPI(exception_handlers=create_app().exception_handlers)
        app.include_router(
            mail_routes(
                self.service,
                lambda: Principal(self.source, self.actor, self.actor),
                lambda caller, _: caller.actor_uid,
            )
        )
        self.api = TestClient(app)

    def get_google(self, token, path, params):
        self.reads.append((path, params.get("format")))
        if path == "/labels":
            self.assertEqual(params, {"fields": "labels(id,name,type)"})
            return {
                "labels": [
                    {"id": "INBOX", "name": "Inbox", "type": "system"},
                    *[
                        {"id": key, "name": name, "type": "user"}
                        for key, name in self.labels.items()
                    ],
                ]
            }
        if path == "/messages":
            return {"messages": [{"id": mid} for mid in self.messages]}
        mid = path.rsplit("/", 1)[-1]
        title, labels = self.messages[mid]
        return {
            "id": mid,
            "labelIds": self.label_hook(mid, params["format"], labels),
            "internalDate": str(self.received * 1000),
            "payload": {"headers": [{"name": "Subject", "value": title}]},
        }

    def book(self, stream="inbox"):
        response = self.api.get(BASE_URL, params={"stream": stream})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def save(self, rules, revision=None, stream="inbox"):
        return self.api.put(
            BASE_URL,
            params={"stream": stream},
            json={
                "expected_revision": revision or self.book(stream)["revision"],
                "rules": rules,
            },
        )

    def test_retired_concepts_disappear_from_saved_rules_and_cannot_be_selected(self):
        retired = (
            "base.person_introduction", "base.organization_introduction",
            "base.affiliation_start", "people.absence_request",
            "projects.project_request", "projects.task_request",
        )
        for stream in ("inbox", "sent"):
            uid = rule_uid(self.service, self.actor, self.grant, stream)
            saved = [rule(f"old-{i}", "direct", key) for i, key in enumerate(retired)]
            if stream == "inbox":
                saved.append(rule("b", "suggest", *retired, BILL))
            self.service.store.create(self.actor, uid, uid, "label_rules", {"rules": saved})
            self.assertEqual(self.book(stream)["rules"], [rule("b", "suggest", BILL)] if stream == "inbox" else [])
            for key in retired:
                with self.subTest(stream=stream, classification=key):
                    self.assertEqual(self.save([rule("a", "direct", key)], stream=stream).status_code, 422)
                    response = self.api.get("/mail-import/concepts/", params={"stream": stream, "classification": key})
                    self.assertEqual(response.status_code, 404)

    def test_owner_scope_options_conflicts_and_unavailable_rules(self):
        first = self.book()
        options = lambda: self.api.get(BASE_URL + "options/?stream=inbox").json()
        self.assertEqual(first["rules"], [])
        self.assertEqual(self.reads, [])
        self.assertEqual(set(c["class_key"] for c in options()["concepts"]), {BILL, QUOTE})
        self.assertEqual(set(l["id"] for l in options()["labels"]), set(self.labels))
        selected = rule("a", "direct", BILL)
        result = self.save([selected], first["revision"])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.save([], first["revision"]).status_code, 409)
        self.assertEqual(self.book("sent")["rules"], [])
        self.assertEqual(self.save([selected], stream="sent").status_code, 422)
        invalid_mode = self.save([{**selected, "mode": "unknown"}])
        self.assertEqual(invalid_mode.json()["detail"]["field"], "rules.0.mode")
        for invalid, field in [
            ([selected, selected], "label_id"),
            ([rule("INBOX", "direct", BILL)], "label_id"),
            ([rule("a", "direct", BILL, QUOTE)], "class_keys"),
            ([rule("a", "suggest")], "class_keys"),
            ([rule("a", "suggest", BILL, BILL)], "class_keys"),
        ]:
            response = self.save(invalid)
            self.assertEqual(response.status_code, 422)
            self.assertTrue(response.json()["detail"]["field"].endswith(field))
        self.labels["a"] = "Renamed"
        self.assertIn({"id": "a", "display_name": "Renamed"}, options()["labels"])
        self.labels["new"] = self.labels.pop("a")
        self.admitted.remove(FINANCE_MAIL)
        self.assertEqual(self.book()["rules"], [selected])
        self.assertEqual(self.save([selected, rule("c", "direct", QUOTE)]).status_code, 200)
        self.assertEqual(self.save([rule("new", "direct", BILL)]).status_code, 422)
        previous = self.book()["revision"]
        self.assertEqual(self.save([]).status_code, 200)
        self.assertEqual(self.save([selected], previous).status_code, 409)
        cleared = self.book()
        self.gmail.get.side_effect = ProviderReadError("Gmail is unavailable")
        self.assertEqual(self.save([rule("c", "direct", QUOTE)]).status_code, 502)
        self.assertEqual(self.book(), cleared)
        self.grant = replace(self.grant, subject="another-account", generation=2)
        self.assertEqual(self.book()["rules"], [])
        self.assertEqual(self.save([], cleared["revision"]).status_code, 409)
        self.assertNotEqual(self.book()["revision"], cleared["revision"])
        prior = self.actor
        self.actor = uuid4()
        self.assertEqual(self.book()["rules"], [])
        self.assertNotEqual(
            rule_uid(self.service, self.actor, self.grant, "inbox"),
            rule_uid(self.service, prior, self.grant, "inbox"),
        )
        self.admitted.clear()
        self.assertEqual(self.api.get(BASE_URL + "?stream=inbox").status_code, 403)
        self.assertTrue(all(r[0] == "/labels" for r in self.reads))
        self.inference.classify.assert_not_called()

    def test_two_writers_share_one_revision_and_grant_changes_fence_writes(self):
        for attempt in range(2):
            revision = self.book()["revision"]
            barrier = Barrier(2)

            def submit(label):
                barrier.wait(timeout=10)
                return self.save([rule(label, "direct", BILL)], revision).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(submit, ["a", "b"])), [200, 409])
            self.assertEqual(len(self.book()["rules"]), 1)
        revision = self.book()["revision"]
        self.store.update_connection(self.store.get_connection(self.actor), status="closing")
        # Even a stale positive admission read cannot commit after revocation.
        self.assertEqual(self.save([], revision).status_code, 409)
        self.assertEqual(self.book()["revision"], revision)

    def enroll(self, key, frequency="daily"):
        target = self.service.for_binding(key)
        target.setup(self.actor, self.received - 10, False, True, frequency)
        return target

    def test_mixed_manual_batch_conflicts_hints_and_replay(self):
        self.enroll(FINANCE_MAIL)
        purchasing = self.enroll(PURCHASING_MAIL)
        self.assertEqual(
            self.save([rule("a", "direct", BILL), rule("b", "suggest", QUOTE)]).status_code, 200
        )
        self.messages = {
            "1": ("Document", ["INBOX", "a"]),
            "2": ("Maybe", ["INBOX", "a", "b"]),
            "3": ("News", ["INBOX"]),
            "4": ("Price", ["INBOX", "b"]),
            "5": ("Verification code", ["INBOX", "a"]),
            "6": ("Other", ["INBOX", "a", "SENT"]),
            "7": ("", ["INBOX", "a"]),
            "8": ("Trash", ["INBOX", "TRASH", "a"]),
        }
        self.inference.classify.return_value = [[], [], [QUOTE]]
        self.service.run_page(self.actor)
        purchasing.run_page(self.actor)
        self.inference.classify.assert_called_once_with(
            ["Maybe", "News", "Price"],
            "inbox",
            [BILL, QUOTE],
            suggested_classes=[[BILL, QUOTE], [], [QUOTE]],
        )
        self.assertEqual(
            [path for path, fmt in self.reads if fmt == "full"], ["/messages/1", "/messages/4"]
        )
        self.assertEqual([c.args[2] for c in self.inference.extract.call_args_list], [BILL, QUOTE])
        self.assertEqual(self.save([]).status_code, 200)
        self.now += 30
        self.service.run_page(self.actor)
        self.assertEqual(self.inference.extract.call_count, 2)
        self.assertEqual(self.service.listing(self.actor)["items"], [])

    def test_daily_respects_manual_only_and_model_consent(self):
        self.enroll(FINANCE_MAIL)
        purchasing = self.enroll(PURCHASING_MAIL, "off")
        self.assertEqual(
            self.save([rule("a", "direct", BILL), rule("b", "direct", QUOTE)]).status_code, 200
        )
        self.messages = {"1": ("Document", ["INBOX", "a", "b"])}
        self.now = daily_boundary(self.now) + DAY + 10
        self.service.run_page(self.actor, through=self.now)
        self.inference.classify.assert_not_called()
        self.inference.extract.assert_called_once()
        row = purchasing.store.get(self.actor, purchasing.enrollment_id(self.actor))
        purchasing.store.save(row, "enabled", {**row["data"], "awaiting_model": True})
        self.assertEqual(self.service.routing(self.actor, self.grant, False).allowed, (BILL,))

    def test_label_removed_before_body_returns_to_subject(self):
        self.enroll(FINANCE_MAIL)
        self.assertEqual(self.save([rule("a", "direct", BILL)]).status_code, 200)
        self.messages = {"1": ("Receipt?", ["INBOX", "a"])}
        successive = iter([["INBOX", "a"], ["INBOX"]])
        self.label_hook = lambda *_: next(successive)
        self.inference.classify.return_value = [[]]
        self.service.run_page(self.actor)
        self.inference.classify.assert_called_once_with(["Receipt?"], "inbox", [BILL])
        self.assertFalse(any(fmt == "full" for _, fmt in self.reads))
        self.inference.extract.assert_not_called()

    def test_failed_metadata_recheck_retries_selected_work(self):
        self.enroll(FINANCE_MAIL)
        self.assertEqual(self.save([rule("a", "direct", BILL)]).status_code, 200)
        self.messages = {"1": ("Document", ["INBOX", "a"])}
        reads = 0

        def transient_mismatch(token, path, params):
            nonlocal reads
            response = self.get_google(token, path, params)
            if params.get("format") == "metadata":
                reads += 1
                if reads == 2:
                    response["id"] = "other"
            return response

        self.gmail.get.side_effect = transient_mismatch
        self.assertEqual(self.service.run_page(self.actor)["deferred"], 1)
        self.assertFalse(any(fmt == "full" for _, fmt in self.reads))
        self.now += 180
        self.assertEqual(self.service.run_page(self.actor)["deferred"], 0)
        self.inference.classify.assert_not_called()
        self.inference.extract.assert_called_once()

    def test_full_response_relabel_defers_without_sending_body(self):
        self.enroll(FINANCE_MAIL)
        self.assertEqual(self.save([rule("a", "direct", BILL)]).status_code, 200)
        self.messages = {"1": ("Document", ["INBOX", "a"])}
        self.label_hook = lambda mid, fmt, labels: ["INBOX"] if fmt == "full" else labels
        self.assertEqual(self.service.run_page(self.actor)["deferred"], 1)
        self.gmail.parse.assert_not_called()
        self.inference.extract.assert_not_called()
        self.assertEqual(self.service.listing(self.actor)["items"], [])
        self.assertEqual(self.save([]).status_code, 200)
        self.now += 180
        self.inference.classify.return_value = [[]]
        self.service.run_page(self.actor)
        self.inference.classify.assert_called_once()
        self.assertEqual(sum(fmt == "full" for _, fmt in self.reads), 1)
