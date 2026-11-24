"""Exercise private review and replay against the configured, verified SQLite store."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

from erp_mail_contracts.commands import WORKFLOW_CLASSES
from sqlalchemy import delete

from src.capabilities import MANUAL_BINDINGS
from src.gmail import fingerprint
from src.mail_review import ReviewRecord
from src.mail_work import WorkStore, table
from src.manual_import import Choice, Decision, ManualImports, Start
from src.oauth_store import LifecycleConflict, OAuthStore
from src.pilot import AdmissionDenied, Grant
from src.provider_http import ProviderReadError
from src.runtime import configure_local_keyring, verified_local_source


class LegacyReview(unittest.TestCase):
    def test_inbox_and_sent_reviews_keep_pending_answers_and_identity(self):
        for stream in ("inbox", "sent"):
            key, classes = next(
                (key, streams[stream])
                for key, streams in WORKFLOW_CLASSES.items()
                if streams.get(stream)
            )
            old = {
                "uid": uuid4(),
                "version": 4,
                "status": "needs_review",
                "binding": key,
                "stream": stream,
                "message_id": "m1",
                "subject": "Review",
                "classification": next(iter(classes)),
                "issues": [{"path": "decision", "question": "Which record?"}],
                "answers": {"earlier": "retained"},
            }
            review = ReviewRecord.model_validate(old)
            self.assertEqual(
                (review.uid, review.version, review.answers), (old["uid"], 4, old["answers"])
            )
            self.assertEqual(
                review.source.model_dump(),
                {"kind": "classified_message", "message_id": "m1", "stream": stream},
            )


@unittest.skipUnless(
    os.getenv("ERP_USER_PREFERENCES_DATA_SOURCE_UID"), "requires verified local SQLite"
)
class ManualReview(unittest.TestCase):
    def setUp(self):
        uid = verified_local_source()
        configure_local_keyring(os.urandom(32))
        self.installation = uuid4()
        self.actor = SimpleNamespace(actor_uid=uuid4())
        self.grant = Grant(uuid4(), "account-a", 1, frozenset(), binding_generation=1)
        oauth = OAuthStore(uid, self.installation, local_source=uid)
        self.addCleanup(oauth.write, delete(table).filter_by(**oauth.attributes()))
        self.store = WorkStore(oauth)
        self.source = Mock(binding=SimpleNamespace(installation_uid=self.installation))
        self.source.current_grant.side_effect = lambda *_: self.grant
        self.mail = {"subject": "Private selection", "body_text": "Only after confirmation"}
        self.mailbox = Mock()
        self.mailbox.selected_message.side_effect = lambda *_: (self.grant, self.mail)
        self.lifecycle = Mock()
        self.peer = self.lifecycle.peers.record_import
        self.peer.return_value = {"status": "ready"}
        self.start = Start(kind="message", message_id="m1", fingerprint=fingerprint(self.mail))
        self.choose = Choice(uid=uuid4(), version=1)

    def open(self):
        return ManualImports(
            {MANUAL_BINDINGS["message"]: self.source}, self.lifecycle, self.mailbox, self.store
        )

    def confirm(self, service, row):
        return service.decide(
            self.actor,
            "message",
            UUID(row["uid"]),
            Decision(
                version=row["version"],
                action="create",
                target=self.choose,
                audience="shared_crm_readers",
            ),
        )

    def test_lost_response_restarts_and_reconciles_the_original_operation(self):
        inserted = []

        def peer(key, data):
            if data["phase"] == "insert":
                inserted.append(data["operation_uid"])
                self.assertEqual(data["message"], self.mail)
                self.assertEqual(data["publication"]["contact_uid"], str(self.choose.uid))
                raise ProviderReadError("Lost response")
            self.assertNotIn("message", data)
            self.assertNotIn("body_text", str(data))
            if data["phase"] == "reconcile":
                self.assertEqual(data["operation_uid"], inserted[0])
                return {"status": "confirmed", "target_uid": inserted[0]}
            return {"status": "ready"}

        self.peer.side_effect = peer
        view = self.open()
        initial = view.prepare(self.actor, self.start)
        self.assertEqual(initial["status"], "needs_review")
        resumed = self.open().listing(self.actor, "message")["items"]
        self.assertEqual(resumed, [initial])
        with self.assertRaises(ProviderReadError):
            self.confirm(view, initial)
        again = self.open()
        (applying,) = again.listing(self.actor, "message")["items"]
        result = again.decide(
            self.actor,
            "message",
            UUID(initial["uid"]),
            Decision(action="retry", version=applying["version"]),
        )
        self.assertEqual(result["status"], "created_after_review")
        self.assertEqual(result["target_uid"], inserted[0])
        self.assertEqual(len(inserted), 1)

    def test_changed_source_and_other_actor_or_account_cannot_publish(self):
        view = self.open()
        row = view.prepare(self.actor, self.start)
        uid = UUID(row["uid"])
        with self.assertRaises(AdmissionDenied):
            view.load(SimpleNamespace(actor_uid=uuid4()), "message", uid)
        original = self.grant
        self.grant = Grant(uuid4(), "account-b", 1, frozenset(), binding_generation=1)
        with self.assertRaises(AdmissionDenied):
            view.load(self.actor, "message", uid)
        self.grant = original
        self.mail["body_text"] = "Different content"
        with self.assertRaises(LifecycleConflict):
            self.confirm(view, row)
        result = view.decide(
            self.actor, "message", uid, Decision(action="dismiss", version=row["version"])
        )
        self.assertEqual(result["status"], "dismissed")
        self.assertEqual([call.args[1]["phase"] for call in self.peer.call_args_list], ["inspect"])

    def test_overlapping_submissions_dispatch_only_one_insert(self):
        entered, release = Event(), Event()
        inserted = []

        def peer(key, data):
            if data["phase"] != "insert":
                return {"status": "ready"}
            inserted.append(data["operation_uid"])
            entered.set()
            if not release.wait(20):
                raise TimeoutError("Second submission did not finish")
            return {"status": "confirmed", "target_uid": data["operation_uid"]}

        self.peer.side_effect = peer
        view = self.open()
        row = view.prepare(self.actor, self.start)
        with ThreadPoolExecutor(max_workers=1) as worker:
            first = worker.submit(self.confirm, view, row)
            try:
                self.assertTrue(entered.wait(20))
                with self.assertRaises(LifecycleConflict):
                    self.confirm(self.open(), row)
            finally:
                release.set()
            self.assertEqual(first.result()["target_uid"], row["uid"])
        self.assertEqual(inserted, [row["uid"]])
