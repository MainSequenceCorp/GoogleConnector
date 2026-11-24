"""Mailbox-owner label settings and their effective per-message routing decisions."""

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID, uuid5

from erp_mail_contracts import Strict
from erp_mail_contracts.commands import WORKFLOW_CLASSES
from erp_mail_contracts.registry import CATALOGUE
from pydantic import Field

from src.capabilities import GMAIL_SCOPE
from src.oauth_store import LifecycleConflict
from src.pilot import AdmissionDenied, account_key


class LabelRule(Strict):
    label_id: Annotated[str, Field(min_length=1, max_length=256)]
    mode: Literal["suggest", "direct"]
    class_keys: list[Annotated[str, Field(min_length=1, max_length=128)]]


class RuleChange(Strict):
    expected_revision: UUID
    rules: list[LabelRule]


class InvalidRule(ValueError):
    def __init__(self, index, field, message):
        self.path = f"rules.{index}.{field}"
        super().__init__(message)


def account_identity(grant):
    return grant.connection_uid, grant.subject, grant.generation


def rule_uid(service, actor, grant, stream):
    return uuid5(
        service.binding.installation_uid,
        json.dumps(
            [
                "mail-label-rules-v1",
                str(service.binding.environment_uid),
                str(actor),
                account_key(actor, grant.subject),
                stream,
            ]
        ),
    )


def representation(uid, grant, row):
    version = row["version"] if row else 0
    revision = uuid5(uid, f"{grant.connection_uid}/{grant.generation}/{version}")
    rules = []
    for rule in row["data"]["rules"] if row else ():
        keys = [key for key in rule["class_keys"] if key in CATALOGUE]
        if keys:
            rules.append({**rule, "class_keys": keys})
    return {"revision": str(revision), "rules": rules}


def read_rules(service, actor, grant, stream):
    uid = rule_uid(service, actor, grant, stream)
    return representation(uid, grant, service.store.get(actor, uid))


class OwnerLabelRules:
    def __init__(self, service, actor, stream):
        self.service, self.actor, self.stream = service, actor, stream

    def authority(self):
        grant = None
        concepts = {}
        for binding, streams in WORKFLOW_CLASSES.items():
            try:
                current = self.service.for_binding(binding).grant(self.actor)
            except AdmissionDenied:
                continue
            if grant and account_identity(grant) != account_identity(current):
                raise LifecycleConflict("The Google account changed. Reload label rules.")
            grant = current
            for key in streams[self.stream]:
                module, name = key.split(".", 1)
                concepts[key] = {
                    "class_key": key,
                    "display_name": name.replace("_", " ").capitalize(),
                    "destination": module.title(),
                }
        if not grant:
            raise AdmissionDenied("Label rules require Gmail access and an authorized mail import.")
        return grant, concepts

    def get(self):
        grant, _ = self.authority()
        return read_rules(self.service, self.actor, grant, self.stream)

    def labels(self, grant):
        token = self.service.lifecycle.refresh(self.actor, grant, GMAIL_SCOPE)
        return self.service.mailbox.user_labels(token)

    def options(self):
        grant, concepts = self.authority()
        labels = self.labels(grant)
        current, concepts = self.authority()
        if account_identity(grant) != account_identity(current):
            raise LifecycleConflict("The Google account changed. Reload label rules.")
        return {
            "labels": labels,
            "concepts": sorted(concepts.values(), key=lambda c: c["display_name"]),
            "connection_uid": str(grant.connection_uid),
            "generation": grant.generation,
            "revision": read_rules(self.service, self.actor, grant, self.stream)["revision"],
        }

    def replace(self, change):
        grant, _ = self.authority()
        uid = rule_uid(self.service, self.actor, grant, self.stream)
        row = self.service.store.get(self.actor, uid)
        saved = representation(uid, grant, row)
        if str(change.expected_revision) != saved["revision"]:
            raise LifecycleConflict("Label rules changed. Reload to see the current rules.")
        original = {r["label_id"]: r for r in saved["rules"]}
        rules = [rule.model_dump() for rule in change.rules]
        changed = [r for r in rules if r != original.get(r["label_id"])]
        labels = {l["id"] for l in self.labels(grant)} if changed else set()
        current, concepts = self.authority()
        if account_identity(current) != account_identity(grant):
            raise LifecycleConflict("The Google account changed. Reload label rules.")
        seen = set()
        for i, rule in enumerate(rules):
            label, keys = rule["label_id"], rule["class_keys"]
            if label in seen:
                raise InvalidRule(i, "label_id", "Choose a different Gmail label for each rule.")
            seen.add(label)
            if (
                not keys
                or len(set(keys)) != len(keys)
                or (rule["mode"] == "direct" and len(keys) != 1)
            ):
                raise InvalidRule(
                    i, "class_keys", "Choose distinct concepts, or exactly one for a direct route."
                )
            old = original.get(label)
            if rule == old:
                continue
            if label not in labels:
                raise InvalidRule(i, "label_id", "Choose an available user-created Gmail label.")
            # A removed permission may stay on an existing suggestion, or be removed.
            retained = set(old["class_keys"]) if old and old["mode"] == rule["mode"] else set()
            if set(keys) - concepts.keys() - retained:
                raise InvalidRule(i, "class_keys", "Choose concepts available for this stream.")
        data = {"rules": rules}
        if row:
            result = self.service.store.save(row, "label_rules", data, grant=grant)
        else:
            result = self.service.store.create(
                self.actor, uid, uid, "label_rules", data, grant=grant
            )
        return representation(uid, grant, result)


@dataclass(frozen=True)
class Routing:
    book: dict
    allowed: tuple[str, ...]

    def match(self, label_ids):
        matched = []
        direct = set()
        hints = set()
        for rule in self.book["rules"]:
            if rule["label_id"] not in label_ids:
                continue
            keys = sorted(set(self.allowed).intersection(rule["class_keys"]))
            if keys:
                matched.append((rule["label_id"], rule["mode"], keys))
                hints.update(keys)
                if rule["mode"] == "direct":
                    direct.update(keys)
        mode = "direct" if direct and len(hints) == 1 else "suggest" if hints else "subject"
        fingerprint = hashlib.sha256(
            json.dumps([self.allowed, sorted(matched)]).encode()
        ).hexdigest()
        return {
            "mode": mode,
            "keys": sorted(hints),
            "revision": self.book["revision"],
            "fingerprint": fingerprint,
        }
