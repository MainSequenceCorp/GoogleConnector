import unittest
from dataclasses import replace
from uuid import uuid4

from fastapi.testclient import TestClient

from api.app.main import app
from tests.contacts_fixture import BINDING_KEY, make_fixture

PREVIEW = "/api/connector/v1/sources/people.contacts/preview/"
REDEEM = "/api/connector/v1/claims/redeem/"
OWNER = {"Authorization": "Bearer contacts-fixture-owner"}
DESTINATION = {"Authorization": "Bearer contacts-fixture-destination"}


class ContactsPilotTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            name: str(uuid4())
            for name in (
                "actor_uid", "connection_uid", "environment_uid",
                "destination_release_uid", "destination_workload_uid", "installation_uid",
            )
        }
        self.config.update(subject="fixture-google-subject", generation=4)
        fixture, self.state = make_fixture(self.config)
        self.client = self.enterContext(TestClient(fixture))

    def preview(self):
        response = self.client.post(PREVIEW, json={"binding": BINDING_KEY}, headers=OWNER)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def redeem(self, token, *, headers=DESTINATION, **changes):
        payload = {
            "binding": BINDING_KEY,
            "actor_uid": self.config["actor_uid"],
            "claim_token": token,
            "purpose": "resolve",
        }
        return self.client.post(REDEEM, headers=headers, json={**payload, **changes})

    def test_bounded_preview_and_repeatable_read_only_resolution(self):
        data = self.preview()
        item = data["items"][0]
        self.assertEqual(item["candidate"]["external_id"], "people:people/c100")
        self.assertEqual(item["candidate"]["emails"], ["fixture.contact@example.com"])
        self.assertEqual(item["candidate"]["phones"], ["+1 555 0100"])
        self.assertEqual(data["next_page_token"], "next-fixture-page")
        first = self.redeem(item["claim_token"])
        second = self.redeem(item["claim_token"])
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(first.json()["email"], "fixture.contact@example.com")
        self.assertNotIn("phones", first.json())
        self.assertEqual(self.state["google_requests"], 1)
        page = self.client.post(
            PREVIEW,
            json={"binding": BINDING_KEY, "page_token": data["next_page_token"]},
            headers=OWNER,
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.json()["items"], [])

    def test_claim_authority_and_purpose_are_checked(self):
        claim = self.preview()["items"][0]["claim_token"]
        self.assertEqual(self.redeem(claim, actor_uid=str(uuid4())).status_code, 403)
        self.assertEqual(self.redeem(claim, headers=OWNER).status_code, 403)
        self.assertEqual(self.redeem(claim, binding="other").status_code, 403)
        self.assertEqual(self.redeem(claim, purpose="commit").status_code, 403)
        changed = ("A" if claim[0] != "A" else "B") + claim[1:]
        self.assertEqual(self.redeem(changed).status_code, 403)
        other_environment = self.client.post(
            PREVIEW,
            json={"binding": BINDING_KEY},
            headers={"Authorization": "Bearer contacts-fixture-wrong-environment"},
        )
        self.assertEqual(other_environment.status_code, 403)

    def test_disabled_disconnected_reconnected_and_expired_claims(self):
        claim = self.preview()["items"][0]["claim_token"]
        grant = self.state["grant"]
        self.state["enabled"] = False
        self.assertEqual(self.redeem(claim).status_code, 403)
        self.state["enabled"] = True
        self.state["grant"] = None
        self.assertEqual(self.redeem(claim).status_code, 403)
        self.state["grant"] = replace(grant, generation=grant.generation + 1)
        self.assertEqual(self.redeem(claim).status_code, 403)
        fresh = self.preview()["items"][0]["claim_token"]
        self.state["now"] += 900
        self.assertEqual(self.redeem(fresh).status_code, 403)

    def test_claim_from_retired_binding_fails_after_reactivation(self):
        self.state["enabled"] = 1
        old = self.preview()["items"][0]["claim_token"]
        self.assertEqual(self.redeem(old).status_code, 200)
        self.state["enabled"] = 3
        self.assertEqual(self.redeem(old).status_code, 403)
        current = self.preview()["items"][0]["claim_token"]
        self.assertEqual(self.redeem(current).status_code, 200)

    def test_default_entrypoint_exposes_no_fixture_or_unconfigured_contacts(self):
        self.assertNotIn(PREVIEW, app.openapi()["paths"])


if __name__ == "__main__":
    unittest.main()
