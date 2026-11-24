"""Launch one independent extraction JobRun per due mailbox owner."""

import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from time import time
from uuid import UUID, uuid4

from erp_connector_base.registration import require_job_context

from mainsequence.client import Job, JobRun, ResourceRelease
from src.mail_dispatch import Dispatches, LaunchReceipt, OwnerWindow
from src.mail_schedule import JOB_NAME, ROOT, WORKER_NAME, WORKER_PATH, BatchRequest, daily_boundary


def connector_release(name=JOB_NAME):
    context, _ = require_job_context(name)
    releases = [
        release
        for release in ResourceRelease.filter(release_kind="fastapi", timeout=12)
        if release.code_repository_branch_uid == context.code_repository_branch_uid
        and release.release_kind == "fastapi"
    ]
    if len(releases) != 1:
        raise RuntimeError("Expected one GoogleConnector API on this Job branch and Environment")
    return releases[0]


def request(release, path, command=None):
    response = release.request(
        "POST" if command else "GET",
        ROOT + "/" + path,
        **({"json": command.model_dump(mode="json")} if command else {}),
        timeout=450,
        ready_timeout=60,
        idempotent=False,
        allow_redirects=False,
    )
    response.raise_for_status()
    return response.json()


def worker_job():
    context, _ = require_job_context(JOB_NAME)
    jobs = [
        job
        for job in Job.filter(name=WORKER_NAME, timeout=15)
        if job.execution_path == WORKER_PATH
        and not job.task_schedule
        and job.workload_user_uid
        and job.image_status == "ready"
        and job.code_repository_branch_uid == context.code_repository_branch_uid
        and job.organization_environment_uid == context.organization_environment_uid
    ]
    if len(jobs) != 1:
        raise RuntimeError("Expected the mailbox worker Job on the orchestrator branch")
    return jobs[0]


def reconcile(job, window):
    matched = None
    for run in JobRun.iter_filter(job__uid=str(job.uid), timeout=20):
        if (
            run.command_args != window.arguments()
            or run.status not in {"PENDING", "RUNNING"}
            or run.organization_environment_uid != job.organization_environment_uid
            or run.code_repository_branch_uid != job.code_repository_branch_uid
        ):
            continue
        if matched is not None:
            raise RuntimeError("Several active worker runs match the unconfirmed dispatch")
        matched = UUID(str(run.uid))
    return matched


def dispatch_due(through, owners, reserve, launch, receipt):
    def submit(owner):
        attempt = LaunchReceipt(user_uid=owner, through=through, attempt=uuid4())
        try:
            reservation = reserve(attempt)
            if not reservation["reserved"]:
                return True
            try:
                attempt.run_uid = launch(attempt, reservation.get("reconcile", False))
            finally:
                receipt(attempt)
            return True
        except Exception:
            return False  # Report aggregate failure after submitting the other owners.

    after = None
    failed = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        while True:
            page = [
                UUID(str(owner)) for owner in owners(BatchRequest(through=through, after=after))
            ]
            if not page:
                break
            if page != sorted(set(page)) or (after and page[0] <= after):
                raise RuntimeError("Due owner cursor did not advance")
            failed += sum(not accepted for accepted in pool.map(submit, page))
            after = page[-1]
    if failed:
        raise RuntimeError(f"Worker submission needs reconciliation for {failed} mailbox owners.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--extract", action="store_true")
    mode.add_argument("--local", action="store_true")
    args = parser.parse_args(argv)
    through = daily_boundary(int(time()))
    if args.local:
        from src.runtime import services

        _, _, workspace = services(local=True)
        store = Dispatches(workspace.mail_import)

        def launch(command, retry):
            run = uuid4()
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "jobs.import_owner",
                    "--local-run",
                    str(run),
                    *command.arguments(),
                ]
            )
            return run

        return dispatch_due(
            through,
            lambda c: store.work.due_owners(c.through, c.after),
            lambda c: {"reserved": store.reserve(c, c.attempt)},
            launch,
            store.receipt,
        )
    release = connector_release()
    if not args.extract:
        if request(release, "readiness/") != {"ready": True}:
            raise RuntimeError("GoogleConnector could not verify orchestrator readiness")
        return
    job = worker_job()

    def launch(command, retry):
        existing = reconcile(job, command) if retry else None
        if existing:
            return existing
        try:
            return UUID(
                str(job.run_job(command_args=command.arguments(), timeout=30)["job_run_uid"])
            )
        except Exception:
            existing = reconcile(job, command)
            if existing:
                return existing
            raise

    dispatch_due(
        through,
        lambda c: request(release, "owners/", c)["owners"],
        lambda c: request(release, "reserve/", c),
        launch,
        lambda c: request(release, "receipt/", c),
    )


if __name__ == "__main__":
    main()
