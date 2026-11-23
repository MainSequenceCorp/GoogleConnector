"""Explicit loopback fixture for the CRM Contacts pilot. Never a release target."""

import json
import os
import secrets
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import SecretStr

from api.app.main import contacts_router
from src.contacts import GooglePeopleContacts
from src.pilot import CONTACTS_SCOPE, Binding, ContactsPilot, Grant, Principal

BINDING_KEY = "crm.google-contacts"


def make_fixture(config: dict) -> tuple[FastAPI, dict]:
    actor = UUID(config["actor_uid"])
    environment = UUID(config["environment_uid"])
    workload = UUID(config["destination_workload_uid"])
    grant = Grant(
        connection_uid=UUID(config["connection_uid"]),
        subject=config["subject"],
        generation=config["generation"],
        scopes=frozenset({CONTACTS_SCOPE}),
        access_token=SecretStr("fixture-google-only"),
    )
    binding = Binding(
        key=BINDING_KEY,
        environment_uid=environment,
        installation_uid=UUID(config["installation_uid"]),
        destination_release_uid=UUID(config["destination_release_uid"]),
        destination_workload_uid=workload,
        workflow="review-contact",
    )
    state = {"grant": grant, "enabled": True, "now": 1000, "google_requests": 0}

    def provider(request: httpx.Request) -> httpx.Response:
        state["google_requests"] += 1
        assert request.url.host == "people.googleapis.com"
        assert request.headers["authorization"] == "Bearer fixture-google-only"
        assert request.url.params["pageSize"] == "50"
        if request.url.params.get("pageToken") == "next-fixture-page":
            return httpx.Response(200, json={"connections": []})
        return httpx.Response(
            200,
            json={
                "connections": [
                    {
                        "resourceName": "people/c100",
                        "names": [{"givenName": "Pilot", "familyName": "Contact"}],
                        "emailAddresses": [
                            {"value": "Fixture.Contact@Example.com"},
                            {"value": "fixture.contact@example.com"},
                        ],
                        "phoneNumbers": [{"value": " +1 555 0100 "}],
                    }
                ],
                "nextPageToken": "next-fixture-page",
            },
        )

    people = GooglePeopleContacts(httpx.Client(transport=httpx.MockTransport(provider)))
    pilot = ContactsPilot(
        binding,
        people,
        find_active_grant=lambda _binding, requested_actor: (
            state["grant"] if requested_actor == actor else None
        ),
        may_use=lambda _binding, requested_actor: state["enabled"] if requested_actor == actor else False,
        sealing_key=secrets.token_bytes(32),
        clock=lambda: state["now"],
    )

    def identity(request: Request) -> Principal:
        if request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            raise HTTPException(403, "The Contacts fixture is loopback-only")
        authorization = request.headers.get("authorization")
        if authorization == "Bearer contacts-fixture-owner":
            return Principal(environment, actor, actor)
        if authorization == "Bearer contacts-fixture-destination":
            return Principal(environment, workload, workload)
        if authorization == "Bearer contacts-fixture-wrong-environment":
            return Principal(UUID(int=123), actor, actor)
        raise HTTPException(401, "Fixture identity required")

    app = FastAPI()
    app.include_router(contacts_router(pilot, identity))

    @app.get("/healthz")
    def health() -> dict:
        return {"ready": True, "provider": "fixture"}

    return app, state


def from_environment() -> FastAPI:
    app, _ = make_fixture(json.loads(os.environ["GOOGLE_CONTACTS_FIXTURE"]))
    return app
