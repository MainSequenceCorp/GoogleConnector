"""Process the approved streams of exactly one mailbox owner."""

import argparse
from time import sleep
from uuid import UUID

from erp_connector_base.registration import require_job_context

from jobs.import_mail import connector_release, request
from src.mail_dispatch import WorkerVisit, validate_boundary
from src.mail_owner_worker import OwnerWork, process_owner
from src.mail_schedule import WORKER_NAME


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-uid", type=UUID)
    parser.add_argument("--through", type=int)
    parser.add_argument("--local-run", type=UUID)
    args = parser.parse_args(argv)
    if (args.user_uid is None) != (args.through is None) or (
        args.local_run and args.user_uid is None
    ):
        parser.error("Specify both --user-uid and --through")
    if args.local_run:
        from src.runtime import services

        _, _, workspace = services(local=True)
        local = OwnerWork(workspace.mail_import)
        authorize_stage = local.authorize_stage
        visit, finish, run = local.visit, local.dispatches.finish, args.local_run
    else:
        _, run = require_job_context(WORKER_NAME)
        release = connector_release(WORKER_NAME)
        if args.user_uid is None:
            if request(release, "worker/readiness/") != {"ready": True}:
                raise RuntimeError("GoogleConnector could not verify worker readiness")
            return

        def visit(command):
            return request(release, "worker/visit/", command)

        def authorize_stage(command):
            request(release, "worker/authorize-stage/", command)

        def finish(command, deferred):
            request(
                release,
                "worker/finish/?deferred=" + str(deferred).lower(),
                command.model_copy(update={"answers": {}}),
            )

    validate_boundary(args.through)

    def claimed_visit(command):
        for _ in range(120):
            result = visit(command)
            if result["state"] not in {"awaiting_receipt", "busy"}:
                return result
            sleep(5)
        raise RuntimeError("Worker launch has no confirmed receipt")

    process_owner(
        WorkerVisit(user_uid=args.user_uid, through=args.through, run_uid=run),
        claimed_visit,
        finish,
        authorize_stage,
    )


if __name__ == "__main__":
    main()
