"""The connector owns Gmail and ERP access. The worker owns provider execution."""

from erp_mail_contracts.commands import WORKFLOW_CLASSES

from src.mail_dispatch import Dispatches, StageApproval
from src.mail_schedule import BatchResult, frequency_of
from src.mail_subscription import (
    BoundSubscription,
    ModelStep,
    ModelTask,
    Subscription,
    SubscriptionInference,
    SubscriptionUnavailable,
)
from src.scheduled_extraction import run_batch


class OwnerWork:
    def __init__(self, importer):
        self.importer = importer
        self.dispatches = Dispatches(importer)

    def authorize_stage(self, approval):
        self.dispatches.guard(approval)
        owner = approval.user_uid
        row = self.importer.store.get(owner, approval.enrollment_uid)
        if not row or row["status"] != "enabled":
            raise SubscriptionUnavailable("This mailbox stream is disabled")
        data = row["data"]
        service = self.importer.for_binding(data["binding"]).for_stream(data["stream"], owner)
        if (
            service.enrollment_id(owner) != approval.enrollment_uid
            or service.model_profile_uid != str(approval.selection_uid)
            or frequency_of(data) != "daily"
            or data["scope"] != approval.scope
            or data.get("schedule_revision") != approval.schedule_revision
        ):
            raise SubscriptionUnavailable("This mailbox enrollment changed")
        service.context(owner)

    def has_approved_work(self, command, choice):
        actor = command.user_uid
        after = None
        while True:
            page = self.importer.store.due_enrollments(
                command.through, after, actor=actor, limit=50
            )
            if not page:
                return False
            for entry in page:
                after = entry["uid"]
                row = self.importer.store.get(actor, after)
                if not row or row["status"] != "enabled":
                    continue
                data = row["data"]
                if data["binding"] not in WORKFLOW_CLASSES:
                    self.importer.store.save(row, "disabled", data)
                elif frequency_of(data) == "off":
                    self.importer.store.save(row, "enabled", data)
                elif (
                    not choice or data["scope"][4] != str(choice.uid) or data.get("awaiting_model")
                ):
                    self.importer.store.save(row, "enabled", {**data, "awaiting_model": True})
                else:
                    return True

    def visit(self, command):
        claim = self.dispatches.claim(command)
        if claim != "claimed":
            return {"state": claim}
        owner = command.user_uid
        _, choice = self.importer.job_settings.current(owner)
        if command.selection_uid is None:
            lock = self.dispatches.guard(command)
            with self.importer.store.hold_worker_lease(lock, self.importer.clock):
                if not self.has_approved_work(command, choice):
                    return {"state": "idle"}
        if choice is None:
            raise SubscriptionUnavailable("The approved subscription changed")
        if (
            choice.owner_uid != owner
            or choice.environment_uid != self.importer.binding.environment_uid
        ):
            raise SubscriptionUnavailable("Mailbox owner or Environment changed")
        if command.selection_uid is None:
            return {"state": "selection", "choice": choice.model_dump(mode="json")}
        if command.selection_uid != choice.uid:
            raise SubscriptionUnavailable("The mailbox owner's subscription changed")

        consumed = set()

        def prepare(service, enrollment):
            if service.model_profile_uid != str(choice.uid):
                raise SubscriptionUnavailable("Enrollment subscription changed")
            scope = service.enrollment_id(owner)

            def complete(task):
                self.dispatches.guard(command)
                if task.key not in command.answers:
                    row, _ = service.context(owner)
                    approval = StageApproval(
                        **command.model_dump(exclude={"answers"}),
                        enrollment_uid=enrollment,
                        scope=row["data"]["scope"],
                        schedule_revision=row["data"].get("schedule_revision"),
                    )
                    raise ModelStep(task, approval)
                consumed.add(task.key)
                return command.answers[task.key]

            service.verify_subscription = (
                None  # Worker completed preflight before the page request.
            )
            service.dispatch_guard = lambda: self.dispatches.guard(command)
            service.inference = SubscriptionInference(complete, scope)

        try:
            lock = self.dispatches.guard(command)
            with self.importer.store.hold_worker_lease(lock, self.importer.clock):
                page = run_batch(self.importer, command, actor=owner, prepare=prepare)
        except ModelStep as step:
            return {
                "state": "model",
                "consumed": sorted(consumed),
                "task": step.task.model_dump(by_alias=True),
                "approval": step.approval.model_dump(mode="json"),
            }
        return {"state": "page", "page": page.model_dump(mode="json")}


def process_owner(command, visit, finish, authorize_stage, bind=BoundSubscription):
    """Drive one owner's stream pages and send both DSPy stages on that owner's grant."""
    first = visit(command)
    if first["state"] == "inactive":
        return
    if first["state"] == "idle":
        finish(command, False)
        return
    deferred = True
    try:
        if first["state"] != "selection":
            raise SubscriptionUnavailable("Choose a subscription for this mailbox.")
        choice = Subscription.model_validate(first["choice"])
        if choice.owner_uid != command.user_uid:
            raise SubscriptionUnavailable("Mailbox and model credential owners differ")
        bound = bind(choice, f"{command.user_uid}/{command.through}")
        command = command.model_copy(update={"selection_uid": choice.uid})
        again = True
        failures = 0
        while again:
            again = False
            command.after = None
            while True:
                bound.verify()
                result = visit(command)
                if result["state"] == "model":
                    task = ModelTask.model_validate(result["task"])
                    if task.key in command.answers:
                        raise RuntimeError("The connector repeated an answered model request")
                    # Drop answers whose messages have already been checkpointed.
                    command.answers = {key: command.answers[key] for key in result["consumed"]}
                    approval = StageApproval.model_validate(result["approval"])
                    if (
                        approval.user_uid,
                        approval.run_uid,
                        approval.through,
                        approval.selection_uid,
                    ) != (command.user_uid, command.run_uid, command.through, choice.uid):
                        raise SubscriptionUnavailable(
                            "The model request belongs to another dispatch"
                        )
                    command.answers[task.key] = bound.complete(
                        task, lambda: authorize_stage(approval)
                    )
                    continue
                if result["state"] == "inactive":
                    raise SubscriptionUnavailable("This worker lost its mailbox dispatch")
                page = BatchResult.model_validate(result["page"])
                failures += page.deferred
                again |= page.again
                command.answers.clear()
                if page.cursor is None:
                    break
                if command.after is not None and page.cursor <= command.after:
                    raise RuntimeError("Mailbox cursor did not advance")
                command.after = page.cursor
        deferred = bool(failures)
        if deferred:
            raise RuntimeError("Mailbox work was deferred. Its checkpoints were retained.")
    finally:
        finish(command, deferred)
