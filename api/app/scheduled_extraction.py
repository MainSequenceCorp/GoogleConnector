"""Private platform Job endpoints on the Google Workspace release."""

import logging
from time import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from mainsequence.client import Job, JobRun, ResourceRelease, User
from mainsequence.code_repository_context import require_code_repository_branch_context
from src.connector_base import worker_run_receipt
from src.mail_dispatch import (
    Dispatches,
    LaunchReceipt,
    StageApproval,
    WorkerVisit,
    validate_boundary,
)
from src.mail_owner_worker import OwnerWork
from src.mail_schedule import (
    JOB_NAME,
    JOB_PATH,
    ROOT,
    WORKER_NAME,
    WORKER_PATH,
    BatchRequest,
    BatchResult,
    daily_boundary,
    daily_cron,
)
from src.mail_subscription import SubscriptionUnavailable
from src.oauth_store import LifecycleConflict, OAuthStore


def extraction_job(worker=False):
    name, path = (WORKER_NAME, WORKER_PATH) if worker else (JOB_NAME, JOB_PATH)
    try:
        context = require_code_repository_branch_context(name)
        if not context.is_authenticated_runtime:
            caller = User.get_authenticated_user_details()
            releases = ResourceRelease.filter(release_kind="fastapi", timeout=10)
            if (
                not caller.uid
                or caller.is_active is False
                or not any(
                    release.workload_user_uid == caller.uid
                    and release.code_repository_branch_uid == context.code_repository_branch_uid
                    for release in releases
                )
            ):
                raise ValueError("The caller does not own this GoogleConnector API")
        jobs = Job.filter(name=name, timeout=10)
        matches = [
            job
            for job in jobs
            if job.code_repository_branch_uid == context.code_repository_branch_uid
            and job.organization_environment_uid == context.organization_environment_uid
            and job.execution_path == path
            and job.scheduled_command_args == ([] if worker else ["--extract"])
            and job.workload_user_uid
            and job.image_status == "ready"
            and (
                not job.task_schedule
                if worker
                else getattr(getattr(job.task_schedule, "schedule", None), "expression", None)
                == daily_cron()[0]
            )
        ]
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Could not resolve the email extraction Job (%s)", type(exc).__name__
        )
        raise HTTPException(
            503, "Automatic email extraction is unavailable in this Environment"
        ) from None
    if len(matches) != 1:
        raise HTTPException(503, "Automatic email extraction is unavailable in this Environment")
    return matches[0]


def check_identity(request, job):
    if User.get_requester() is not None:
        raise HTTPException(403, "The email extraction Job workload is required")
    scope = getattr(request.state, "organization_environment_uid", None)
    release_uid = getattr(request.state, "resource_release_uid", None)
    if (
        str(scope) != str(job.organization_environment_uid)
        or not release_uid
        or str(User.get_logged_user().uid) != str(job.workload_user_uid)
    ):
        raise HTTPException(403, "The email extraction Job workload is required")
    release = ResourceRelease.get(pk=str(release_uid), timeout=10)
    if (
        release.code_repository_branch_uid != job.code_repository_branch_uid
        or release.release_kind != "fastapi"
    ):
        raise HTTPException(403, "The email extraction Job belongs to another release")
    return UUID(str(scope))


def job_identity(request: Request):
    return check_identity(request, extraction_job())


def worker_identity(request: Request):
    job = extraction_job(worker=True)
    check_identity(request, job)
    return job


def require_jobs():
    extraction_job()
    extraction_job(worker=True)


def scheduled_routes(importer, authorize=job_identity):
    router = APIRouter(prefix=ROOT, include_in_schema=False)

    def storage_readiness(scope):
        # Schema discovery only; it works before the first mailbox or model is configured.
        if importer and importer.binding.environment_uid != scope:
            raise HTTPException(403, "Google mail enrollment belongs to another Environment")
        if not OAuthStore.verified_data_source(local_source=None):
            raise HTTPException(503, "Google mail storage is unavailable")
        return {"ready": True}

    @router.get("/readiness/")
    def readiness(scope: UUID = Depends(authorize), job_run_uid: UUID | None = None):
        ready = storage_readiness(scope)
        return worker_run_receipt(extraction_job(), job_run_uid) if job_run_uid else ready

    def scoped(scope, through):
        try:
            validate_boundary(through)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if importer and str(importer.binding.environment_uid) != str(scope):
            raise HTTPException(403, "Mailbox Environment mismatch")

    @router.post("/owners/")
    def owners(command: BatchRequest, scope: UUID = Depends(authorize)):
        scoped(scope, command.through)
        return {
            "owners": importer.store.due_owners(command.through, command.after) if importer else []
        }

    @router.post("/reserve/")
    def reserve(command: LaunchReceipt, scope: UUID = Depends(authorize)):
        scoped(scope, command.through)
        if not importer:
            return {"reserved": False}
        dispatch = Dispatches(importer)
        previous = dispatch.work.get(command.user_uid, dispatch.key(command))
        return {
            "reserved": dispatch.reserve(command, command.attempt),
            "reconcile": previous is not None,
        }

    @router.post("/receipt/")
    def receipt(command: LaunchReceipt, scope: UUID = Depends(authorize)):
        scoped(scope, command.through)
        if importer:
            Dispatches(importer).receipt(command)
        return {"ok": True}

    def worker_service(command, job):
        scoped(job.organization_environment_uid, command.through)
        run = JobRun.get(pk=str(command.run_uid), timeout=10)
        if (
            not importer
            or str(run.uid) != str(command.run_uid)
            or str(run.job_uid) != str(job.uid)
            or run.status != "RUNNING"
            or run.code_repository_branch_uid != job.code_repository_branch_uid
            or run.organization_environment_uid != job.organization_environment_uid
            or run.command_args != command.arguments()
        ):
            raise HTTPException(403, "Worker run does not own this mailbox dispatch")
        return OwnerWork(importer)

    @router.get("/worker/readiness/")
    def worker_ready(job=Depends(worker_identity), job_run_uid: UUID | None = None):
        ready = storage_readiness(UUID(str(job.organization_environment_uid)))
        return worker_run_receipt(job, job_run_uid) if job_run_uid else ready

    @router.post("/worker/visit/")
    def visit(command: WorkerVisit, job=Depends(worker_identity)):
        try:
            return worker_service(command, job).visit(command)
        except SubscriptionUnavailable as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/worker/authorize-stage/")
    def authorize_stage(command: StageApproval, job=Depends(worker_identity)):
        try:
            worker_service(command, job).authorize_stage(command)
        except SubscriptionUnavailable as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @router.post("/worker/finish/")
    def finish(command: WorkerVisit, deferred: bool, job=Depends(worker_identity)):
        worker_service(command, job).dispatches.finish(command, deferred)
        return {"ok": True}

    return router
