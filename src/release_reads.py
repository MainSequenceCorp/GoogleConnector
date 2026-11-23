"""Purpose-bound Gmail reads admitted by a verified CRM release and signed request."""

import base64
import hashlib
import json
import os
from dataclasses import replace
from time import time
from typing import Literal
from uuid import UUID

import jwt
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import Field, JsonValue

from src.capabilities import GMAIL_BINDING, GMAIL_SCOPE
from src.gmail import GoogleGmail, fingerprint
from src.gmail_contract import (
    ConversationPreview,
    ConversationRedeem,
    GmailSearch,
    MessagePreview,
    MessageRedeem,
    StrictModel,
    SyncMessage,
    SyncSelection,
)
from src.oauth_store import LifecycleConflict
from src.pilot import AdmissionDenied, Binding, Grant, Principal, account_key

ReadOperation = Literal[
    "grant",
    "search",
    "message.preview",
    "conversation.preview",
    "message.redeem",
    "conversation.redeem",
    "sync.metadata",
    "sync.message",
]
REQUEST_MODELS = {
    "grant": StrictModel,
    "search": GmailSearch,
    "message.preview": MessagePreview,
    "conversation.preview": ConversationPreview,
    "message.redeem": MessageRedeem,
    "conversation.redeem": ConversationRedeem,
    "sync.metadata": SyncSelection,
    "sync.message": SyncMessage,
}


def canonical(document) -> bytes:
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


class ReadCommand(StrictModel):
    binding: Literal["crm.google-gmail"]
    actor_uid: UUID
    operation: ReadOperation
    arguments: dict[str, JsonValue]
    authorization: str = Field(min_length=32, max_length=8192, repr=False)


class GmailReleaseReads:
    def __init__(
        self,
        binding: Binding,
        lifecycle,
        gmail: GoogleGmail,
        *,
        release_uid: UUID,
        public_key: str,
        sealing_key: bytes,
    ):
        self.binding = replace(binding, key=GMAIL_BINDING)
        self.lifecycle = lifecycle
        self.gmail = gmail
        self.release_uid = release_uid
        self.public_key = public_key
        self.cipher = AESGCM(sealing_key)

    def _document(self, actor: UUID, grant: Grant) -> dict:
        return {
            "connection_uid": str(grant.connection_uid),
            "account_key": account_key(actor, grant.subject),
            "generation": grant.generation,
        }

    def _authorization(self, principal: Principal, command: ReadCommand) -> dict:
        if (
            principal.environment_uid != self.binding.environment_uid
            or principal.caller_uid != self.binding.destination_workload_uid
            or principal.actor_uid not in {principal.caller_uid, command.actor_uid}
            or not self.public_key
        ):
            raise AdmissionDenied("The approved CRM workload is required")
        expected = {
            "iss": str(self.binding.destination_workload_uid),
            "aud": str(self.release_uid),
            "sub": str(command.actor_uid),
            "environment_uid": str(self.binding.environment_uid),
            "installation_uid": str(self.binding.installation_uid),
            "binding": self.binding.key,
            "operation": command.operation,
        }
        try:
            encoded = canonical(command.arguments)
            if len(encoded) > 65536:
                raise ValueError
            expected["arguments_hash"] = hashlib.sha256(encoded).hexdigest()
            claims = jwt.decode(
                command.authorization,
                self.public_key,
                algorithms=["EdDSA"],
                audience=expected["aud"],
                issuer=expected["iss"],
                options={"require": [*expected, "iat", "exp"]},
            )
            if (
                "grant" not in claims
                or type(claims["iat"]) is not int
                or type(claims["exp"]) is not int
                or not 0 < claims["exp"] - claims["iat"] <= 30
                or any(claims.get(key) != value for key, value in expected.items())
            ):
                raise ValueError
        except (jwt.PyJWTError, ValueError, TypeError, RecursionError):
            raise AdmissionDenied("The CRM read authorization is invalid or expired") from None
        return claims

    def _grant(self, actor: UUID) -> Grant:
        decision = self.lifecycle.peers.may_use(self.binding, actor)
        if not decision:
            raise AdmissionDenied("Gmail is unavailable for this caller")
        grant = self.lifecycle.active_grant(self.binding, actor)
        if grant is None or GMAIL_SCOPE not in grant.scopes:
            raise AdmissionDenied("A current Gmail grant is required")
        return replace(grant, binding_generation=decision if type(decision) is int else 0)

    def _review_ad(self, actor: UUID, grant: Grant, purpose: str) -> bytes:
        return canonical(
            [
                "erp.connector@v1",
                "gmail.review",
                purpose,
                str(self.binding.environment_uid),
                str(self.binding.installation_uid),
                self.binding.key,
                str(self.binding.destination_release_uid),
                str(self.binding.destination_workload_uid),
                str(actor),
                self._document(actor, grant),
                grant.binding_generation,
            ]
        )

    def _seal(self, actor, grant, purpose, payload):
        nonce = os.urandom(12)
        private = canonical({**payload, "expires_at": int(time()) + 900})
        sealed = self.cipher.encrypt(nonce, private, self._review_ad(actor, grant, purpose))
        return base64.urlsafe_b64encode(nonce + sealed).decode("ascii")

    def _open(self, actor, grant, purpose, token, context, audience):
        try:
            packed = base64.b64decode(token, altchars=b"-_", validate=True)
            document = json.loads(
                self.cipher.decrypt(
                    packed[:12], packed[12:], self._review_ad(actor, grant, purpose)
                )
            )
            if (
                document["expires_at"] <= time()
                or document["context"] != context
                or document["audience"] != audience
            ):
                raise ValueError
            return document
        except (InvalidTag, KeyError, TypeError, ValueError):
            raise LifecycleConflict("Gmail review expired or its CRM context changed") from None

    def search_mailbox(self, actor, query):
        grant = self._grant(actor)
        access = self.lifecycle.refresh(actor, grant, GMAIL_SCOPE)
        result = self.gmail.search(access, query)
        self._assert_current(actor, grant)
        return result

    def selected_message(self, actor, message_id):
        grant = self._grant(actor)
        access = self.lifecycle.refresh(actor, grant, GMAIL_SCOPE)
        message = self.gmail.message(access, message_id, grant.display_email,
                                    authorize_inline=lambda: self._assert_current(actor, grant))
        self._assert_current(actor, grant)
        return grant, message

    def submit_message(self, actor, command):
        grant, message = self.selected_message(actor, command.message_id)
        if fingerprint(message) != command.fingerprint:
            raise LifecycleConflict("This message changed. Review the current version.")
        if not self.lifecycle.open_fence(actor, grant, self.binding.key):
            raise AdmissionDenied("CRM did not admit the current mailbox grant")
        document = {**self._document(actor, grant), "installation_uid": str(self.binding.installation_uid)}
        self._assert_current(actor, grant)
        items = [
            {"purpose": "resolve", "reference": str(command.reference),
             "evidence": {"record_type": "email", "subject": message["subject"], "sent_at": message["sent_at"]}},
            {"purpose": "commit", "reference": str(command.reference),
             "evidence": {"record_type": "email", "grant": document, "message": message}},
        ]
        delivery = self.lifecycle.peers.deliver(self.binding, actor, grant.binding_generation, items)
        if not delivery:
            raise AdmissionDenied("ERP could not accept the selected email")
        return delivery

    def read(self, principal: Principal, command: ReadCommand) -> dict:
        proof = self._authorization(principal, command)
        actor, operation = command.actor_uid, command.operation
        request = REQUEST_MODELS[operation].model_validate(command.arguments)
        grant = self._grant(actor)
        if proof.get("binding_generation", 0) != grant.binding_generation:
            raise LifecycleConflict("The Gmail workflow changed; review it again")
        identity = self._document(actor, grant)
        envelope = {"installation_uid": str(self.binding.installation_uid), **identity}
        if operation == "grant":
            if proof["grant"] is not None:
                raise AdmissionDenied("Grant discovery does not accept a saved grant")
            if not self.lifecycle.open_fence(actor, grant, self.binding.key):
                raise AdmissionDenied("CRM did not admit the current Gmail grant")
            self._assert_current(actor, grant)
            return {"grant": envelope}
        if (
            not isinstance(proof["grant"], dict)
            or type(proof["grant"].get("generation")) is not int
            or proof["grant"] != identity
        ):
            raise LifecycleConflict("The Gmail connection changed; review it again")
        access = self.lifecycle.refresh(actor, grant, GMAIL_SCOPE)
        if operation == "search":
            result = self.gmail.search(access, request)
        elif operation in {"message.preview", "conversation.preview"}:
            result = self._preview(
                actor, grant, access, operation, request, command.arguments["context"]
            )
        elif operation in {"message.redeem", "conversation.redeem"}:
            result = {
                **self._redeem(
                    actor, grant, access, operation, request, command.arguments["context"]
                ),
                "grant": envelope,
            }
        else:
            result = {**self._sync(actor, grant, access, operation, request), "grant": envelope}
        self._assert_current(actor, grant)
        return result

    def _assert_current(self, actor, previous):
        if self._grant(actor).identity() != previous.identity():
            raise LifecycleConflict("The Gmail connection changed; review it again")

    def _preview(self, actor, grant, access, operation, request, context):
        details = {"context": context, "audience": request.audience}
        if operation == "message.preview":
            message = self.gmail.message(access, request.message_id, grant.display_email)
            token = self._seal(
                actor,
                grant,
                "message",
                {
                    **details,
                    "message_id": request.message_id,
                    "hash": fingerprint(message),
                },
            )
            return {"message": message, "preview_token": token}
        seed = self.gmail.metadata(access, request.message_id)
        thread_id = seed["thread_id"]
        candidates = self.gmail.thread(access, thread_id)
        if request.message_id not in {item["message_id"] for item in candidates}:
            raise LifecycleConflict("The reviewed message is outside the selected conversation")
        items, budget = [], 0
        for candidate in candidates[request.offset : request.offset + 25]:
            item = self.gmail.message(access, candidate["message_id"], grant.display_email)
            if item["provider_thread_id"] != thread_id:
                raise LifecycleConflict("The reviewed message changed conversations")
            budget += len(json.dumps(item).encode())
            if items and budget > 90000:
                break
            items.append(item)
        if not items:
            raise LifecycleConflict("No messages on this review page")
        token = self._seal(
            actor,
            grant,
            "conversation",
            {
                **details,
                "thread_id": thread_id,
                "hashes": {item["provider_message_id"]: fingerprint(item) for item in items},
            },
        )
        next_offset = request.offset + len(items)
        return {
            "items": items,
            "review_token": token,
            **details,
            "total_messages": len(candidates),
            "next_offset": next_offset if next_offset < len(candidates) else None,
        }

    def _redeem(self, actor, grant, access, operation, request, context):
        if operation == "message.redeem":
            saved = self._open(
                actor, grant, "message", request.preview_token, context, request.audience
            )
            message = self.gmail.message(access, saved["message_id"], grant.display_email)
            if fingerprint(message) != saved["hash"]:
                raise LifecycleConflict("The reviewed Gmail message changed")
            return {"messages": [message]}
        saved = self._open(
            actor, grant, "conversation", request.review_token, context, request.audience
        )
        if any(identifier not in saved["hashes"] for identifier in request.message_ids):
            raise LifecycleConflict("Select only messages from the reviewed Gmail page")
        messages = []
        for identifier in request.message_ids:
            message = self.gmail.message(access, identifier, grant.display_email)
            if (
                message["provider_thread_id"] != saved["thread_id"]
                or fingerprint(message) != saved["hashes"][identifier]
            ):
                raise LifecycleConflict("The reviewed Gmail conversation changed")
            messages.append(message)
        return {"messages": messages}

    def _sync(self, actor, grant, access, operation, request):
        identity = self._document(actor, grant)
        if request.account_key != identity["account_key"]:
            raise LifecycleConflict("This thread belongs to a different Google account")
        selection = request.model_dump(mode="json", exclude={"message_id"})
        context = {
            **selection,
            **identity,
            "binding": self.binding.key,
            "actor_uid": str(actor),
            "installation_uid": str(self.binding.installation_uid),
        }
        self._assert_selection(context)
        if operation == "sync.metadata":
            return {
                "items": [
                    item
                    for item in self.gmail.thread(access, request.thread_id)
                    if item["internal_date_ms"] >= request.cutoff_ms
                ]
            }
        metadata = self.gmail.metadata(access, request.message_id)
        if (
            metadata["thread_id"] != request.thread_id
            or metadata["internal_date_ms"] < request.cutoff_ms
        ):
            raise LifecycleConflict("Google returned metadata outside the selected thread")

        def authorize_body():
            self._assert_current(actor, grant)
            self._assert_selection(context)

        authorize_body()
        message = self.gmail.message(
            access,
            request.message_id,
            grant.display_email,
            authorize_inline=authorize_body,
        )
        if (
            message["provider_thread_id"] != request.thread_id
            or message["internal_date_ms"] < request.cutoff_ms
        ):
            raise LifecycleConflict("Google returned content outside the selected thread")
        return {"message": message}

    def _assert_selection(self, context):
        if not self.lifecycle.peers.selection_active(context):
            raise LifecycleConflict("The selected Gmail thread changed or stopped syncing")
