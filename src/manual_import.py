"""Manual imports share the connector's encrypted work store and versioned review model."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field

from src.google_calendar import CalendarPreview
from src.capabilities import MANUAL_BINDINGS
from src.gmail import fingerprint, publication_message
from src.gmail_contract import GmailCorrespondents
from src.mail_review import ReviewRecord
from src.oauth_store import LifecycleConflict
from src.pilot import AdmissionDenied, RedemptionInput, account_key, candidate_digest
from src.pilot_contract import PreviewInput

Kind = Literal["contact", "correspondent", "event", "message"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(Input):
    kind: Kind
    claim: str | None = Field(default=None, min_length=32, max_length=65536)
    query: dict = Field(default_factory=dict, max_length=8)
    message_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,256}$")
    fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Choice(Input):
    uid: UUID
    version: int = Field(gt=0)


class Decision(Input):
    version: int = Field(gt=0)
    action: Literal["create", "link", "dismiss", "retry"]
    target: Choice | None = None
    participant: Choice | None = None
    company: Choice | None = None
    deal: Choice | None = None
    first_name: str | None = Field(default=None, max_length=255)
    last_name: str | None = Field(default=None, max_length=255)
    subject: str | None = Field(default=None, min_length=1, max_length=255)
    audience: Literal["shared_crm_readers"] | None = None


class ManualImports:
    def __init__(self, sources, lifecycle, mailbox, store):
        self.sources = sources
        self.lifecycle = lifecycle
        self.mailbox = mailbox
        self.store = store

    def context(self, principal, kind):
        actor = principal.actor_uid
        key = MANUAL_BINDINGS[kind]
        source = self.sources[key]
        grant = source.current_grant(principal, key, actor)
        scope = {
            "binding": key,
            "installation_uid": str(source.binding.installation_uid),
            "connection_uid": str(grant.connection_uid),
            "generation": grant.generation,
            "account_key": account_key(actor, grant.subject),
        }
        parent = uuid5(
            source.binding.installation_uid, f"manual/{actor}/{scope['account_key']}/{kind}"
        )
        return actor, grant, scope, parent

    def load(self, principal, kind, uid):
        actor, grant, scope, parent = self.context(principal, kind)
        row = self.store.get(actor, uid)
        if (
            not row
            or str(row["parent_uid"]) != str(parent)
            or row["data"]["grant"] != scope
            or row["data"]["binding_generation"] != grant.binding_generation
        ):
            raise AdmissionDenied("This selection is unavailable for the current Google connection")
        return row

    def peer(self, row, phase, **fields):
        data = row["data"]
        result = self.lifecycle.peers.record_import(
            data["grant"]["binding"],
            {
                "actor_uid": str(row["actor_uid"]),
                "operation_uid": str(row["uid"]),
                **{
                    key: data[key]
                    for key in ("kind", "external_id", "fingerprint", "grant", "binding_generation")
                },
                "phase": phase,
                **fields,
            },
        )
        if result.get("status") == "rejected" and phase != "insert":
            if result["code"] in (401, 403):
                raise AdmissionDenied(result["reason"])
            raise LifecycleConflict(result["reason"])
        return result

    def prepare(self, principal, start):
        kind = start.kind
        actor, grant, scope, parent = self.context(principal, kind)
        key = scope["binding"]
        if kind == "message":
            if not start.message_id or not start.fingerprint:
                raise ValueError("Select an exact email")
            selected_grant, message = self.mailbox.selected_message(actor, start.message_id)
            digest = fingerprint(publication_message(message))
            if selected_grant.identity() != grant.identity() or digest != start.fingerprint:
                raise LifecycleConflict("The email changed. Preview it again.")
            if not self.lifecycle.open_fence(actor, grant, key):
                raise AdmissionDenied("CRM could not admit the mailbox grant")
            external_id = start.message_id
            reference = {"kind": kind, "message_id": external_id, "fingerprint": digest}
            subject, candidate, query = message["subject"] or "Untitled email", {}, {}
        else:
            source = self.sources[key]
            claim = source._open_claim(
                principal,
                RedemptionInput(
                    actor_uid=actor, binding=key, purpose="commit", claim_token=start.claim or ""
                ),
            )
            if (claim.connection_uid, claim.generation, claim.account_key) != (
                grant.connection_uid,
                grant.generation,
                scope["account_key"],
            ):
                raise LifecycleConflict("The selected Google account changed")
            query_type = {
                "event": CalendarPreview,
                "contact": PreviewInput,
                "correspondent": GmailCorrespondents,
            }[kind]
            query = query_type.model_validate(start.query).model_dump(mode="json")
            if query["binding"] != key:
                raise ValueError("The selection belongs to another source")
            candidate = claim.candidate.model_dump(mode="json")
            external_id, digest = claim.external_id, claim.payload_hash
            if kind == "event":
                prefix = "calendar:" + query["calendar_id"] + ":"
                if not external_id.startswith(prefix):
                    raise ValueError("Choose the event from its original calendar")
                reference = {
                    "kind": kind,
                    "calendar_id": query["calendar_id"],
                    "event_id": external_id[len(prefix) :],
                }
            else:
                reference = {
                    "kind": kind,
                    ("contact_key" if kind == "contact" else "correspondent_key"): external_id,
                }
            subject = (
                candidate.get("subject")
                or " ".join(filter(None, (candidate.get("first_name"), candidate.get("last_name"))))
                or candidate.get("email")
                or "Contact"
            )
        uid = uuid5(parent, external_id)
        data = {
            "kind": kind,
            "source": reference,
            "external_id": external_id,
            "fingerprint": digest,
            "grant": scope,
            "binding_generation": grant.binding_generation,
            "subject": subject,
            "candidate": candidate,
            "query": query,
            "issues": [],
            "matches": [],
        }
        previous = self.store.get(actor, uid)
        if previous and previous["status"] == "applying":
            if (
                previous["data"]["grant"] == scope
                and previous["data"]["binding_generation"] == grant.binding_generation
            ):
                return self.public(self.reconcile(self.load(principal, kind, uid)))
            # A newly opened generation fences the earlier writer. Reconcile its target
            # under the newly verified source account before replacing the decision.
            replay = self.peer(
                {
                    "uid": uid,
                    "actor_uid": actor,
                    "data": {**data, "fingerprint": previous["data"]["fingerprint"]},
                },
                "reconcile",
                **previous["data"].get("reconcile", {}),
            )
            if replay.get("target_uid"):
                previous = self.finish(previous, replay)
                if previous["data"]["fingerprint"] == digest:
                    return self.public(previous)
            elif replay["status"] != "ready":
                raise LifecycleConflict(replay.get("reason", "Reconcile the previous insert."))
        transient = {"uid": uid, "actor_uid": actor, "data": data}
        found = self.peer(transient, "inspect", email=candidate.get("email"))
        status = found["status"]
        data["matches"] = found.get("matches", [])
        if status == "conflict":
            data["issues"] = [{"path": "conflict", "question": found["reason"]}]
        elif status == "ready" and kind == "message":
            data["issues"] = [
                {
                    "path": "publication",
                    "question": "Which Contact should receive this email in shared CRM history?",
                }
            ]
        elif status == "ready" and data["matches"]:
            data["issues"] = [
                {
                    "path": "target",
                    "question": "Use an existing Contact or create a new one?",
                    "choices": [
                        {"value": m["uid"], "label": m["display_name"]} for m in data["matches"]
                    ],
                }
            ]
        elif status == "ready" and kind == "event" and not candidate.get("organizer"):
            data["issues"] = [
                {
                    "path": "participant",
                    "question": "Choose a participant or link an existing Interaction.",
                }
            ]
        if data["issues"]:
            status = "needs_review"
        if found.get("target_uid"):
            status = "already_exists"
            data["target_uid"] = str(found["target_uid"])
        if (
            previous
            and found.get("target_uid")
            and previous["data"].get("target_uid") == str(found["target_uid"])
            and previous["data"]["fingerprint"] == digest
        ):
            return {**self.public(previous), "status": "already_exists"}
        if previous and previous["data"] == data and previous["status"] == status:
            return self.public(previous)
        row = (
            self.store.save(previous, status, data)
            if previous
            else self.store.create(actor, parent, uid, status, data)
        )
        return self.public(row)

    def public(self, row):
        data = row["data"]
        result = {
            "uid": str(row["uid"]),
            "version": row["version"],
            "status": row["status"],
            **{
                k: data[k]
                for k in (
                    "kind",
                    "source",
                    "subject",
                    "issues",
                    "matches",
                    "candidate",
                    "fingerprint",
                    "target_uid",
                )
                if k in data
            },
        }
        if row["status"] == "needs_review":
            review = ReviewRecord(
                uid=row["uid"],
                version=row["version"],
                status="needs_review",
                binding=data["grant"]["binding"],
                source=data["source"],
                subject=data["subject"],
                issues=data["issues"],
            )
            result.update(
                review.model_dump(
                    mode="json", include={"source", "binding", "contract_version", "issues"}
                )
            )
        return result

    def listing(self, principal, kind, after=None):
        actor, grant, scope, parent = self.context(principal, kind)
        ids = self.store.listing(actor, parent, ("ready", "needs_review", "applying"), after=after)
        items = []
        for uid in ids:
            row = self.store.get(actor, uid)
            if (
                row
                and row["data"]["grant"] == scope
                and row["data"]["binding_generation"] == grant.binding_generation
            ):
                items.append(self.public(row))
        return {"items": items, "next": str(ids[-1]) if len(ids) == 50 else None}

    def reconcile(self, row):
        result = self.peer(row, "reconcile", **row["data"].get("reconcile", {}))
        if result.get("target_uid"):
            return self.finish(row, result)
        if result["status"] == "conflict":
            return self.store.save(
                row,
                "needs_review",
                {**row["data"], "issues": [{"path": "conflict", "question": result["reason"]}]},
            )
        return row

    def finish(self, row, result):
        data = dict(row["data"])
        for field in ("query", "candidate", "decision", "reconcile"):
            data.pop(field, None)
        data.update(issues=[], matches=[], target_uid=str(result["target_uid"]))
        status = result["status"]
        if status == "confirmed" and data.get("reviewed"):
            status = "created_after_review"
        return self.store.save(row, status, data)

    def refreshed(self, principal, row):
        data = row["data"]
        kind = data["kind"]
        actor, grant, _, _ = self.context(principal, kind)
        if kind == "message":
            current, item = self.mailbox.selected_message(actor, data["external_id"])
            item = publication_message(item)
            valid = (
                current.identity() == grant.identity() and fingerprint(item) == data["fingerprint"]
            )
        else:
            source = self.sources[MANUAL_BINDINGS[kind]]
            query_type = {
                "contact": PreviewInput,
                "correspondent": GmailCorrespondents,
                "event": CalendarPreview,
            }[kind]
            query = query_type.model_validate(data["query"])
            access = source.access_token(actor, grant)
            page = (
                source.read_page(access, query, grant)
                if source.read_page
                else source.people.page(access, query.page_token)
            )
            record = next((x for x in page.items if x.external_id == data["external_id"]), None)
            valid = record is not None and candidate_digest(record) == data["fingerprint"]
            item = data["candidate"]
        self.load(principal, kind, row["uid"])
        if not valid:
            raise LifecycleConflict("The source changed. Select and review its current version.")
        return item

    def decide(self, principal, kind, uid, decision):
        row = self.load(principal, kind, uid)
        if row["status"] == "applying":
            row = self.reconcile(row)
            if row["status"] == "applying" and decision.action != "retry":
                raise LifecycleConflict(
                    "Check the pending insert before making a different decision"
                )
        if row["status"] not in ("needs_review", "ready", "applying"):
            return self.public(row)
        if row["version"] != decision.version:
            raise LifecycleConflict("The review changed. Refresh before submitting.")
        data = dict(row["data"])
        if decision.action == "dismiss":
            for key in ("query", "candidate", "decision", "resolution", "reconcile"):
                data.pop(key, None)
            data.update(issues=[], matches=[])
            return self.public(self.store.save(row, "dismissed", data))
        if any(i["path"] == "conflict" for i in data["issues"]):
            raise LifecycleConflict("Reselect the changed record or dismiss this review.")
        if decision.action == "retry":
            if row["status"] != "applying":
                raise LifecycleConflict("This review has no outstanding insert")
            decision = Decision.model_validate(data["decision"])
        item = self.refreshed(principal, row)
        fields = {}
        if kind == "message":
            if decision.action != "create" or not decision.target or not decision.audience:
                raise ValueError("Choose a Contact and confirm the shared CRM audience.")
            publication = {
                "contact_uid": str(decision.target.uid),
                "contact_version": decision.target.version,
                "audience": decision.audience,
            }
            for key, choice in (("company", decision.company), ("deal", decision.deal)):
                if choice:
                    publication[key + "_uid"] = str(choice.uid)
                    publication[key + "_version"] = choice.version
            fields.update(publication=publication, message=item)
            data["reconcile"] = {"publication": publication}
        else:
            fields.update(candidate=item, action=decision.action, email=item.get("email"))
            if decision.action == "link":
                if not decision.target:
                    raise ValueError("Choose a versioned CRM record to link.")
                fields.update(
                    target_uid=str(decision.target.uid), target_version=decision.target.version
                )
                data["reconcile"] = {"target_uid": str(decision.target.uid)}
            elif kind == "event":
                if not decision.participant and not item.get("organizer"):
                    raise ValueError("Choose a meeting participant.")
                fields.update(
                    subject=decision.subject or item["subject"],
                    participant_version=decision.participant.version
                    if decision.participant
                    else None,
                    participant_uid=str(decision.participant.uid) if decision.participant else None,
                )
            else:
                names = {
                    name: getattr(decision, name)
                    if name in decision.model_fields_set
                    else item.get(name)
                    for name in ("first_name", "last_name")
                }
                fields["values"] = {
                    **names,
                    "emails": [{"email": x, "type": "other"} for x in item["emails"]],
                    "phones": [{"number": x, "type": "other"} for x in item["phones"]],
                }
                if not any((*names.values(), item["emails"])):
                    raise ValueError("Provide a name or email for this Contact.")
        if row["status"] != "applying":
            data.update(
                decision=decision.model_dump(mode="json", exclude_unset=True),
                reviewed=bool(data["issues"]),
                resolution={
                    "actor_uid": str(principal.actor_uid),
                    "version": row["version"],
                    "at": datetime.now(UTC).isoformat(),
                    "answers": decision.model_dump(mode="json", exclude_none=True),
                },
            )
            row = self.store.save(row, "applying", data)
        self.load(principal, kind, uid)
        result = self.peer(row, "insert", **fields)
        if result["status"] == "rejected":
            self.store.save(
                row,
                "needs_review",
                {**data, "issues": [{"path": "destination", "question": result["reason"]}]},
            )
            if result["code"] in (401, 403):
                raise AdmissionDenied(result["reason"])
            raise LifecycleConflict(result["reason"])
        if result["status"] == "conflict":
            row = self.store.save(
                row,
                "needs_review",
                {**data, "issues": [{"path": "conflict", "question": result["reason"]}]},
            )
        else:
            row = self.finish(row, result)
        return self.public(row)
