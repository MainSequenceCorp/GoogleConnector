import os
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert

from api.app.mail import mail_routes
from api.app.mail_job_settings import settings_routes
from src.capabilities import GMAIL_SCOPE
from src.mail_import import MailImport
from src.mail_models import historical_profile, profiles, settings
from src.mail_work import WorkStore, table
from src.oauth_store import LifecycleConflict, OAuthStore
from src.pilot import AdmissionDenied, Binding, Grant, Principal
from src.runtime import configure_local_keyring, verified_local_source


@skipUnless(
    os.environ.get("ERP_USER_PREFERENCES_DATA_SOURCE_UID"), "Requires verified development SQLite"
)
class JobConfiguration(TestCase):
    def test_owner_selection_and_consent_before_model_switch(self):
        scope, installation, actor = verified_local_source(), uuid4(), uuid4()
        configure_local_keyring(os.urandom(32))
        store = OAuthStore(scope, installation, local_source=scope)
        for tbl in (profiles, settings, table):
            self.addCleanup(store.write, delete(tbl).filter_by(**store.attributes()))
        legacy_uid = uuid4()
        store.write(
            insert(profiles).values(
                **store.attributes(),
                uid=legacy_uid,
                provider="legacy",
                model="previous",
                thinking_level="low",
            )
        )
        self.assertEqual(historical_profile(store, legacy_uid).model, "previous")
        binding = Binding("test", scope, installation, uuid4(), uuid4(), "test")
        lifecycle = Mock()
        lifecycle.peers.may_use.return_value = 1
        lifecycle.active_grant.return_value = Grant(uuid4(), "subject", 1, frozenset({GMAIL_SCOPE}))
        work = WorkStore(store)
        from src.mail_subscription import OwnerModelSettings, Subscription

        self.enterContext(patch.dict(os.environ, GOOGLE_MAIL_AGENT_UID=str(uuid4())))
        config = OwnerModelSettings(work)
        initial = Subscription(
            environment_uid=scope,
            owner_uid=actor,
            credential_uid=uuid4(),
            custom_id="mail",
            provider="openai-codex",
            model="gpt-5",
            thinking_level="low",
        )
        alternate = initial.model_copy(update={"thinking_level": "high"})
        self.enterContext(
            patch.object(
                config,
                "options",
                side_effect=lambda owner: [initial, alternate] if owner == actor else [],
            )
        )
        import_service = MailImport(
            binding,
            lifecycle,
            Mock(),
            None,
            work,
            "",
            job_settings=config,
            clock=lambda: 1795536000,
        )
        admin = Principal(scope, actor, actor, True)
        caller = [admin]
        app = FastAPI()
        app.include_router(settings_routes(config, lambda: caller[0]))
        app.include_router(mail_routes(import_service, lambda: caller[0], lambda p, _: p.actor_uid))
        client = TestClient(app)
        job = "/mail-import/job/"
        enrollment = "/mail-import/enrollment/"
        self.assertIsNone(client.get(job).json()["model_profile"])
        a = initial.public()
        self.assertIn(a, client.get(job + "models/").json()["items"])
        other = uuid4()
        caller[0] = Principal(scope, other, other, False)
        self.assertEqual(client.get(job + "models/").json()["items"], [])
        self.assertEqual(
            client.put(
                job, json={"model_profile_uid": a["uid"], "expected_version": 0}
            ).status_code,
            422,
        )
        caller[0] = Principal(scope, actor, actor, False)
        select = {"model_profile_uid": a["uid"], "expected_version": 0}
        self.assertEqual(
            client.put(job, json={**select, "model_profile_uid": str(uuid4())}).status_code, 422
        )
        self.assertEqual(client.put(job, json=select).json()["model_profile"], a)
        saved = client.get(enrollment).json()
        command = {
            "enabled": True,
            "start": "2026-11-21",
            "processor": saved["processor"],
            "model_profile_uid": a["uid"],
        }
        self.assertEqual(
            client.put(enrollment, json={**command, "frequency": "weekly"}).status_code, 422
        )
        self.assertEqual(client.put(enrollment, json=command).status_code, 200)
        original = import_service.for_stream("inbox", actor)
        previous = work.get(actor, original.enrollment_id(actor))["data"]
        second = alternate.public()
        self.assertEqual(
            client.put(
                job, json={"model_profile_uid": second["uid"], "expected_version": 1}
            ).status_code,
            200,
        )
        with self.assertRaises(LifecycleConflict):
            config.select(actor, UUID(a["uid"]), 1)
        self.assertEqual(OwnerModelSettings(WorkStore(store)).selected_uid(actor), second["uid"])
        saved = client.get(enrollment).json()
        self.assertTrue(saved["requires_model_consent"])
        self.assertIsNone(saved["next_run_at"])
        from src.mail_schedule import BatchRequest
        from src.scheduled_extraction import run_batch

        import_service.clock = lambda: previous["next_due"]
        result = run_batch(import_service, BatchRequest(through=previous["next_due"]))
        self.assertEqual((result.completed, result.deferred, result.again), (0, 0, False))
        self.assertEqual(work.due_enrollments(previous["next_due"]), [])
        with self.assertRaises(AdmissionDenied):
            import_service.for_stream("inbox", actor).run_page(actor)
        with self.assertRaises(LifecycleConflict):
            original.run_page(actor)
        import_service.mailbox.subjects.assert_not_called()
        self.assertEqual(client.put(enrollment, json=command).status_code, 409)
        command.update(processor=saved["processor"], model_profile_uid=second["uid"])
        self.assertFalse(client.put(enrollment, json=command).json()["requires_model_consent"])
        updated = work.get(actor, original.enrollment_id(actor))
        self.assertEqual(previous["start"], updated["data"]["start"])
        self.assertTrue(original.accepts_work(updated, previous["scope"]))
