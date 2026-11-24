"""Two concurrent JobRuns, real local checkpoints, and isolated synthetic provider accounts."""

import base64
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Barrier
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import httpx
from erp_mail_contracts import FINANCE_MAIL
from sqlalchemy import delete

from jobs.import_mail import main as orchestrate
from jobs.import_owner import main as run_mailbox_job
from src.capabilities import GMAIL_SCOPE
from src.gmail import GoogleGmail
from src.mail_dispatch import LaunchReceipt, WorkerVisit
from src.mail_import import MailImport
from src.mail_owner_worker import OwnerWork
from src.mail_reader import ImportMailbox
from src.mail_schedule import DAY, daily_boundary
from src.mail_subscription import OwnerModelSettings, ProviderChoice, SubscriptionUnavailable
from src.mail_work import WorkStore, table
from src.oauth_store import OAuthStore
from src.pilot import Binding, Grant
from src.runtime import configure_local_keyring, verified_local_source

active_owner = ContextVar("worker_owner")


@skipUnless(
    os.environ.get("ERP_USER_PREFERENCES_DATA_SOURCE_UID"), "Requires verified local SQLite"
)
class MailWorkers(TestCase):
    def setUp(self):
        self.scope, self.agent_uid = verified_local_source(), str(uuid4())
        configure_local_keyring(os.urandom(32))
        store = OAuthStore(self.scope, uuid4(), local_source=self.scope)
        self.addCleanup(store.write, delete(table).filter_by(**store.attributes()))
        self.owners = [uuid4(), uuid4()]
        self.now = daily_boundary(1795478400) + 10
        work = WorkStore(store)
        settings = OwnerModelSettings(work)
        self.credentials, self.grants = {}, {}
        rows = []
        for owner, name in zip(self.owners, ("ana", "ben"), strict=True):
            self.credentials[owner] = str(uuid4())
            self.grants[owner] = Grant(
                uuid4(), name, 1, frozenset({GMAIL_SCOPE}), display_email=name + "@example.org"
            )
            rows.append(
                {
                    "uid": self.credentials[owner],
                    "user_uid": str(owner),
                    "custom_id": name,
                    "organization_environment_uid": str(self.scope),
                    "authenticated": True,
                }
            )
        self.providers = [
            {
                "provider": "openai-codex",
                "enabled": True,
                "configured_credentials": rows,
                "models": [{"model": "example-model", "thinking_levels": ["medium"]}],
            }
        ]
        self.enterContext(patch("src.mail_subscription.catalog", return_value=self.providers))
        self.enterContext(patch.dict(os.environ, GOOGLE_MAIL_AGENT_UID=self.agent_uid))
        self.sessions, self.calls, self.reads = {}, [], []
        self.access = self.enterContext(
            patch(
                "src.mail_subscription.AgentSession.resolve_runtime_access",
                return_value=SimpleNamespace(
                    mode="token", runtime_interaction=SimpleNamespace(can_submit=True)
                ),
            )
        )
        agent = Mock(uid=self.agent_uid)
        agent.get_or_create_session.side_effect = self.session
        self.enterContext(patch("src.mail_subscription.Agent.get", return_value=agent))
        self.enterContext(
            patch("src.mail_subscription.AgentSession.send_a2a_message", side_effect=self.relay)
        )
        peers = Mock()
        peers.may_use.return_value = 2
        lifecycle = SimpleNamespace(
            peers=peers,
            active_grant=lambda b, a: self.grants[a],
            refresh=lambda a, g, s: "google-" + str(a),
        )
        binding = Binding("test", self.scope, store.installation_uid, uuid4(), uuid4(), "test")
        http = httpx.Client(transport=httpx.MockTransport(self.gmail))
        self.addCleanup(http.close)
        self.mail = MailImport(
            binding,
            lifecycle,
            ImportMailbox(GoogleGmail(http)),
            None,
            work,
            "",
            job_settings=settings,
            clock=lambda: self.now,
        )
        for owner in self.owners:
            settings.select(owner, settings.options(owner)[0].uid, 0)
            self.mail.for_binding(FINANCE_MAIL).for_stream("inbox", owner).setup(
                owner, self.now - DAY, False, True
            )
        self.now += DAY
        self.through = daily_boundary(self.now)
        self.worker = OwnerWork(self.mail)
        self.runs = {}
        self.corrupt = None
        self.revoke_after_classification = False
        self.runner = Mock()
        self.runner.run_job.side_effect = self.launch
        self.enterContext(patch("jobs.import_mail.worker_job", return_value=self.runner))
        self.enterContext(patch("jobs.import_mail.connector_release"))
        self.enterContext(patch("src.mail_dispatch.time", side_effect=lambda: self.now))
        self.enterContext(patch("jobs.import_mail.time", side_effect=lambda: self.now))
        self.enterContext(patch("jobs.import_mail.request", side_effect=self.orchestrator_request))
        self.enterContext(patch("jobs.import_owner.connector_release"))
        self.enterContext(
            patch(
                "jobs.import_owner.require_job_context",
                side_effect=lambda name: (None, str(self.runs[active_owner.get()])),
            )
        )
        self.enterContext(patch("jobs.import_owner.request", side_effect=self.worker_request))

    def session(
        self, *, handle_unique_id, custom_id, llm_provider, llm_model, llm_thinking, timeout
    ):
        owner = next(a for a in self.owners if self.grants[a].subject == custom_id)
        self.assertEqual(active_owner.get(), owner)
        credential = self.credentials[self.owners[1] if self.corrupt == owner else owner]
        return self.sessions.setdefault(
            handle_unique_id,
            SimpleNamespace(
                uid=handle_unique_id,
                agent_uid=self.agent_uid,
                organization_environment_uid=str(self.scope),
                custom_id=custom_id,
                llm_provider=llm_provider,
                llm_model=llm_model,
                llm_thinking=llm_thinking,
                model_provider_credential_uid=credential,
            ),
        )

    def relay(self, *, agent_session, message, message_id, timeout):
        owner = active_owner.get()
        prompt = json.loads(message)
        classifier = "decisions" in prompt["response_schema"]["properties"]
        user_input = prompt["messages"][-1]["content"]
        self.assertIn(str(owner), user_input)
        other = next(a for a in self.owners if a != owner)
        self.assertNotIn(str(other), user_input)
        self.assertEqual("PRIVATE BODY" in user_input, not classifier)
        self.calls.append(
            (
                owner,
                "classify" if classifier else "extract",
                agent_session.model_provider_credential_uid,
            )
        )
        if self.revoke_after_classification and classifier:
            self.providers[0]["configured_credentials"][0]["authenticated"] = False
        payload = (
            {"decisions": [{"id": 0, "decision": "inspect", "classes": ["finance.vendor_bill"]}]}
            if classifier
            else {"result": {"disposition": "ordinary", "events": []}}
        )
        return {"message": {"parts": [{"kind": "text", "text": json.dumps(payload)}]}}

    def gmail(self, request):
        owner = active_owner.get()
        self.assertEqual(request.headers["authorization"], "Bearer google-" + str(owner))
        path = request.url.path.rsplit("/", 1)[-1]
        form = request.url.params.get("format")
        self.reads.append((owner, form))
        if path == "messages":
            return httpx.Response(200, json={"messages": [{"id": "same-message-id"}]})
        headers = [{"name": "Subject", "value": "Invoice " + str(owner)}]
        if form == "full":
            headers.append({"name": "From", "value": "vendor@example.org"})
        return httpx.Response(
            200,
            json={
                "id": path,
                "threadId": path,
                "labelIds": ["INBOX"],
                "internalDate": str((self.through - 20) * 1000),
                "payload": {
                    "headers": headers,
                    "mimeType": "text/plain",
                    "body": {
                        "data": base64.urlsafe_b64encode(
                            ("PRIVATE BODY " + str(owner)).encode()
                        ).decode()
                    },
                },
            },
        )

    def launch(self, *, command_args, timeout):
        owner = UUID(command_args[1])
        self.assertNotIn(owner, self.runs)
        self.assertEqual(command_args, ["--user-uid", str(owner), "--through", str(self.through)])
        self.runs[owner] = uuid4()
        return {"job_run_uid": str(self.runs[owner])}

    def orchestrator_request(self, release, path, command):
        if path == "owners/":
            return {"owners": self.mail.store.due_owners(command.through, command.after)}
        if path == "reserve/":
            return {"reserved": self.worker.dispatches.reserve(command, command.attempt)}
        self.assertEqual(path, "receipt/")
        self.worker.dispatches.receipt(command)
        return {"ok": True}

    def worker_request(self, release, path, command):
        self.assertEqual(command.user_uid, active_owner.get())
        self.assertEqual(command.run_uid, self.runs[active_owner.get()])
        if path == "worker/visit/":
            return self.worker.visit(command)
        if path == "worker/authorize-stage/":
            self.worker.authorize_stage(command)
        else:
            self.assertTrue(path.startswith("worker/finish/?deferred="))
            self.worker.dispatches.finish(command, path.endswith("true"))
        return {"ok": True}

    def dispatch(self):
        orchestrate(["--extract"])

    def run_owner(self, owner):
        token = active_owner.set(owner)
        try:
            run_mailbox_job(["--user-uid", str(owner), "--through", str(self.through)])
        finally:
            active_owner.reset(token)

    def test_parallel_owner_jobs_charge_only_the_approved_subscription(self):
        self.dispatch()
        self.dispatch()  # A duplicate tick before either worker starts.
        self.assertEqual(set(self.runs), set(self.owners))
        self.assertEqual(len(set(self.runs.values())), 2)
        barrier = Barrier(2)

        def start(owner):
            barrier.wait(timeout=10)
            self.run_owner(owner)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(start, self.owners))
        for owner in self.owners:
            self.assertIn((owner, "full"), self.reads)
            self.assertEqual(
                [(stage, uid) for user, stage, uid in self.calls if user == owner],
                [("classify", self.credentials[owner]), ("extract", self.credentials[owner])],
            )
        self.assertEqual(self.mail.store.due_owners(self.through), [])
        self.run_owner(self.owners[0])
        self.assertEqual(len(self.calls), 4)

    def test_agent_use_is_checked_before_the_first_gmail_read(self):
        self.dispatch()
        self.access.return_value = SimpleNamespace(
            mode="unavailable",
            runtime_interaction=SimpleNamespace(
                can_submit=False, state="unavailable", retry_after_ms=None
            ),
        )
        with self.assertRaises(SubscriptionUnavailable):
            self.run_owner(self.owners[0])
        self.assertEqual((self.reads, self.calls), ([], []))

    def test_a_saved_preference_cannot_authorize_another_users_credential(self):
        owner, other = self.owners
        settings = self.mail.job_settings
        previous = settings.current(owner)[0]
        choice = ProviderChoice(
            credential_uid=self.credentials[other],
            custom_id=self.grants[other].subject,
            provider="openai-codex",
            model="example-model",
            thinking_level="medium",
        )
        with patch.object(
            settings, "options", side_effect=AssertionError("Saving needs no API provider grant")
        ):
            settings.select(owner, None, previous, choice=choice)
        self.mail.for_binding(FINANCE_MAIL).for_stream("inbox", owner).setup(
            owner, self.now - DAY, False, True
        )
        self.dispatch()
        with self.assertRaises(SubscriptionUnavailable):
            self.run_owner(owner)
        self.assertEqual((self.reads, self.calls), ([], []))

    def test_wrong_session_is_rejected_before_gmail_and_other_owner_finishes(self):
        self.dispatch()
        self.corrupt = self.owners[0]
        with self.assertRaises(SubscriptionUnavailable):
            self.run_owner(self.corrupt)
        self.run_owner(self.owners[1])
        self.assertEqual({a for a, _ in self.reads}, {self.owners[1]})
        self.assertEqual({a for a, _, _ in self.calls}, {self.owners[1]})

    def test_duplicate_name_and_revoked_grant_perform_no_reads(self):
        self.dispatch()
        rows = self.providers[0]["configured_credentials"]
        rows[1]["custom_id"] = rows[0]["custom_id"]
        with self.assertRaises(SubscriptionUnavailable):
            self.run_owner(self.owners[0])
        rows[1].update(custom_id="ben", authenticated=False)
        with self.assertRaises(SubscriptionUnavailable):
            self.run_owner(self.owners[1])
        self.assertEqual((self.reads, self.calls), ([], []))

    def test_revocation_after_subjects_preserves_checkpoint_and_prevents_body_read(self):
        self.dispatch()
        self.revoke_after_classification = True
        owner = self.owners[0]
        with self.assertRaises(SubscriptionUnavailable):
            self.run_owner(owner)
        self.assertNotIn((owner, "full"), self.reads)
        self.assertEqual(self.calls, [(owner, "classify", self.credentials[owner])])
        self.assertIn(owner, self.mail.store.due_owners(self.through))

    def test_lost_platform_launch_response_recovers_the_accepted_run(self):
        accepted = []

        def interrupted(*, command_args, timeout):
            result = self.launch(command_args=command_args, timeout=timeout)
            accepted.append(
                SimpleNamespace(
                    uid=result["job_run_uid"],
                    command_args=command_args,
                    status="PENDING",
                    organization_environment_uid=self.runner.organization_environment_uid,
                    code_repository_branch_uid=self.runner.code_repository_branch_uid,
                )
            )
            raise TimeoutError("Synthetic lost launch response")

        self.runner.run_job.side_effect = interrupted
        with patch(
            "jobs.import_mail.JobRun.iter_filter", side_effect=lambda **kwargs: list(accepted)
        ):
            self.dispatch()
        self.assertEqual(len(accepted), 2)
        for actor, run in self.runs.items():
            cmd = WorkerVisit(user_uid=actor, run_uid=run, through=self.through)
            row = self.mail.store.get(actor, self.worker.dispatches.key(cmd))
            self.assertEqual((row["status"], row["data"]["run"]), ("accepted", str(run)))
        self.assertEqual((self.reads, self.calls), ([], []))

    def test_lost_receipt_old_run_and_replacement_are_fenced(self):
        actor = self.owners[0]
        attempt = LaunchReceipt(user_uid=actor, through=self.through, attempt=uuid4())
        dispatch = self.worker.dispatches
        self.assertTrue(dispatch.reserve(attempt, attempt.attempt))
        command = WorkerVisit(user_uid=actor, through=self.through, run_uid=uuid4())
        self.assertEqual(self.worker.visit(command)["state"], "awaiting_receipt")
        attempt.run_uid = command.run_uid
        dispatch.receipt(attempt)
        self.assertEqual(self.worker.visit(command)["state"], "selection")
        lock = dispatch.guard(command)
        forged = command.model_copy(update={"run_uid": uuid4()})
        self.assertEqual(self.worker.visit(forged)["state"], "inactive")
        self.now += 601
        retry = LaunchReceipt(
            user_uid=actor, through=self.through, attempt=uuid4(), run_uid=forged.run_uid
        )
        self.assertTrue(dispatch.reserve(retry, retry.attempt))
        dispatch.receipt(retry)
        self.assertEqual(self.worker.visit(forged)["state"], "selection")
        from src.oauth_store import LifecycleConflict
        from src.pilot import AdmissionDenied

        with self.assertRaises(AdmissionDenied):
            dispatch.finish(command)
        with (
            self.mail.store.hold_worker_lease(lock, self.mail.clock),
            self.assertRaises(LifecycleConflict),
        ):
            self.mail.store.create(actor, uuid4(), uuid4(), "skipped", {})
        self.assertEqual(self.reads, [])
