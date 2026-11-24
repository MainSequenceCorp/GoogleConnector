"""Explicit single-user loopback launcher with SDK identity and verified local SQLite."""

import asyncio
import ipaddress
import json
import os
import secrets
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api.app.main import connector_manifest, create_app
from mainsequence.client import User
from mainsequence.client.utils import get_authorization_headers
from src.google_oauth import CALLBACK, LOCAL_CALLBACK_ALIAS
from src.pilot import Principal
from src.runtime import MissingOAuthRegistration, PEER_HEADER, READS, REDEEM, services, setting_uuid

PUBLIC = ("/healthz", CALLBACK, LOCAL_CALLBACK_ALIAS)
IDENTITY_HEADERS = {
    b"authorization",
    b"x-mainsequence-caller-assertion",
    b"x-public-ingress",
    b"x-user-id",
    b"x-user-uid",
    b"x-username",
}


def loopback(request: Request) -> bool:
    try:
        origin = request.headers.get("origin")
        parsed = urlsplit(origin) if origin else None
        return bool(
            request.client is not None
            and ipaddress.ip_address(request.client.host).is_loopback
            and request.url.hostname in {"localhost", "127.0.0.1", "::1"}
            and (
                parsed is None
                or (
                    parsed.scheme in {"http", "https"}
                    and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                    and not (
                        parsed.username
                        or parsed.password
                        or parsed.path
                        or parsed.query
                        or parsed.fragment
                    )
                )
            )
        )
    except ValueError:
        return False


def local_app(*, google_http=None, verify_token=None) -> FastAPI:
    if os.environ.get("ERP_GOOGLE_CONTACTS_LOCAL_ENABLED") != "1":
        raise RuntimeError(
            "Enable the verified local Google Contacts launcher explicitly"
        )
    setting_uuid("ERP_GOOGLE_CONTACTS_CONNECTOR_RELEASE_UID")
    try:
        pilot, lifecycle, workspace = services(
            local=True, google_http=google_http, verify_token=verify_token
        )
        _ = lifecycle.store.data_source_uid
    except MissingOAuthRegistration:
        if os.environ.get("ERP_GOOGLE_CONTACTS_LOCAL_ALLOW_UNCONFIGURED") != "1":
            raise
        pilot = lifecycle = workspace = None
    public = PUBLIC if lifecycle else ("/healthz",)
    peer_key = os.environ["ERP_GOOGLE_CONTACTS_LOCAL_TOKEN"]

    def local_identity(request: Request) -> Principal:
        assert pilot is not None
        if request.state.contacts_peer:
            uid = pilot.binding.destination_workload_uid
            return Principal(pilot.binding.environment_uid, uid, uid)
        person = User.get_logged_user()
        uid = UUID(str(person.uid))
        return Principal(pilot.binding.environment_uid, uid, uid, person.is_organization_admin is True)

    name = "FASTAPI_PUBLIC_INGRESS"
    old = os.environ.get(name)
    os.environ[name] = json.dumps([{"method": "GET", "path": path} for path in public])
    try:
        application = create_app(
            pilot, lifecycle=lifecycle, identity=local_identity, local=True, workspace=workspace
        )
    finally:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old
    if application.state.mainsequence_request_identity["mode"] != "local":
        raise RuntimeError(
            "The Google Contacts loopback launcher cannot run in a deployment"
        )

    if lifecycle is None:
        @application.get("/api/connector/v1/manifest/")
        def manifest():
            User.get_logged_user()
            return connector_manifest(lifecycle=True, workspace=True)

        @application.get("/api/connector/v1/configuration/")
        def configuration():
            User.get_logged_user()
            return {
                "bindings": [],
                "setup_required": "Register a local Google OAuth client and restart GoogleConnector.",
            }

        @application.api_route("/api/connector/v1/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
        def oauth_configuration_required():
            return JSONResponse(
                {"detail": "Register a local Google OAuth client and restart GoogleConnector."},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )

    @application.middleware("http")
    async def local_caller(request: Request, call_next):
        if not loopback(request):
            return JSONResponse(
                {"detail": "The connector launcher is loopback-only"}, status_code=403
            )
        headers = [
            (k, v)
            for k, v in request.scope["headers"]
            if k.lower() not in IDENTITY_HEADERS and k.lower() != PEER_HEADER.encode()
        ]
        path = request.scope["path"]
        request.state.contacts_peer = False
        if request.method == "GET" and path in public:
            request.scope["headers"] = [*headers, (b"x-public-ingress", b"1")]
            return await call_next(request)
        if any(k.lower() in IDENTITY_HEADERS for k, _ in request.scope["headers"]):
            return JSONResponse(
                {"detail": "Caller identity headers are forbidden"}, status_code=401
            )
        if path in {REDEEM, READS}:
            provided = request.headers.get(PEER_HEADER, "")
            if request.method != "POST" or not secrets.compare_digest(
                provided, peer_key
            ):
                return JSONResponse(
                    {"detail": "Connector peer authentication is required"},
                    status_code=403,
                )
            request.state.contacts_peer = True
        try:
            authorization = await asyncio.wait_for(
                asyncio.to_thread(get_authorization_headers), timeout=20
            )
            bearer = authorization["Authorization"].encode("latin-1")
        except Exception:
            return JSONResponse(
                {"detail": "Main Sequence local SDK session unavailable"},
                status_code=503,
            )
        request.scope["headers"] = [*headers, (b"authorization", bearer)]
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        return result

    return application


app = local_app()
