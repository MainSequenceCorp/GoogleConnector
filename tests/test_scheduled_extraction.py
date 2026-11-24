import asyncio
import os
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import HTTPException, Request
from sqlalchemy import delete

from api.app.scheduled_extraction import extraction_job, job_identity
from jobs.import_mail import main
from src.capabilities import GMAIL_SCOPE
from src.mail_import import MailImport
from src.mail_schedule import DAY, JOB_NAME, JOB_PATH, ROOT, daily_boundary
from src.mail_work import WorkStore, table
from src.oauth_store import LifecycleConflict, OAuthStore
from src.pilot import Binding, Grant
from src.runtime import configure_local_keyring, verified_local_source
from src.scheduled_extraction import run_batch, watch_local
from tests.mail_pages import extract_due


def stamp(day):
    return int(datetime(2026, 11, day, tzinfo=UTC).timestamp())


class JobBoundary(TestCase):
    def test_local_launcher_uses_a_child_only_when_mail_is_due(self):
        importer = Mock()
        importer.clock.return_value = stamp(23) + 37
        importer.store.due_enrollments.side_effect = [[], [{"uid": uuid4()}]]
        child = SimpleNamespace(wait=AsyncMock(return_value=0), returncode=0)
        with (
            patch(
                "src.scheduled_extraction.asyncio.sleep",
                new=AsyncMock(side_effect=[None, asyncio.CancelledError()]),
            ) as sleep,
            patch(
                "src.scheduled_extraction.asyncio.to_thread",
                new=AsyncMock(side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs)),
            ),
            patch(
                "src.scheduled_extraction.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=child),
            ) as spawn,
            self.assertRaises(asyncio.CancelledError),
        ):
            asyncio.run(watch_local(importer))
        sleep.assert_called_with(DAY - 37)
        spawn.assert_awaited_once_with(sys.executable, "-m", "jobs.import_mail", "--local")
        importer.store.due_enrollments.assert_called_with(stamp(23), limit=1)

    def test_deployment_checks_readiness_and_only_scheduled_args_extract(self):
        release = Mock()
        response = release.request.return_value
        response.json.return_value = {"ready": True}
        with patch("jobs.import_mail.connector_release", return_value=release):
            main([])
            self.assertEqual(release.request.call_args.args, ("GET", ROOT + "/readiness/"))
            release.request.reset_mock()
            response.json.return_value = {"owners": []}
            with patch("jobs.import_mail.worker_job"):
                main(["--extract"])
            self.assertEqual(release.request.call_args.args, ("POST", ROOT + "/owners/"))
            payload = release.request.call_args.kwargs["json"]
            self.assertEqual(set(payload), {"through", "after"})
            self.assertEqual(payload["through"], daily_boundary(payload["through"]))
            self.assertIsNone(payload["after"])

    def test_worker_readiness_opens_no_mailbox(self):
        from jobs.import_owner import main as worker_main

        with (
            patch("jobs.import_owner.require_job_context", return_value=(None, str(uuid4()))),
            patch("jobs.import_owner.connector_release") as release,
            patch("jobs.import_owner.request", return_value={"ready": True}) as rpc,
            patch("jobs.import_owner.process_owner") as process,
        ):
            worker_main([])
            rpc.assert_called_once_with(release.return_value, "worker/readiness/")
            process.assert_not_called()

    def test_only_worker_job_run_with_matching_owner_arguments_may_read(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.app.scheduled_extraction import scheduled_routes, worker_identity
        from src.mail_dispatch import WorkerVisit

        scope, branch, owner = uuid4(), uuid4(), uuid4()
        job = SimpleNamespace(
            uid=uuid4(), organization_environment_uid=scope, code_repository_branch_uid=branch
        )
        command = WorkerVisit(user_uid=owner, through=0, run_uid=uuid4())
        run = SimpleNamespace(
            uid=command.run_uid,
            job_uid=job.uid,
            status="RUNNING",
            command_args=command.arguments(),
            organization_environment_uid=scope,
            code_repository_branch_uid=branch,
        )
        importer = Mock()
        importer.binding.environment_uid = scope
        app = FastAPI()
        app.include_router(scheduled_routes(importer))
        app.dependency_overrides[worker_identity] = lambda: job
        with (
            TestClient(app) as client,
            patch("api.app.scheduled_extraction.JobRun.get", return_value=run),
            patch("api.app.scheduled_extraction.OwnerWork") as work,
        ):
            work.return_value.visit.return_value = {"state": "inactive"}
            post = lambda c: client.post(ROOT + "/worker/visit/", json=c.model_dump(mode="json"))
            self.assertEqual(post(command).status_code, 200)
            self.assertEqual(
                post(command.model_copy(update={"user_uid": uuid4()})).status_code, 403
            )
            for field, value in [
                ("status", "SUCCEEDED"),
                ("job_uid", uuid4()),
                ("organization_environment_uid", uuid4()),
            ]:
                with patch.object(run, field, value):
                    self.assertEqual(post(command).status_code, 403)
            work.return_value.visit.assert_called_once()

    def test_one_launch_failure_does_not_cancel_other_owners(self):
        from jobs.import_mail import dispatch_due

        owners = sorted([uuid4(), uuid4()])
        outcomes = {}

        def launch(cmd, retry):
            if cmd.user_uid == owners[0]:
                raise TimeoutError()
            return uuid4()

        def receipt(cmd):
            outcomes[cmd.user_uid] = cmd.run_uid

        with self.assertRaisesRegex(RuntimeError, "1 mailbox"):
            dispatch_due(
                0,
                lambda c: [] if c.after else owners,
                lambda c: {"reserved": True},
                launch,
                receipt,
            )
        self.assertIsNone(outcomes[owners[0]])
        self.assertIsNotNone(outcomes[owners[1]])

    def test_only_direct_workload_of_the_same_scheduled_job_is_admitted(self):
        scope, branch, workload, release_uid = (str(uuid4()) for _ in range(4))
        ctx = SimpleNamespace(
            code_repository_branch_uid=branch,
            organization_environment_uid=scope,
            is_authenticated_runtime=True,
        )
        job = SimpleNamespace(
            code_repository_branch_uid=branch,
            organization_environment_uid=scope,
            execution_path=JOB_PATH,
            scheduled_command_args=["--extract"],
            image_status="ready",
            workload_user_uid=workload,
            task_schedule=SimpleNamespace(schedule=SimpleNamespace(expression="0 0 * * *")),
        )
        request = Request(
            {
                "type": "http",
                "state": {
                    "organization_environment_uid": scope,
                    "resource_release_uid": release_uid,
                },
            }
        )
        release = SimpleNamespace(release_kind="fastapi", code_repository_branch_uid=branch)
        with (
            patch(
                "api.app.scheduled_extraction.require_code_repository_branch_context",
                return_value=ctx,
            ),
            patch("api.app.scheduled_extraction.Job.filter", return_value=[job]) as jobs,
            patch("api.app.scheduled_extraction.ResourceRelease.get", return_value=release),
            patch(
                "api.app.scheduled_extraction.User.get_requester", return_value=None
            ) as requester,
            patch(
                "api.app.scheduled_extraction.User.get_logged_user",
                return_value=SimpleNamespace(uid=workload),
            ) as caller,
        ):
            self.assertEqual(str(job_identity(request)), scope)
            jobs.assert_called_with(name=JOB_NAME, timeout=10)
            requester.return_value = SimpleNamespace(uid=str(uuid4()))
            with self.assertRaises(HTTPException):
                job_identity(request)
            requester.return_value = None
            caller.return_value = SimpleNamespace(uid=str(uuid4()))
            with self.assertRaises(HTTPException):
                job_identity(request)
            caller.return_value = SimpleNamespace(uid=workload)
            with (
                patch.object(release, "code_repository_branch_uid", str(uuid4())),
                self.assertRaises(HTTPException),
            ):
                job_identity(request)
            with (
                patch.object(job, "execution_path", "jobs/register_connector.py"),
                self.assertRaises(HTTPException),
            ):
                extraction_job()
            with patch.object(job, "scheduled_command_args", []), self.assertRaises(HTTPException):
                extraction_job()
            with (
                patch.object(ctx, "is_authenticated_runtime", False),
                patch(
                    "api.app.scheduled_extraction.User.get_authenticated_user_details",
                    return_value=SimpleNamespace(uid=workload, is_active=True),
                ),
                patch("api.app.scheduled_extraction.ResourceRelease.filter", return_value=[]),
                self.assertRaises(HTTPException),
            ):
                extraction_job()


@skipUnless(
    os.environ.get("ERP_USER_PREFERENCES_DATA_SOURCE_UID"), "Requires verified development SQLite"
)
class DueEnrollments(TestCase):
    def setUp(self):
        scope, installation = verified_local_source(), uuid4()
        configure_local_keyring(os.urandom(32))
        store = OAuthStore(scope, installation, local_source=scope)
        self.addCleanup(store.write, delete(table).filter_by(**store.attributes()))
        self.now = stamp(22) + 3600
        binding = Binding("test", scope, installation, uuid4(), uuid4(), "test")
        self.lifecycle = Mock()
        self.lifecycle.peers.may_use.return_value = 1
        self.lifecycle.active_grant.return_value = Grant(
            uuid4(), "fixture", 1, frozenset({GMAIL_SCOPE}), display_email="owner@example.org"
        )
        self.mailbox = Mock()
        self.mailbox.subjects.return_value = ([], None)
        self.service = MailImport(
            binding,
            self.lifecycle,
            self.mailbox,
            Mock(),
            WorkStore(store),
            "fixture",
            clock=lambda: self.now,
        )
        self.actor = uuid4()

    def tick(self):
        return extract_due(
            lambda command: run_batch(self.service, command), daily_boundary(self.now)
        )

    def test_retired_enrollment_leaves_due_index_before_any_gmail_or_model_access(self):
        for module in ("base", "people", "projects"):
            for stream in ("inbox", "sent"):
                uid = uuid4()
                self.service.store.create(
                    self.actor,
                    uid,
                    uid,
                    "enabled",
                    {
                        "binding": f"google-workspace.{module}.mail-import",
                        "stream": stream,
                        "frequency": "daily",
                        "next_due": stamp(21),
                    },
                )
                self.assertEqual(self.tick(), 0)
                row = self.service.store.get(self.actor, uid)
                self.assertEqual(row["status"], "disabled")
                self.assertIsNone(row["scheduled_at"])
        self.assertFalse(self.mailbox.mock_calls)
        self.assertFalse(self.service.inference.mock_calls)

    def test_daily_streams_share_paging_while_manual_is_off(self):
        daily = self.service
        sent = daily.for_stream("sent")
        other = uuid4()
        current = daily.setup(self.actor, stamp(20), False, True)
        sent.setup(self.actor, stamp(21), False, True)
        daily.setup(other, stamp(20), False, True, "off")
        self.assertEqual(self.tick(), 0)
        self.mailbox.subjects.assert_not_called()
        self.now = stamp(23) + 3600
        self.mailbox.subjects.side_effect = [([], "page2"), ([], None), ([], None)]
        self.assertEqual(self.tick(), 0)
        calls = [c.args for c in self.mailbox.subjects.call_args_list]
        self.assertEqual({c[1] for c in calls}, {"inbox", "sent"})
        self.assertNotEqual(calls[0][1], calls[1][1])
        self.assertEqual(calls[-1][4], "page2")
        self.assertTrue(all(c[3] == stamp(23) for c in calls))
        self.mailbox.subjects.side_effect = None
        daily.run_page(other)
        self.assertEqual(self.mailbox.subjects.call_args.args[3], self.now)
        self.lifecycle.active_grant.return_value = None
        self.assertIsNone(
            daily.change_schedule(self.actor, "off", current["schedule_revision"])["next_run_at"]
        )
        with self.assertRaises(LifecycleConflict):
            daily.change_schedule(self.actor, "off", current["schedule_revision"])

    def test_workflow_time_sets_the_cutoff_and_legacy_weekly_waits_for_opt_in(self):
        current = self.service.setup(self.actor, stamp(21), False, True)
        row = self.service.store.get(self.actor, self.service.enrollment_id(self.actor))
        # This row was written before daily-only configuration.
        self.service.store.save(row, "enabled", {**row["data"], "frequency": "weekly"})
        self.now = stamp(25) + 3600
        self.assertEqual(self.service.status(self.actor)["frequency"], "off")
        self.assertEqual(self.tick(), 0)
        self.mailbox.subjects.assert_not_called()
        with patch("src.mail_schedule.daily_cron", return_value=("30 7 * * *", 27000)):
            changed = self.service.change_schedule(
                self.actor, "daily", current["schedule_revision"]
            )
            self.assertEqual(changed["next_run_at"], "2026-11-25T07:30:00+00:00")
            self.assertEqual(self.tick(), 0)
            self.now = stamp(25) + 27000
            self.assertEqual(self.tick(), 0)
            self.assertEqual(self.mailbox.subjects.call_args.args[2:4], (stamp(21), self.now))

    def test_daily_boundary_job_resumes_manual_page_after_its_window_has_elapsed(self):
        self.service.setup(self.actor, stamp(21), False, True)
        self.now = stamp(23) + 7200
        manual_end = self.now
        self.mailbox.subjects.side_effect = [([], "page2"), ([], None), ([], None)]
        self.service.run_page(self.actor)
        self.assertEqual(
            self.service.status(self.actor)["next_run_at"], "2026-11-24T00:00:00+00:00"
        )
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.mailbox.subjects.call_count, 1)
        self.now = stamp(24) + 60
        self.assertEqual(self.tick(), 0)
        windows = [c.args[2:5] for c in self.mailbox.subjects.call_args_list]
        self.assertEqual(
            windows,
            [
                (stamp(21), manual_end, None),
                (stamp(21), manual_end, "page2"),
                (manual_end, stamp(24), None),
            ],
        )

    def test_existing_enrollment_adopts_daily_without_widening_its_start(self):
        self.service.setup(self.actor, stamp(21), False, True)
        row = self.service.store.get(self.actor, self.service.enrollment_id(self.actor))
        legacy = {
            k: v
            for k, v in row["data"].items()
            if k not in ("frequency", "next_due", "schedule_revision")
        }
        self.service.store.save(row, "enabled", legacy)
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.mailbox.subjects.call_count, 1)
        self.assertEqual(self.mailbox.subjects.call_args.args[2:4], (stamp(21), stamp(22)))
        self.assertEqual(
            self.service.status(self.actor)["next_run_at"], "2026-11-23T00:00:00+00:00"
        )

    def test_failed_window_survives_and_other_stream_completes(self):
        self.service.setup(self.actor, stamp(22), False, True)
        self.service.for_stream("sent").setup(self.actor, stamp(22), False, True)
        periods = []

        def fail_inbox(token, stream, start, end, cursor, check):
            periods.append((stream, start, end))
            if stream == "inbox":
                raise RuntimeError("synthetic interruption")
            return [], None

        self.mailbox.subjects.side_effect = fail_inbox
        self.now = stamp(23) + 60
        self.assertEqual(self.tick(), 1)
        self.assertEqual(len(periods), 2)
        self.assertEqual(self.tick(), 0)
        self.assertEqual(len(periods), 2)
        self.mailbox.subjects.side_effect = None
        self.now += DAY
        self.assertEqual(self.tick(), 0)
        ranges = [c.args[1:4] for c in self.mailbox.subjects.call_args_list]
        self.assertEqual(ranges.count(("inbox", stamp(22), stamp(23))), 2)
        self.assertIn(("inbox", stamp(23), stamp(24)), ranges)
        self.assertEqual(
            self.service.status(self.actor)["next_run_at"], "2026-11-25T00:00:00+00:00"
        )
