"""Contacts review claims for the configured destination and grant generation."""

import base64
import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from time import time
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from src.capabilities import CONTACTS_SCOPE as CONTACTS_SCOPE
from src.contacts import GooglePeopleContacts
from src.pilot_contract import Candidate
from src.pilot_contract import PreviewInput as PreviewInput

CAPABILITY = "people.contacts"
ADAPTER_ID = "google-workspace-v1"


@dataclass(frozen=True)
class Binding:
    key: str
    environment_uid: UUID
    installation_uid: UUID
    destination_release_uid: UUID
    destination_workload_uid: UUID
    workflow: str


@dataclass(frozen=True)
class Grant:
    connection_uid: UUID
    subject: str
    generation: int
    scopes: frozenset[str]
    access_token: SecretStr | None = None
    display_email: str | None = None
    binding_generation: int = 0

    def identity(self) -> tuple[UUID, str, int, int]:
        return self.connection_uid, self.subject, self.generation, self.binding_generation


@dataclass(frozen=True)
class Principal:
    environment_uid: UUID
    caller_uid: UUID
    actor_uid: UUID


class RedemptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    binding: str = Field(min_length=1, max_length=128)
    actor_uid: UUID
    claim_token: str = Field(min_length=32, max_length=65536)
    purpose: Literal["resolve", "commit"]


class PreviewItem(BaseModel):
    candidate: Candidate
    claim_token: str
    commit_claim_token: str | None = None


class PreviewResult(BaseModel):
    items: list[PreviewItem]
    next_page_token: str | None


class ResolvedContact(BaseModel):
    adapter_id: Literal["google-workspace-v1"] = ADAPTER_ID
    account_key: str
    external_id: str
    email: str | None = None
    payload_hash: str


class FencedContact(ResolvedContact):
    installation_uid: UUID
    connection_uid: UUID
    generation: int


class CommitContact(FencedContact):
    candidate: Candidate


class AdmissionDenied(Exception):
    """The connector could not establish current authority for the request."""


def account_key(actor: UUID, subject: str) -> str:
    return hashlib.sha256(f"{actor}:{subject}".encode()).hexdigest()


def candidate_digest(candidate: Candidate) -> str:
    encoded = json.dumps(
        candidate.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


class ContactsPilot:
    """Composition requires a server-owned binding and live grant/policy resolvers."""

    def __init__(
        self,
        binding: Binding,
        people: GooglePeopleContacts | None,
        *,
        find_active_grant: Callable[[Binding, UUID], Grant | None],
        may_use: Callable[[Binding, UUID], int | bool],
        sealing_key: bytes,
        clock: Callable[[], float] = time,
        access_token: Callable[[UUID, Grant], str] | None = None,
        open_fence: Callable[[UUID, Grant], bool] | None = None,
        capability: str = CAPABILITY,
        required_scope: str = CONTACTS_SCOPE,
        read_page: Callable | None = None,
        deliver_evidence: Callable | None = None,
    ):
        if len(sealing_key) != 32:
            raise ValueError("The claim key must be 256 bits")
        self.binding = binding
        self.people = people
        self.capability = capability
        self.required_scope = required_scope
        self.read_page = read_page
        self.deliver_evidence = deliver_evidence
        self.find_active_grant = find_active_grant
        self.may_use = may_use
        self.cipher = AESGCM(sealing_key)
        self.clock = clock
        self.access_token = access_token
        self.open_fence = open_fence

    def current_grant(self, principal: Principal, key: str, actor: UUID) -> Grant:
        if (
            key != self.binding.key
            or principal.environment_uid != self.binding.environment_uid
        ):
            raise AdmissionDenied("Google workflow is unavailable for this caller")
        decision = self.may_use(self.binding, actor)
        if not decision:
            raise AdmissionDenied("Google workflow is unavailable for this caller")
        grant = self.find_active_grant(self.binding, actor)
        if grant is None or self.required_scope not in grant.scopes:
            raise AdmissionDenied("A current Google grant is required")
        return replace(grant, binding_generation=decision if type(decision) is int else 0)

    def _associated_data(self, actor: UUID, purpose: str) -> bytes:
        return json.dumps(
            [
                "erp.connector@v1",
                self.capability,
                purpose,
                str(self.binding.environment_uid),
                str(self.binding.installation_uid),
                self.binding.key,
                self.binding.workflow,
                str(self.binding.destination_release_uid),
                str(self.binding.destination_workload_uid),
                str(actor),
            ],
            separators=(",", ":"),
        ).encode()

    def _seal(
        self, actor: UUID, grant: Grant, candidate: Candidate, purpose: str
    ) -> str:
        payload = {
            "connection_uid": str(grant.connection_uid),
            "subject": grant.subject,
            "generation": grant.generation,
            "binding_generation": grant.binding_generation,
            "external_id": candidate.external_id,
            "email": getattr(candidate, "email", None),
            "payload_hash": candidate_digest(candidate),
            "expires_at": int(self.clock()) + 900,
            "issued_at": int(self.clock()),
        }
        if purpose == "commit":
            payload["candidate"] = candidate.model_dump(mode="json")
        nonce = os.urandom(12)
        ciphertext = self.cipher.encrypt(
            nonce,
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(),
            self._associated_data(actor, purpose),
        )
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def preview(self, principal: Principal, query: PreviewInput) -> PreviewResult:
        actor = principal.actor_uid
        if (
            principal.caller_uid == self.binding.destination_workload_uid
            and actor == principal.caller_uid
        ):
            raise AdmissionDenied("Google preview requires a verified person")
        grant = self.current_grant(principal, query.binding, actor)
        if self.access_token:
            token = self.access_token(actor, grant)
        elif grant.access_token is not None:
            token = grant.access_token.get_secret_value()
        else:
            raise AdmissionDenied("The Google grant is unavailable")
        page = (
            self.read_page(token, query, grant)
            if self.read_page is not None
            else self.people.page(token, query.page_token)
        )
        current = self.current_grant(principal, query.binding, actor)
        if current.identity() != grant.identity():
            raise AdmissionDenied("The Google connection changed during preview")
        if page.items and self.open_fence:
            if not self.open_fence(actor, grant):
                raise AdmissionDenied("CRM did not admit the current Google grant")
            if (
                self.current_grant(principal, query.binding, actor).identity()
                != grant.identity()
            ):
                raise AdmissionDenied("The Google connection changed during preview")
        return PreviewResult(
            items=[
                PreviewItem(
                    candidate=item,
                    claim_token=self._seal(actor, grant, item, "resolve"),
                    commit_claim_token=(
                        self._seal(actor, grant, item, "commit")
                        if self.open_fence
                        else None
                    ),
                )
                for item in page.items
            ],
            next_page_token=page.next_page_token,
        )

    def redeem(
        self, principal: Principal, command: RedemptionInput
    ) -> ResolvedContact | FencedContact | CommitContact:
        if principal.caller_uid != self.binding.destination_workload_uid:
            raise AdmissionDenied("The destination workload is required")
        return self._open_claim(principal, command)

    def deliver(self, principal, reference, review, commit):
        actor = principal.actor_uid
        if principal.caller_uid != actor or actor == self.binding.destination_workload_uid or not self.deliver_evidence:
            raise AdmissionDenied("Select evidence as the signed-in account owner")
        items = []
        for purpose, token in (("resolve", review), ("commit", commit)):
            if not token:
                continue
            evidence = self._open_claim(principal, RedemptionInput(
                binding=self.binding.key, actor_uid=actor, claim_token=token, purpose=purpose,
            )).model_dump(mode="json")
            if items and any(items[0]["evidence"].get(k) != evidence.get(k)
                             for k in ("external_id", "payload_hash", "connection_uid", "generation")):
                raise AdmissionDenied("The selected evidence changed")
            items.append({"purpose": purpose, "reference": str(reference), "evidence": evidence})
        if len(items) == 2 and items[1]["evidence"].get("candidate"):
            items[0]["evidence"]["candidate"] = items[1]["evidence"]["candidate"]
        grant = self.current_grant(principal, self.binding.key, actor)
        delivery = self.deliver_evidence(self.binding, actor, grant.binding_generation, items)
        if not delivery:
            raise AdmissionDenied("ERP could not accept the selection")
        return delivery

    def _open_claim(self, principal, command):
        if command.purpose == "commit" and not self.open_fence:
            raise AdmissionDenied("This connector binding supports read-only claims")
        actor = command.actor_uid
        if principal.actor_uid not in {principal.caller_uid, actor}:
            raise AdmissionDenied("The requester does not match the claim owner")
        try:
            packed = base64.b64decode(
                command.claim_token, altchars=b"-_", validate=True
            )
            claims = json.loads(
                self.cipher.decrypt(
                    packed[:12],
                    packed[12:],
                    self._associated_data(actor, command.purpose),
                )
            )
        except (InvalidTag, ValueError) as exc:
            raise AdmissionDenied("The Google claim is invalid") from exc
        if claims["expires_at"] <= self.clock():
            raise AdmissionDenied("The Google review expired")
        grant = self.current_grant(principal, command.binding, actor)
        if (
            claims["connection_uid"] != str(grant.connection_uid)
            or claims["subject"] != grant.subject
            or claims["generation"] != grant.generation
            or claims.get("binding_generation") != grant.binding_generation
        ):
            raise AdmissionDenied(
                "The Google review expired or its connection changed"
            )
        values = dict(
            account_key=account_key(actor, grant.subject),
            external_id=claims["external_id"],
            email=claims["email"],
            payload_hash=claims["payload_hash"],
        )
        if not self.open_fence:
            return ResolvedContact(**values)
        values.update(
            installation_uid=self.binding.installation_uid,
            connection_uid=grant.connection_uid,
            generation=grant.generation,
        )
        if command.purpose == "commit":
            return CommitContact(**values, candidate=claims["candidate"])
        return FencedContact(**values)
