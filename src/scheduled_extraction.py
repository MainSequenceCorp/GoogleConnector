"""One bounded visit to the enrolled mailboxes that are due at a UTC boundary."""

import asyncio
import logging
import sys
from contextlib import suppress
from uuid import UUID

from erp_mail_contracts.commands import WORKFLOW_CLASSES

from src.mail_schedule import DAY, BatchResult, daily_boundary, frequency_of
from src.mail_subscription import ModelStep, SubscriptionUnavailable
from src.oauth_store import LifecycleConflict
from src.pilot import AdmissionDenied

log = logging.getLogger(__name__)


def run_batch(importer, command, *, actor=None, prepare=None):
    now = int(importer.clock())
    through = command.through
    if through != daily_boundary(through) or through > daily_boundary(now):
        raise ValueError("Choose a completed daily UTC workflow boundary")
    page = importer.store.due_enrollments(through, command.after, actor=actor)
    if not page:
        return BatchResult()
    first = page[0]
    row_actor, uid = UUID(str(first["actor_uid"])), UUID(str(first["uid"]))
    if actor is not None and actor != row_actor:
        raise AdmissionDenied("Enrollment owner mismatch")
    actor = row_actor
    result = BatchResult(cursor=uid if len(page) > 1 else None)
    row = importer.store.get(actor, uid)
    if (
        not row
        or row["status"] != "enabled"
        or row["scheduled_at"] is None
        or row["scheduled_at"] > through
    ):
        return result
    data = row["data"]
    if data["binding"] not in WORKFLOW_CLASSES:
        try:
            importer.store.save(row, "disabled", data)
        except LifecycleConflict:
            pass
        return result
    if frequency_of(data) == "off":
        # Remove a legacy weekly checkpoint from the due index on first visit.
        try:
            importer.store.save(row, "enabled", data)
        except LifecycleConflict:
            pass
        return result
    if data.get("lease_until", 0) > now:
        result.deferred = 1
        return result
    try:
        service = importer.for_binding(data["binding"]).for_stream(data["stream"], actor)
        if service.enrollment_id(actor) != uid:
            raise AdmissionDenied("Enrollment identity changed")
        if service.job_settings is not None and service.needs_model_consent(data):
            importer.store.save(row, "enabled", {**data, "awaiting_model": True})
            return result
        if not service.processor:
            raise RuntimeError("Email extraction model is unavailable")
        if prepare:
            prepare(service, uid)
        outcome = service.run_page(actor, through=through)
        if outcome is None:
            return result
        result.deferred = outcome["deferred"]
        result.completed = int(not outcome["more"] and not result.deferred)
        updated = importer.store.get(actor, uid)
        result.again = bool(
            updated
            and updated["status"] == "enabled"
            and updated["scheduled_at"] is not None
            and updated["scheduled_at"] <= through
        )
    except (ModelStep, SubscriptionUnavailable):
        raise
    except LifecycleConflict:
        result.deferred = 1
    except Exception as exc:
        # A single provider or permission failure must not hide the other due mailboxes.
        log.warning("Scheduled email extraction deferred (%s)", type(exc).__name__)
        result.deferred = 1
        current = importer.store.get(actor, uid)
        if (
            current
            and current["status"] == "enabled"
            and current["data"].get("scope") == data.get("scope")
            and current["data"].get("schedule_revision") == data.get("schedule_revision")
            and current["data"].get("lease_until", 0) <= now
            and current["scheduled_at"] is not None
            and current["scheduled_at"] <= through
        ):
            try:
                importer.store.save(
                    current,
                    "enabled",
                    {**current["data"], "schedule_retry": daily_boundary(now) + DAY},
                )
            except LifecycleConflict:
                pass
    return result


async def watch_local(importer):
    while True:
        boundary = daily_boundary(int(importer.clock()))
        try:
            due = await asyncio.to_thread(importer.store.due_enrollments, boundary, limit=1)
            if due:
                child = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "jobs.import_mail", "--local"
                )
                try:
                    if await child.wait():
                        log.warning("Local extraction Job deferred work")
                finally:
                    if child.returncode is None:
                        with suppress(ProcessLookupError):
                            child.terminate()
                        await child.wait()
        except Exception as exc:
            log.warning("Local extraction Job interrupted (%s)", type(exc).__name__)
        await asyncio.sleep(max(0, boundary + DAY - importer.clock()))
