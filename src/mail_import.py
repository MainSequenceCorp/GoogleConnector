"""Gmail enrollments and restartable review/execute decisions."""

import hashlib
import json
from copy import copy
from dataclasses import replace
from datetime import UTC, datetime
from time import time
from uuid import UUID, uuid4, uuid5

from erp_mail_contracts import FINANCE_MAIL, VERSION, ImportCommand
from erp_mail_contracts.commands import WORKFLOW_CLASSES

from src.capabilities import GMAIL_SCOPE
from src.mail_labels import Routing, account_identity, read_rules
from src.mail_reader import SourceIssue
from src.mail_review import ReviewRecord, source_spans
from src.mail_schedule import (
    DAY,
    Frequency,
    change_frequency,
    daily_boundary,
    daily_time_utc,
    finish_window,
    frequency_of,
    scheduled_at,
)
from src.oauth_store import LifecycleConflict
from src.pilot import AdmissionDenied, account_key
from src.provider_http import ProviderReadError


class MailImport:
    def __init__(
        self,
        binding,
        lifecycle,
        mailbox,
        inference,
        store,
        processor,
        clock=time,
        *,
        job_settings=None,
    ):
        self.stream = "inbox"
        self.binding = replace(binding, key=FINANCE_MAIL, workflow="finance.mail-import")
        self.lifecycle, self.mailbox, self.inference, self.store = (
            lifecycle,
            mailbox,
            inference,
            store,
        )
        self.processor, self.clock = processor, clock
        self.job_settings = job_settings
        self.model_profile_uid = None

    def for_stream(self, stream, actor=None):
        if stream not in ("inbox", "sent"):
            raise ValueError("Unknown Gmail stream")
        service = copy(self)
        service.stream = stream
        if self.job_settings is not None:
            from src.mail_subscription import BoundSubscription, SubscriptionInference

            _, profile = self.job_settings.current(actor) if actor else (0, None)
            service.model_profile_uid = str(profile.uid) if profile else None
            service.processor = profile.display_name if profile else ""
            service.inference = None
            if profile:
                scope = service.enrollment_id(actor)
                bound = BoundSubscription(profile, scope)
                service.verify_subscription = bound.verify
                service.inference = SubscriptionInference(bound.complete, scope)
        return service

    def for_binding(self, key):
        if key not in WORKFLOW_CLASSES:
            raise AdmissionDenied("Unknown email import workflow")
        service = copy(self)
        service.binding = replace(
            self.binding, key=key, workflow=key.removeprefix("google-workspace.")
        )
        return service

    @property
    def classes(self):
        return WORKFLOW_CLASSES[self.binding.key][self.stream]

    def enrollment_id(self, actor):
        return uuid5(
            self.binding.installation_uid,
            f"{self.binding.environment_uid}/{actor}/{self.binding.key}/{self.stream}/mail-v1",
        )

    def grant(self, actor):
        generation = self.lifecycle.peers.may_use(self.binding, actor)
        grant = self.lifecycle.active_grant(self.binding, actor)
        if not generation or not grant or GMAIL_SCOPE not in grant.scopes:
            raise AdmissionDenied(
                "This import requires an active Gmail grant and destination binding"
            )
        return replace(grant, binding_generation=generation)

    def scope(self, grant, actor):
        return [
            str(grant.connection_uid),
            account_key(actor, grant.subject),
            grant.generation,
            grant.binding_generation,
            self.model_profile_uid or self.processor,
            self.stream,
            self.binding.key,
        ]

    def accepts_work(self, enrollment, work_scope):
        scope = enrollment["data"]["scope"]
        return bool(
            work_scope
            and len(work_scope) == len(scope)
            and work_scope[:4] == scope[:4]
            and work_scope[5:] == scope[5:]
            and (
                work_scope[4] == scope[4]
                or work_scope[4] in enrollment["data"].get("previous_processors", [])
            )
        )

    def needs_model_consent(self, data):
        return bool(
            data.get("awaiting_model")
            or data["scope"][4] != (self.model_profile_uid or self.processor)
        )

    def check_model(self, actor):
        if (
            self.job_settings is not None
            and self.model_profile_uid != self.job_settings.selected_uid(actor)
        ):
            raise LifecycleConflict("The analysis model changed. Reload the mail settings.")

    def setup(self, actor, start, pdf, enabled, frequency: Frequency = "daily"):
        if frequency not in ("off", "daily"):
            raise ValueError("Choose daily or turn off automatic extraction")
        uid = self.enrollment_id(actor)
        row = self.store.get(actor, uid)
        if not enabled:
            if row:
                self.store.save(row, "disabled", row["data"])
            return self.status(actor)
        grant = self.grant(actor)
        self.check_model(actor)
        if not self.processor:
            raise ProviderReadError("Choose your model subscription in Email imports → Import settings.")
        now = int(self.clock())
        if not 0 <= start <= now:
            raise ValueError("Choose a start date before or on today")
        data = {
            "scope": self.scope(grant, actor),
            "binding": self.binding.key,
            "stream": self.stream,
            "start": start,
            "end": None,
            "cursor": None,
            "pdf": pdf,
            "frequency": frequency,
            "schedule_revision": str(uuid4()),
        }
        if frequency != "off":
            data["next_due"] = daily_boundary(now) + DAY
        if row and row["status"] == "enabled":
            old = row["data"]
            scope = old["scope"]
            if scope == data["scope"] and not old.get("awaiting_model"):
                raise LifecycleConflict(
                    "Disable the current enrollment before replacing its settings"
                )
            if scope[:4] == data["scope"][:4] and scope[5:] == data["scope"][5:]:
                # Consent to a new processor does not rewind the mailbox or orphan its reviews.
                data = {
                    **old,
                    "scope": data["scope"],
                    "schedule_revision": str(uuid4()),
                    "previous_processors": sorted(
                        set([*old.get("previous_processors", []), scope[4]])
                    ),
                }
                data.pop("lease_until", None)
                data.pop("schedule_retry", None)
                data.pop("awaiting_model", None)
                if frequency_of(old) != frequency or old.get("frequency") == "weekly":
                    change_frequency(data, frequency, now)
        if row:
            self.store.save(row, "enabled", data)
        else:
            self.store.create(actor, uid, uid, "enabled", data)
        return self.status(actor)

    def status(self, actor):
        row = self.store.get(actor, self.enrollment_id(actor))
        enabled = bool(row and row["status"] == "enabled")
        data = row["data"] if row else {}
        frequency = frequency_of(data) if enabled else "off"
        needs_consent = enabled and self.needs_model_consent(data)
        due = scheduled_at("enabled", data) or daily_boundary(int(self.clock()))
        return {
            "enabled": enabled,
            "frequency": frequency,
            "scheduled_available": self.job_settings is None or self.job_settings.scheduled_available,
            "daily_time_utc": daily_time_utc(),
            "schedule_revision": data.get("schedule_revision"),
            "next_run_at": datetime.fromtimestamp(due, UTC).isoformat()
            if frequency != "off" and not needs_consent
            else None,
            "processor": self.processor,
            "model_profile_uid": self.model_profile_uid,
            "requires_model_consent": needs_consent,
            "allow_pdf": bool(row and row["data"]["pdf"]),
            "stream": self.stream,
            "classes": self.classes,
        }

    def change_schedule(self, actor, frequency: Frequency, expected_revision):
        if frequency not in ("off", "daily"):
            raise ValueError("Choose daily or turn off automatic extraction")
        if frequency == "off":
            row = self.store.get(actor, self.enrollment_id(actor))
            if not row or row["status"] != "enabled":
                raise LifecycleConflict("The enrollment is no longer enabled")
        else:
            row, _ = self.context(actor)
        data = dict(row["data"])
        if data.get("schedule_revision") != expected_revision:
            raise LifecycleConflict("Reload the current automatic extraction settings")
        previous = frequency_of(data)
        if frequency != previous:
            now = int(self.clock())
            change_frequency(data, frequency, now)
            data["schedule_revision"] = str(uuid4())
            data.pop("lease_until", None)
            data.pop("schedule_retry", None)
            self.store.save(row, "enabled", data)
        return self.status(actor)

    def context(self, actor):
        self.check_model(actor)
        row = self.store.get(actor, self.enrollment_id(actor))
        grant = self.grant(actor)
        if (
            not row
            or row["status"] != "enabled"
            or row["data"].get("awaiting_model")
            or self.scope(grant, actor) != row["data"]["scope"]
        ):
            raise AdmissionDenied(
                "Enable an enrollment for the current mailbox grant and processor"
            )
        return row, grant

    def check(self, actor, enrollment, grant):
        if getattr(self, "dispatch_guard", None):
            self.dispatch_guard()
        row, current = self.context(actor)
        if row["version"] != enrollment["version"] or current.identity() != grant.identity():
            raise LifecycleConflict("Enrollment changed during import")

    def run_page(self, actor, *, through=None):
        enroll, grant = self.context(actor)
        if getattr(self, "verify_subscription", None):
            self.verify_subscription()
        now = int(self.clock())
        data = enroll["data"]
        end = data.get("end") or now
        if through is not None:
            due = data.get("next_due", 0) or through
            eligible = scheduled_at(enroll["status"], data)
            if eligible is None or eligible > through:
                if eligible != enroll["scheduled_at"]:
                    self.store.save(enroll, "enabled", data)
                return None
            end = data.get("end") or due
        if enroll["data"].get("lease_until", 0) > now:
            raise LifecycleConflict("A scan is already running for this stream")
        enroll = self.store.save(
            enroll,
            "enabled",
            {**data, "end": end, "lease_until": now + 900},
        )
        try:
            return self._process_page(actor, enroll, grant, scheduled=through is not None)
        finally:
            current = self.store.get(actor, enroll["uid"])
            if current and current["version"] == enroll["version"]:
                data = dict(current["data"])
                data.pop("lease_until", None)
                self.store.save(current, "enabled", data)

    def routing(self, actor, grant, scheduled):
        allowed = set(self.classes)
        for key in WORKFLOW_CLASSES:
            if key == self.binding.key:
                continue
            other = self.for_binding(key)
            row = self.store.get(actor, other.enrollment_id(actor))
            if not row or row["status"] != "enabled":
                continue
            data = row["data"]
            if other.needs_model_consent(data) or (scheduled and frequency_of(data) == "off"):
                continue
            try:
                other_grant = other.grant(actor)
            except AdmissionDenied:
                continue
            if data["scope"] == other.scope(other_grant, actor) and account_identity(
                other_grant
            ) == account_identity(grant):
                allowed.update(other.classes)
        return Routing(read_rules(self, actor, grant, self.stream), tuple(sorted(allowed)))

    def subject_decisions(self, actor, enroll, grant, tasks, check, routing):
        # Destinations share only the subject decision for the same effective route.
        parent = uuid5(
            self.binding.installation_uid,
            json.dumps(
                [
                    "routing-v2",
                    str(self.binding.environment_uid),
                    str(actor),
                    account_key(actor, grant.subject),
                    str(grant.connection_uid),
                    grant.generation,
                    self.model_profile_uid or self.processor,
                    self.stream,
                    routing.allowed,
                    routing.book["revision"],
                ]
            ),
        )
        decisions, missing = {}, []
        for mid, title, uid, labels in tasks:
            route = routing.match(labels)
            if route["mode"] == "direct":
                decisions[uid] = (route["keys"], route)
                continue
            digest = hashlib.sha256(title.encode()).hexdigest()
            cache_uid = uuid5(parent, f"{mid}/{digest}/{route['fingerprint']}")
            saved = self.store.get(actor, cache_uid)
            if saved:
                decisions[uid] = (saved["data"]["classes"], route)
            else:
                missing.append((title, uid, cache_uid, route))
        if missing:
            check()
            hints = [route["keys"] for _, _, _, route in missing]
            routed = self.inference.classify(
                [title for title, *_ in missing],
                self.stream,
                list(routing.allowed),
                **({"suggested_classes": hints} if any(hints) else {}),
            )
            for (_, uid, cache_uid, route), classes in zip(missing, routed, strict=True):
                check()
                cached = self.store.create(
                    actor, parent, cache_uid, "subject_decision", {"classes": classes}, fence=enroll
                )
                decisions[uid] = (cached["data"]["classes"], route)
        return {
            uid: ([k for k in keys if k in self.classes], route)
            for uid, (keys, route) in decisions.items()
        }

    def _process_page(self, actor, enroll, grant, *, scheduled):
        data = dict(enroll["data"])
        data.pop("lease_until", None)
        end = data["end"]
        token = None

        def access_token():
            nonlocal token
            if token is None:
                token = self.lifecycle.refresh(actor, grant, GMAIL_SCOPE)
            return token

        deferred = 0

        def check():
            self.check(actor, enroll, grant)

        def resume(work):
            nonlocal deferred
            private = work["data"]
            if not self.accepts_work(enroll, private.get("scope")) or private.get(
                "retry_after", 0
            ) > int(self.clock()):
                return
            try:
                if private.get("candidate"):
                    self.apply(actor, enroll, grant, work)
                else:
                    self.process_message(
                        actor, enroll, grant, access_token(), work, check, scheduled
                    )
            except (ProviderReadError, ValueError):
                deferred += 1
                current = self.store.get(actor, work["uid"])
                attempts = current["data"].get("attempts", 0) + 1
                self.store.save(
                    current,
                    "processing_failed",
                    {
                        **current["data"],
                        "attempts": attempts,
                        "retry_after": int(self.clock()) + min(3600, 60 * 2 ** min(attempts, 6)),
                    },
                    fence=enroll,
                )

        resume_after = dict(data.get("resume_after", {}))
        for state in ("applying", "selected", "extracted", "processing_failed"):
            after = UUID(resume_after[state]) if state in resume_after else None
            page = self.store.listing(actor, enroll["uid"], state, after=after)
            for uid in page:
                row = self.store.get(actor, uid)
                if row and row["status"] == state:
                    resume(row)
            if len(page) == 50:
                resume_after[state] = str(page[-1])
            else:
                resume_after.pop(state, None)
        data["resume_after"] = resume_after
        if end <= data["start"]:
            finish_window(data, end)
            self.store.save(enroll, "enabled", data)
            return {"processed": 0, "more": False, "deferred": deferred}
        subjects, cursor = self.mailbox.subjects(
            access_token(), self.stream, data["start"], end, data["cursor"], check
        )
        tasks = []
        for mid, title, labels in subjects:
            message_uid = uuid5(
                self.binding.installation_uid,
                f"{self.binding.key}/{self.stream}/{grant.subject}/{mid}",
            )
            uid = uuid5(message_uid, str(actor))
            if not self.store.get(actor, uid):
                tasks.append((mid, title, uid, labels))
        fresh = [task for task in tasks if task[1].strip()]
        check()
        decisions = (
            self.subject_decisions(
                actor, enroll, grant, fresh, check, self.routing(actor, grant, scheduled)
            )
            if fresh
            else {}
        )
        for mid, title, uid, _ in tasks:
            check()
            classes, route = decisions.get(uid, ([], None))
            if not classes:
                self.store.create(
                    actor, enroll["uid"], uid, "skipped", {"scope": data["scope"]}, fence=enroll
                )
                continue
            row = self.store.create(
                actor,
                enroll["uid"],
                uid,
                "selected",
                {
                    "scope": data["scope"],
                    "message_id": mid,
                    "subject": title,
                    "classes": classes,
                    "routing": route,
                },
                fence=enroll,
            )
            resume(row)
        if cursor:
            data["cursor"] = cursor
        else:
            finish_window(data, end)
        self.store.save(enroll, "enabled", data)
        return {"processed": len(tasks), "more": bool(cursor), "deferred": deferred}

    def prepare_read(self, actor, enroll, grant, token, row, check, scheduled):
        check()
        data = row["data"]
        current = self.routing(actor, grant, scheduled)
        prior = data.get("routing")
        if prior == current.match([]) and not (current.book["rules"] and data.get("attempts")):
            return row, []

        # A label-dependent or stale selection must be justified by current metadata.
        check()
        mid = data["message_id"]
        metadata = self.mailbox.metadata(token, mid, self.stream)
        if metadata and metadata["subject"].strip():
            title, labels = metadata["subject"], metadata["labels"]
            current = self.routing(actor, grant, scheduled)
            if prior == current.match(labels) and title == data["subject"]:
                return row, labels
            uid = row["uid"]
            classes, route = self.subject_decisions(
                actor,
                enroll,
                grant,
                [(mid, title, uid, labels)],
                check,
                current,
            )[uid]
            if classes:
                data = {**data, "subject": title, "classes": classes, "routing": route}
                return self.store.save(row, "selected", data, fence=enroll), labels
        self.store.save(row, "skipped", {"scope": data["scope"]}, fence=enroll)
        return None, []

    def process_message(self, actor, enroll, grant, token, row, check, scheduled=False):
        if "events" not in row["data"]:
            row, labels = self.prepare_read(actor, enroll, grant, token, row, check, scheduled)
            if row is None:
                return
            data = row["data"]
            mid, title = data["message_id"], data["subject"]
            prior = data["routing"]
            observed_labels = labels

            def check_labels(labels):
                nonlocal observed_labels
                check()
                if self.routing(actor, grant, scheduled).match(labels) != prior:
                    raise ProviderReadError("Message routing changed. Retry from subject metadata.")
                observed_labels = labels

            check_labels(labels)
            try:
                passages = self.mailbox.passages(
                    token,
                    mid,
                    self.stream,
                    title,
                    grant.display_email,
                    enroll["data"]["pdf"],
                    check,
                    check_labels=check_labels,
                )
            except SourceIssue:
                check_labels(observed_labels)
                passages = None
            events = []
            processed = set()

            def extract(key):
                if passages is None:
                    return None
                try:
                    check_labels(observed_labels)
                    return self.inference.extract(passages, self.stream, key, self.classes)
                except SourceIssue:
                    return None

            for key in data["classes"]:
                if key in processed:
                    continue
                check()
                result = extract(key)
                processed.add(key)
                if result and result.disposition == "mismatch":
                    key = result.corrected_class
                    if key in processed:
                        continue
                    processed.add(key)
                    check()
                    result = extract(key)
                if not result or result.disposition in {"uncertain", "mismatch"}:
                    events.append(
                        {
                            "classification": key,
                            "issues": [
                                {
                                    "path": "source",
                                    "question": "Supply the missing source text for this event, or dismiss it.",
                                }
                            ],
                        }
                    )
                elif result.disposition == "matched":
                    for assertion in result.events:
                        events.append(
                            {
                                "classification": key,
                                "candidate": assertion.model_dump(mode="json", exclude_none=True),
                                "spans": source_spans(assertion, passages),
                            }
                        )
            row = self.store.save(row, "extracted", {**data, "events": events}, fence=enroll)
        data = row["data"]
        mid, title = data["message_id"], data["subject"]
        for index, event in enumerate(data["events"]):
            check()
            uid = uuid5(UUID(str(row["uid"])), f"event/{index}")
            work = self.store.get(actor, uid) or self.store.create(
                actor,
                enroll["uid"],
                uid,
                "needs_review" if event.get("issues") else "extracted",
                {
                    "scope": data["scope"],
                    "subject": title,
                    "message_id": mid,
                    "contract_version": VERSION,
                    **event,
                    "answers": {},
                    "reviewed": False,
                },
                fence=enroll,
            )
            if work["status"] in {"extracted", "applying"}:
                self.apply(actor, enroll, grant, work)
        self.store.save(
            row,
            "finished" if row["data"]["events"] else "skipped",
            {"scope": data["scope"]},
            fence=enroll,
        )

    def apply(self, actor, enroll, grant, row):
        self.check(actor, enroll, grant)
        data = dict(row["data"])
        if not self.accepts_work(enroll, data["scope"]):
            raise AdmissionDenied("This import belongs to another grant")
        command = ImportCommand(
            stream=self.stream,
            contract_version=data.get("contract_version", "1"),
            actor_uid=actor,
            installation_uid=self.binding.installation_uid,
            binding_generation=grant.binding_generation,
            event_uid=UUID(str(row["uid"])),
            assertion=data["candidate"],
            answers=data["answers"],
            reviewed=data["reviewed"],
            execute=False,
        )
        if row["status"] != "applying":
            row = self.store.save(row, "applying", data, fence=enroll)
        self.check(actor, enroll, grant)
        result = self.lifecycle.peers.import_event(self.binding.key, command)
        if result.status == "ready":
            self.check(actor, enroll, grant)
            result = self.lifecycle.peers.import_event(
                self.binding.key, command.model_copy(update={"execute": True})
            )
        data["issues"] = [i.model_dump(mode="json") for i in result.issues]
        data["result"] = result.model_dump(mode="json")
        if result.status == "needs_review":
            # Validate the stored envelope before publishing the exception to its owner.
            self.review(row, data)
        else:
            candidate = data["candidate"]
            facts = candidate["source_facts"]
            data["label"] = (
                facts.get("invoice_number")
                or candidate["record"].get("name")
                or candidate["record"].get("role")
                or data["classification"]
            )
            data["finished_at"] = int(self.clock())
            data.pop("candidate", None)
            data.pop("spans", None)
            for entry in data.get("resolutions", []):
                old_answers = entry.pop("answers", {})
                entry.setdefault("paths", sorted(old_answers))
            data.pop("original", None)
            data.pop("answers", None)
            data.pop("subject", None)
            data.pop("message_id", None)
        return self.store.save(row, result.status, data, fence=enroll)

    def activity(self, actor, after=None):
        enroll, grant = self.context(actor)
        statuses = (
            "automatically_classified",
            "created_after_review",
            "already_exists",
            "processing_failed",
        )
        ids = self.store.listing(actor, enroll["uid"], statuses, after=after)
        items = []
        for uid in ids:
            row = self.store.get(actor, uid)
            if not row or not self.accepts_work(enroll, row["data"].get("scope")):
                continue
            data = row["data"]
            result = data.get("result") or {}
            items.append(
                {
                    "uid": str(uid),
                    "status": row["status"],
                    "label": data.get("label") or data.get("subject"),
                    "classification": data.get("classification"),
                    "record_uid": result.get("invoice_uid") or result.get("record_uid"),
                    "finished_at": data.get("finished_at"),
                }
            )
        return {"items": items, "next": str(ids[-1]) if len(ids) == 50 else None}

    def listing(self, actor, after=None):
        enroll, grant = self.context(actor)
        ids = self.store.listing(actor, self.enrollment_id(actor), "needs_review", after=after)
        return {
            "items": [
                self.public(r)
                for uid in ids
                if (r := self.store.get(actor, uid))
                and self.accepts_work(enroll, r["data"].get("scope"))
            ],
            "next": str(ids[-1]) if len(ids) == 50 else None,
        }

    def review(self, row, data):
        return ReviewRecord(
            uid=row["uid"],
            version=row["version"],
            contract_version=data.get("contract_version", "1"),
            status="needs_review",
            binding=self.binding.key,
            stream=self.stream,
            classification=data["classification"],
            message_id=data["message_id"],
            subject=data["subject"],
            candidate=data.get("candidate"),
            spans=data.get("spans", []),
            answers=data.get("answers", {}),
            objects=(data.get("result") or {}).get("objects", {}),
            issues=data["issues"],
        )

    def public(self, row):
        if row["status"] == "needs_review":
            return self.review(row, row["data"]).model_dump(mode="json")
        data = row["data"]
        return {
            "uid": str(row["uid"]),
            "status": row["status"],
            "version": row["version"],
            "subject": data.get("subject"),
            "candidate": data.get("candidate"),
            "answers": data.get("answers", {}),
            "issues": data.get("issues", []),
            "result": data.get("result"),
        }

    def resolve(self, actor, uid, version, answers, dismiss):
        enroll, grant = self.context(actor)
        row = self.store.get(actor, uid)
        if (
            not row
            or str(row["parent_uid"]) != str(enroll["uid"])
            or not self.accepts_work(enroll, row["data"].get("scope"))
        ):
            raise AdmissionDenied("Review unavailable in this enrollment")
        if row["version"] != version or row["status"] != "needs_review":
            raise LifecycleConflict("Reload the current review")
        data = dict(row["data"])
        if dismiss:
            return self.public(
                self.store.save(row, "dismissed", {"scope": data["scope"]}, fence=enroll)
            )
        allowed = {i["path"] for i in data["issues"]}
        if not set(answers) <= allowed or any(not v.strip() for v in answers.values()):
            raise ValueError("Only open issues can be answered")
        if "source" in answers:
            if len(answers) != 1:
                raise ValueError("Submit the replacement source before answering field questions")
            sections = {"subject": data["subject"], "reviewer_text": answers["source"]}
            result = self.inference.extract(sections, self.stream, data["classification"])
            if len(result.events) != 1:
                raise ValueError("Supply evidence for one identifiable ERP event")
            if "candidate" in data and "original" not in data:
                data["original"] = {"candidate": data["candidate"], "spans": data.get("spans", [])}
            data["candidate"] = result.events[0].model_dump(mode="json", exclude_none=True)
            data["spans"] = source_spans(result.events[0], sections)
            # Indexed answers from a previous extraction may refer to a different line.
            data["answers"] = {}
        elif not data.get("candidate"):
            raise ValueError("Provide source evidence to identify the ERP event")
        else:
            data["answers"] = {**data.get("answers", {}), **answers}
        data.setdefault("resolutions", []).append(
            {
                "actor_uid": str(actor),
                "at": int(self.clock()),
                "version": version,
                "paths": sorted(answers),
                "answers": {key: value for key, value in answers.items() if key != "source"},
            }
        )
        data["reviewed"] = True
        saved = self.store.save(row, "applying", data, fence=enroll)
        return self.public(self.apply(actor, enroll, grant, saved))
