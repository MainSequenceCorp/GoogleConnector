"""Durable launch reservations and leases for a single mailbox owner."""

from time import time
from uuid import UUID, uuid5

from pydantic import Field

from mainsequence.client.exceptions import BadRequestError
from src.mail_schedule import BatchRequest, daily_boundary
from src.oauth_store import LifecycleConflict
from src.pilot import AdmissionDenied


class OwnerWindow(BatchRequest):
    user_uid: UUID

    def arguments(self):
        return ["--user-uid", str(self.user_uid), "--through", str(self.through)]


class WorkerVisit(OwnerWindow):
    run_uid: UUID
    selection_uid: UUID | None = None
    answers: dict[str, str] = Field(default_factory=dict, max_length=250)


class StageApproval(WorkerVisit):
    enrollment_uid: UUID
    schedule_revision: str | None
    scope: list


class LaunchReceipt(OwnerWindow):
    attempt: UUID
    run_uid: UUID | None = None


class Dispatches:
    def __init__(self, importer):
        self.work = importer.store
        self.installation = importer.binding.installation_uid
        self.environment = importer.binding.environment_uid
        self.clock = importer.clock

    def key(self, window):
        return uuid5(
            self.installation, f"{self.environment}/{window.user_uid}/worker/{window.through}"
        )

    def lock_key(self, actor):
        return uuid5(self.installation, f"{self.environment}/{actor}/active-worker")

    def reserve(self, window, attempt):
        actor, uid = window.user_uid, self.key(window)
        if not self.work.due_enrollments(window.through, actor=actor, limit=1):
            return False
        row = self.work.get(actor, uid)
        now = int(self.clock())
        data = {"attempt": str(attempt), "through": window.through, "until": now + 300}
        try:
            if row is None:
                self.work.create(actor, uid, uid, "submitting", data)
            elif row["status"] != "completed" and row["data"]["until"] <= now:
                self.work.save(row, "submitting", data)
            else:
                return False
        except LifecycleConflict:
            return False
        return True

    def receipt(self, command):
        row = self.work.get(command.user_uid, self.key(command))
        if row and row["status"] == "submitting" and row["data"]["attempt"] == str(command.attempt):
            data = dict(row["data"])
            if command.run_uid:
                data.update(run=str(command.run_uid), until=int(self.clock()) + 3600)
            try:
                self.work.save(row, "accepted" if command.run_uid else "uncertain", data)
            except LifecycleConflict:
                # A concurrent receipt or reservation may already have advanced this dispatch.
                current = self.work.get(command.user_uid, self.key(command))
                if current["data"].get("run") != str(command.run_uid):
                    raise

    def claim(self, command):
        actor, key, run = command.user_uid, self.key(command), str(command.run_uid)
        row = self.work.get(actor, key)
        if not row:
            raise AdmissionDenied("No dispatch exists for this mailbox window")
        if row["status"] in {"submitting", "uncertain"}:
            return "awaiting_receipt"
        if row["status"] not in {"accepted", "running"}:
            return "inactive"
        now = int(self.clock())
        if row["data"].get("run") != run:
            return "inactive"
        if row["status"] == "running" and row["data"]["until"] <= now:
            raise LifecycleConflict("This mailbox run expired before renewal")
        # Serialize overlapping cutoffs for the same owner independently of other users.
        lock_key = self.lock_key(actor)
        lock = self.work.get(actor, lock_key)
        lock_data = {"run": run, "until": now + 600, "through": command.through}
        if lock and lock["data"]["run"] != run and lock["data"]["until"] > now:
            return "busy"
        lease_change = (
            self.work.update_row(lock, "owner_lease", lock_data)
            if lock
            else self.work.insert_row(actor, lock_key, lock_key, "owner_lease", lock_data)
        )
        try:
            self.work.store.write(
                lease_change, self.work.update_row(row, "running", {**row["data"], **lock_data})
            )
        except (BadRequestError, LifecycleConflict):
            latest = self.work.get(actor, lock_key)
            if latest and latest["data"]["until"] > now:
                return "busy"
            raise
        return "claimed"

    def guard(self, command):
        actor = command.user_uid
        lock_key = self.lock_key(actor)
        lock = self.work.get(actor, lock_key)
        if (
            not lock
            or lock["data"]["run"] != str(command.run_uid)
            or lock["data"]["until"] <= self.clock()
        ):
            raise AdmissionDenied("This worker no longer holds the mailbox lease")
        return lock

    def finish(self, command, deferred=False):
        lock = self.guard(command)
        actor = command.user_uid
        row = self.work.get(actor, self.key(command))
        if row["status"] != "running" or row["data"]["run"] != str(command.run_uid):
            raise AdmissionDenied("The dispatch belongs to another worker")
        self.work.store.write(
            self.work.update_row(
                row, "deferred" if deferred else "completed", {**row["data"], "until": 0}
            ),
            self.work.update_row(lock, "owner_lease", {**lock["data"], "until": 0}),
        )


def validate_boundary(through, now=None):
    if through != daily_boundary(through) or through > daily_boundary(
        int(time()) if now is None else now
    ):
        raise ValueError("Expected a completed daily UTC workflow boundary")
