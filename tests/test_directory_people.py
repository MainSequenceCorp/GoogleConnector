from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.app.main import create_app
from src.capabilities import CONTACTS_BINDING, CONTACTS_SCOPE, PEOPLE_BINDING
from src.contacts import ContactCandidate, ContactsPage
from src.pilot import Binding, ContactsPilot, Grant, Principal
from src.provider_http import ProviderReadError
from src.runtime import WorkspaceSources


class GoogleDirectoryPeople(TestCase):
    def test_view_copy_match_replay_and_stale_consent(self):
        actor, environment = uuid4(), uuid4()
        binding = Binding(
            PEOPLE_BINDING, environment, uuid4(), uuid4(), uuid4(), "directory-person"
        )
        grant = Grant(
            uuid4(), "fixture-subject", 1, frozenset([CONTACTS_SCOPE]), SecretStr("fixture")
        )
        candidate = ContactCandidate(
            external_id="people:fixture", first_name="Fixture", last_name="Person"
        )
        provider, lifecycle = Mock(), Mock()
        provider.page.return_value = ContactsPage(items=[candidate])
        allowed = True

        def admit(binding, actor, *, operation="read"):
            return 2 if binding.key == PEOPLE_BINDING and (operation == "read" or allowed) else 0

        lifecycle.peers.may_use.side_effect = admit
        source = ContactsPilot(
            binding,
            provider,
            find_active_grant=lambda *_: grant,
            may_use=admit,
            sealing_key=b"p" * 32,
        )
        legacy = Mock(binding=replace(binding, key=CONTACTS_BINDING), may_use=admit)
        workspace = WorkspaceSources(Mock(), Mock(), Mock(), Mock(), directory_contacts=source)
        with patch("api.app.main.install_request_identity"):
            app = create_app(
                legacy,
                lifecycle=lifecycle,
                workspace=workspace,
                identity=lambda: Principal(environment, actor, actor),
            )
        prefix = "/api/connector/v1/directory-contacts/"
        target = str(uuid4())
        receipts = {}

        def remember(owner, parent, uid, status, data, **kwargs):
            receipts[uid] = {"uid": uid, "data": data, "status": status}
            return receipts[uid]

        def save(previous, status, data, **kwargs):
            return remember(actor, None, previous["uid"], status, data)

        with TestClient(app) as client, patch("src.mail_work.WorkStore") as work:
            work.return_value.get.side_effect = lambda actor, uid: receipts.get(uid)
            work.return_value.create.side_effect = remember
            work.return_value.save.side_effect = save

            def browse():
                response = client.post(prefix + "preview/", json={"binding": PEOPLE_BINDING})
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            page = browse()
            self.assertTrue(page["can_add_to_people"])
            self.assertIsNone(page["items"][0]["commit_claim_token"])
            legacy.preview.assert_not_called()
            lifecycle.open_fence.assert_not_called()
            lifecycle.peers.record_import.assert_not_called()
            lifecycle.peers.add_directory_person.assert_not_called()
            item = page["items"][0]
            body = {"claim": item["claim_token"], "candidate": item["candidate"]}
            changed = {**body, "candidate": {**item["candidate"], "last_name": "Different"}}
            self.assertEqual(client.post(prefix + "add/", json=changed).status_code, 409)
            lifecycle.peers.add_directory_person.assert_not_called()
            revision = "e" * 64
            lifecycle.peers.add_directory_person.side_effect = [
                {
                    "matches_revision": revision,
                    "matches": [{"uid": target, "name": "Fixture Person"}],
                },
                ProviderReadError("Connection interrupted"),
                {"uid": target, "created": False},
                {"uid": target, "created": False},
            ]
            first = client.post(prefix + "add/", json=body).json()
            self.assertEqual(first["matches_revision"], revision)
            self.assertEqual(next(iter(receipts.values()))["status"], "person_ready")
            selection = {**body, "matches_revision": revision, "selected_uid": target}
            self.assertEqual(client.post(prefix + "add/", json=selection).status_code, 502)
            other_choice = {**selection, "selected_uid": str(uuid4())}
            self.assertEqual(client.post(prefix + "add/", json=other_choice).status_code, 409)
            self.assertEqual(client.post(prefix + "add/", json=body).json()["uid"], target)
            self.assertEqual(
                lifecycle.peers.add_directory_person.call_args.args[0]["selected_uid"], target
            )
            self.assertEqual(client.post(prefix + "add/", json=body).json()["uid"], target)
            self.assertEqual(
                lifecycle.peers.add_directory_person.call_args.args[0]["saved_person_uid"], target
            )
            self.assertEqual(len(receipts), 1)
            allowed = False
            self.assertFalse(browse()["can_add_to_people"])
            grant = replace(grant, generation=2)
            self.assertEqual(client.post(prefix + "add/", json=body).status_code, 403)
            self.assertEqual(lifecycle.peers.add_directory_person.call_count, 4)
