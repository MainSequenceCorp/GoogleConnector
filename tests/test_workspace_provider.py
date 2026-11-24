"""Provider-boundary checks that the software cannot recover from by retrying a raw read."""

import base64
import hashlib
import json
import unittest
from time import time
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.capabilities import (
    ACCOUNT_BINDING,
    CALENDAR_BINDING,
    CONTACTS_BINDING,
    CONTACTS_SCOPE,
    GMAIL_BINDING,
    GMAIL_SCOPE,
    SUPPORTED_SCOPES,
)
from src.gmail import GoogleGmail
from src.lifecycle import OAuthLifecycle
from src.oauth_store import LifecycleConflict, OAuthStore
from src.pilot import AdmissionDenied, Binding, Grant, Principal, account_key
from src.release_reads import GmailReleaseReads, ReadCommand, canonical


class GmailReleaseReadTests(unittest.TestCase):
    def setUp(self):
        self.environment, self.actor, self.release, self.workload, self.installation = (
            uuid4() for _ in range(5)
        )
        self.binding = Binding(
            GMAIL_BINDING, self.environment, self.installation, uuid4(), self.workload, "gmail"
        )
        self.grant = Grant(
            uuid4(),
            "fixture-google-account",
            2,
            frozenset({GMAIL_SCOPE}),
            display_email="me@example.com",
        )
        self.account = account_key(self.actor, self.grant.subject)
        self.identity = {
            "connection_uid": str(self.grant.connection_uid),
            "account_key": self.account,
            "generation": self.grant.generation,
        }
        self.actor_principal = Principal(self.environment, self.workload, self.actor)
        self.key = Ed25519PrivateKey.generate()
        public = (
            self.key.public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            .decode()
        )
        self.body_reads = []
        self.metadata_reads = []
        self.checked_selections = []
        self.allow_selection = True
        self.text = "Reviewed body"
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self._google)))
        peers = SimpleNamespace(may_use=lambda *_: True, selection_active=self._selection)
        lifecycle = SimpleNamespace(
            peers=peers,
            active_grant=lambda *_: self.grant,
            open_fence=lambda *_: True,
            refresh=lambda *_: "fixture-access",
        )
        self.service = GmailReleaseReads(
            self.binding,
            lifecycle,
            GoogleGmail(self.client),
            release_uid=self.release,
            public_key=public,
            sealing_key=bytes(32),
        )
        self.context = {"contact_uid": str(uuid4()), "contact_version": 5}
        self.review = {"context": self.context, "audience": "shared_crm_readers"}

    def _selection(self, request):
        self.checked_selections.append(request)
        return self.allow_selection

    def _google(self, request: httpx.Request):
        path, params = request.url.path, request.url.params
        if path.endswith("/threads/thread"):
            return httpx.Response(
                200,
                json={
                    "id": "thread",
                    "messages": [
                        {"id": "first", "threadId": "thread", "internalDate": "100"},
                        {"id": "second", "threadId": "thread", "internalDate": "200"},
                    ],
                },
            )
        identifier = path.rsplit("/", 1)[-1]
        metadata = {
            "id": identifier,
            "threadId": "other" if identifier == "unrelated" else "thread",
            "internalDate": "200" if identifier != "first" else "100",
        }
        if params.get("format") == "metadata":
            self.metadata_reads.append(identifier)
            return httpx.Response(200, json=metadata)
        self.body_reads.append(identifier)
        return httpx.Response(
            200,
            json={
                **metadata,
                "payload": {
                    "mimeType": "text/plain",
                    "body": {
                        "data": base64.urlsafe_b64encode(self.text.encode()).decode(),
                    },
                    "headers": [
                        {"name": "From", "value": "Sender <sender@example.com>"},
                        {"name": "To", "value": "me@example.com"},
                        {"name": "Subject", "value": "Reviewed Gmail message"},
                    ],
                },
            },
        )

    def _command(self, method, arguments, **claims):
        now = int(time())
        signed = {
            "iss": str(self.workload),
            "aud": str(self.release),
            "sub": str(self.actor),
            "iat": now,
            "exp": now + 30,
            "environment_uid": str(self.environment),
            "installation_uid": str(self.installation),
            "binding": GMAIL_BINDING,
            "operation": method,
            "arguments_hash": hashlib.sha256(canonical(arguments)).hexdigest(),
            "grant": None if method == "grant" else self.identity,
            **claims,
        }
        return ReadCommand(
            binding=GMAIL_BINDING,
            actor_uid=self.actor,
            operation=method,
            arguments=arguments,
            authorization=jwt.encode(signed, self.key, algorithm="EdDSA"),
        )

    def _read(self, operation, arguments):
        return self.service.read(self.actor_principal, self._command(operation, arguments))

    def test_read_proof_binds_release_requester_operation_arguments_and_expiry(self):
        grant = self._read("grant", {})
        self.assertEqual(
            grant["grant"], {"installation_uid": str(self.installation), **self.identity}
        )
        args = {"message_id": "first", **self.review}
        for claims in [
            {"aud": str(uuid4())},
            {"sub": str(uuid4())},
            {"operation": "sync.message"},
            {"arguments_hash": "invalid"},
            {"exp": int(time()) + 300},
        ]:
            with self.subTest(claims=claims), self.assertRaises(AdmissionDenied):
                self.service.read(
                    self.actor_principal, self._command("message.preview", args, **claims)
                )
        wrong = Principal(self.environment, self.actor, self.actor)
        with self.assertRaises(AdmissionDenied):
            self.service.read(wrong, self._command("message.preview", args))
        self.assertEqual(self.body_reads, [])

    def test_publish_rechecks_reviewed_subset_context_and_provider_fingerprint(self):
        review = self._read("conversation.preview", {"message_id": "first", **self.review})
        self.assertEqual(review["total_messages"], 2)
        self.assertIsNone(review["next_offset"])
        publish = {"review_token": review["review_token"], **self.review}
        result = self._read("conversation.redeem", {**publish, "message_ids": ["second"]})
        self.assertEqual([item["provider_message_id"] for item in result["messages"]], ["second"])
        reads = self.body_reads[:]
        for arguments in [
            {**publish, "message_ids": ["unreviewed"]},
            {
                **publish,
                "message_ids": ["second"],
                "context": {**self.context, "contact_version": 6},
            },
        ]:
            with self.assertRaises(LifecycleConflict):
                self._read("conversation.redeem", arguments)
        self.assertEqual(self.body_reads, reads)
        self.text = "Changed after review"
        with self.assertRaises(LifecycleConflict):
            self._read("conversation.redeem", {**publish, "message_ids": ["second"]})

    def test_sync_checks_live_selection_and_provider_metadata_before_any_body(self):
        selection = {
            "selection_uid": str(uuid4()),
            "thread_id": "thread",
            "account_key": self.account,
            "cutoff_ms": 150,
            "selection_version": 3,
        }
        page = self._read("sync.metadata", selection)
        self.assertEqual(page["items"], [{"message_id": "second", "internal_date_ms": 200}])
        for invalid in ["first", "unrelated"]:
            with self.assertRaises(LifecycleConflict):
                self._read("sync.message", {**selection, "message_id": invalid})
        self.assertEqual(self.body_reads, [])
        self.allow_selection = False
        with self.assertRaises(LifecycleConflict):
            self._read("sync.message", {**selection, "message_id": "second"})
        self.assertEqual(self.body_reads, [])
        self.assertEqual(self.metadata_reads, ["first", "unrelated"])
        self.allow_selection = True
        result = self._read("sync.message", {**selection, "message_id": "second"})
        self.assertEqual(result["message"]["body_text"], "Reviewed body")
        self.assertEqual(self.body_reads, ["second"])
        self.assertEqual(self.checked_selections[-1]["selection_version"], 3)
        self.assertEqual(self.checked_selections[-1]["generation"], self.grant.generation)


class ConsentDestinationTests(unittest.TestCase):
    def test_workspace_consent_requests_all_reads_and_keeps_only_approved_scopes(self):
        actor, scope, installation, destination, workload, connection_uid = (
            uuid4() for _ in range(6)
        )
        binding = Binding(CONTACTS_BINDING, scope, installation, destination, workload, "contacts")
        row = {
            "uid": str(connection_uid), "version": 1, "status": "disconnected",
            "generation": 0, "revocation_status": None,
        }
        store = Mock(spec=OAuthStore)
        store.get_connection.return_value = row
        google = Mock()
        google.exchange.return_value = {
            "subject": "original", "display_email": "owner@example.com",
            "refresh_token": "fixture", "scopes": [CONTACTS_SCOPE],
        }
        peers = SimpleNamespace(crm_local_origin=None, may_use=Mock(return_value=False))
        lifecycle = OAuthLifecycle(binding, store, google, peers)
        started = lifecycle.start(actor, ACCOUNT_BINDING)
        self.assertEqual(set(google.url.call_args.args[-1]), SUPPORTED_SCOPES)
        saved = store.create_attempt.call_args.kwargs
        self.assertEqual(saved["binding"], ACCOUNT_BINDING)
        attempt = {
            **saved, "uid": str(started["attempt_uid"]), "actor_uid": str(actor),
            "expected_version": row["version"], "connection_uid": row["uid"],
        }
        store.by_state.return_value = attempt
        store.private_value.return_value = saved["private_state"]
        self.assertTrue(lifecycle.callback("fixture-state", "fixture-code", None))
        peers.may_use.assert_not_called()
        self.assertEqual(google.exchange.call_args.args[-1], frozenset())
        result = store.update_attempt.call_args.kwargs["private_state"]
        self.assertEqual(json.loads(result)["scopes"], [CONTACTS_SCOPE])

        store.get_attempt.return_value = {**attempt, "status": "ready"}
        store.private_value.return_value = result
        store.activate.side_effect = lambda previous, _, **changes: {**previous, **changes}
        completed = lifecycle.complete(actor, started["attempt_uid"], ACCOUNT_BINDING)
        self.assertEqual(completed["granted_sources"], ["contacts"])
        self.assertEqual(set(completed["missing_permissions"]), {"gmail", "calendar_events", "calendar_list"})
        row.update(
            status="connected", subject="original", granted_scopes=CONTACTS_SCOPE,
            destination_release_uid=str(destination), destination_local_origin=None,
        )
        lifecycle.start(actor, ACCOUNT_BINDING)
        self.assertEqual(set(google.url.call_args.args[-1]), SUPPORTED_SCOPES)

        # A combined access update must keep the same Google account.
        peers.may_use.return_value = True
        store.by_state.return_value = {**attempt, "status": "waiting"}
        store.private_value.return_value = store.create_attempt.call_args.kwargs["private_state"]
        google.exchange.return_value = {**google.exchange.return_value, "subject": "another-account"}
        self.assertFalse(lifecycle.callback("fixture-state", "fixture-code", None))
        self.assertEqual(google.exchange.call_args.args[-1], frozenset({CONTACTS_SCOPE}))
        row["granted_scopes"] = " ".join(SUPPORTED_SCOPES)
        with self.assertRaises(LifecycleConflict):
            lifecycle.start(actor, ACCOUNT_BINDING)

    def test_additive_consent_cannot_retarget_a_connected_grant(self):
        actor, environment, installation, connection_uid, old_release, new_release, caller = (
            uuid4() for _ in range(7)
        )
        old_origin = "http://127.0.0.1:38580"
        new_origin = "http://127.0.0.1:38581"
        binding = Binding(
            CONTACTS_BINDING, environment, installation, new_release, caller, "review-contact"
        )
        saved = {
            "actor_uid": str(actor),
            "uid": str(connection_uid),
            "generation": 7,
            "version": 3,
            "status": "connected",
            "subject": "stored-account",
            "display_email": "owner@example.com",
            "granted_scopes": " ".join(SUPPORTED_SCOPES),
            "fence_bindings": f"{CONTACTS_BINDING} {GMAIL_BINDING}",
            "destination_release_uid": str(old_release),
            "destination_local_origin": old_origin,
            "revocation_status": None,
            "revoke_after": None,
        }
        previous = {
            "uid": str(uuid4()),
            "actor_uid": str(actor),
            "connection_uid": str(connection_uid),
            "expected_version": saved["version"],
            "binding": CALENDAR_BINDING,
            "expires_at": int(time()) + 30,
        }
        store = Mock(spec=OAuthStore)
        store.get_connection.return_value = saved
        store.get_attempt.return_value = {**previous, "status": "ready"}
        store.by_state.return_value = {**previous, "status": "waiting"}
        store.private_value.return_value = "test-refresh"

        def update(row, **values):
            result = {**row, **values}
            store.get_connection.return_value = result
            return result

        store.update_connection.side_effect = update
        peers = SimpleNamespace(
            crm_local_origin=new_origin,
            may_use=Mock(return_value=True),
            fence=Mock(return_value=True),
        )
        google = Mock()
        google.revoke.return_value = True
        lifecycle = OAuthLifecycle(binding, store, google, peers)
        with self.assertRaisesRegex(LifecycleConflict, "Disconnect"):
            lifecycle.start(actor, CALENDAR_BINDING)
        self.assertFalse(lifecycle.callback("saved-state", "fixture-code", None))
        with self.assertRaises(LifecycleConflict):
            lifecycle.complete(actor, previous["uid"], CALENDAR_BINDING)
        store.create_attempt.assert_not_called()
        store.activate.assert_not_called()
        google.exchange.assert_not_called()
        self.assertIs(store.get_connection.return_value, saved)
        self.assertIsNone(lifecycle.active_grant(binding, actor))

        disconnected = lifecycle.disconnect(actor, connection_uid)
        self.assertEqual(disconnected["status"], "disconnected")
        self.assertEqual(disconnected["generation"], saved["generation"])
        self.assertEqual(
            {request.kwargs["data"]["binding"] for request in peers.fence.call_args_list},
            {CONTACTS_BINDING, GMAIL_BINDING},
        )
        for request in peers.fence.call_args_list:
            self.assertEqual(request.kwargs["release_uid"], old_release)
            self.assertEqual(request.kwargs["local_origin"], old_origin)
            self.assertEqual(request.kwargs["data"]["action"], "close")
        google.revoke.assert_called_once_with("test-refresh")
