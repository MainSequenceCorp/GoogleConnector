"""Main Sequence FastAPI entry point for the Google Contacts connector."""

import os
import re
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from erp_connector_base.manifest import connector_manifest as build_manifest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mainsequence.client import User
from mainsequence.server.fastapi import install_request_identity
from src.calendar import CAPABILITY as CALENDAR_CAPABILITY
from src.calendar import CalendarPreview
from src.capabilities import ACCOUNT_BINDING, CALENDAR_BINDING, CALENDAR_LIST_SCOPE, GMAIL_BINDING
from src.contacts import PeopleUnavailable
from src.gmail import fingerprint
from src.gmail_contract import GmailCorrespondents, GmailSearch
from src.google_oauth import CALLBACK, LOCAL_CALLBACK_ALIAS, OAuthUnavailable
from src.lifecycle import OAuthLifecycle
from src.oauth_store import LifecycleConflict
from src.pilot import (
    CAPABILITY,
    AdmissionDenied,
    CommitContact,
    ContactsPilot,
    FencedContact,
    PreviewInput,
    PreviewResult,
    Principal,
    RedemptionInput,
    ResolvedContact,
)
from src.provider_http import ProviderReadError
from src.runtime import GMAIL_CORRESPONDENTS, WorkspaceSources

CACHE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class BindingCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    binding: str = Field(min_length=1, max_length=128)


class CompletionCommand(BindingCommand):
    attempt_uid: UUID


def verified_principal(request: Request) -> Principal:
    try:
        caller = User.get_logged_user()
        person = User.get_requester() or caller
        if (
            UUID(str(request.state.resource_release_uid))
            != UUID(os.environ["ERP_GOOGLE_CONTACTS_CONNECTOR_RELEASE_UID"])
        ):
            raise ValueError("Unexpected connector release")
        return Principal(
            environment_uid=UUID(str(request.state.organization_environment_uid)),
            caller_uid=UUID(str(caller.uid)),
            actor_uid=UUID(str(person.uid)),
        )
    except (AttributeError, KeyError, ValueError, RuntimeError):
        raise HTTPException(
            401, "A verified Main Sequence caller is required"
        ) from None


def connector_manifest(*, lifecycle: bool, workspace: bool) -> dict:
    operations = ["preview", "resolve", "commit"] if lifecycle else ["preview", "resolve"]
    capabilities = {
        CAPABILITY: {
            "operations": operations,
            "query_schema": PreviewInput.model_json_schema(),
            "result_schema": PreviewResult.model_json_schema(),
        },
    }
    if workspace:
        capabilities.update({
            CALENDAR_CAPABILITY: {
                "operations": ["calendars", *operations],
                "query_schema": CalendarPreview.model_json_schema(),
                "result_schema": PreviewResult.model_json_schema(),
            },
            GMAIL_CORRESPONDENTS: {
                "operations": operations,
                "query_schema": GmailCorrespondents.model_json_schema(),
                "result_schema": PreviewResult.model_json_schema(),
            },
            "gmail.messages": {"operations": [
                "search", "message.preview", "conversation.preview", "message.redeem",
                "conversation.redeem", "sync.metadata", "sync.message",
            ]},
        })
    return build_manifest("google-workspace", capabilities, adapter_id="google-workspace-v1")


class MailSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,256}$")
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    reference: UUID
    audience: Literal["shared_crm_readers"]


class SelectedEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binding: str = Field(max_length=128)
    reference: UUID
    review: str = Field(min_length=32, max_length=65536)
    commit: str | None = Field(default=None, min_length=32, max_length=65536)


def contacts_router(
    pilot: ContactsPilot,
    identity: Callable[[Request], Principal],
    lifecycle: OAuthLifecycle | None = None,
    workspace: WorkspaceSources | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/connector/v1")
    sources = {pilot.binding.key: pilot}
    if workspace:
        sources.update({CALENDAR_BINDING: workspace.calendar, GMAIL_BINDING: workspace.correspondents})

    @router.get("/manifest/")
    def manifest(_: Principal = Depends(identity)) -> dict:
        return connector_manifest(lifecycle=lifecycle is not None, workspace=workspace is not None)

    @router.post(f"/sources/{CAPABILITY}/preview/")
    def preview(query: PreviewInput, caller: Principal = Depends(identity)) -> PreviewResult:
        try:
            return pilot.preview(caller, query)
        except AdmissionDenied as exc:
            raise HTTPException(403, str(exc), headers=CACHE_HEADERS) from None
        except (PeopleUnavailable, OAuthUnavailable) as exc:
            raise HTTPException(502, str(exc), headers=CACHE_HEADERS) from None

    @router.post("/claims/redeem/")
    def redeem(
        command: RedemptionInput, caller: Principal = Depends(identity)
    ) -> CommitContact | FencedContact | ResolvedContact:
        source = sources.get(command.binding)
        try:
            if not source:
                raise AdmissionDenied("Google workflow is unavailable")
            return source.redeem(caller, command)
        except AdmissionDenied as exc:
            raise HTTPException(403, str(exc), headers=CACHE_HEADERS) from None

    if lifecycle is None:
        return router

    def owner(caller: Principal, binding: str, *, admit: bool) -> UUID:
        if (
            caller.environment_uid != pilot.binding.environment_uid
            or (binding != ACCOUNT_BINDING and binding not in sources)
            or (
                caller.caller_uid == pilot.binding.destination_workload_uid
                and caller.caller_uid == caller.actor_uid
            )
        ):
            raise HTTPException(403, "A verified connection owner is required")
        if admit and binding != ACCOUNT_BINDING and not pilot.may_use(
            sources[binding].binding, caller.actor_uid
        ):
            raise HTTPException(403, "This Google workflow is unavailable for this person")
        return caller.actor_uid

    @router.get("/configuration/")
    def configuration(caller: Principal = Depends(identity)) -> dict:
        actor = owner(caller, ACCOUNT_BINDING, admit=False)
        return {"bindings": [key for key, source in sources.items() if pilot.may_use(source.binding, actor)]}

    @router.post("/selections/")
    def deliver_selection(command: SelectedEvidence, caller: Principal = Depends(identity)):
        owner(caller, command.binding, admit=True)
        source = sources.get(command.binding)
        if not source:
            raise AdmissionDenied("This workflow is unavailable")
        return source.deliver(caller, command.reference, command.review, command.commit)

    @router.post("/oauth/start/")
    def start(command: BindingCommand, caller: Principal = Depends(identity)) -> dict:
        actor = owner(caller, command.binding, admit=True)
        if command.binding == ACCOUNT_BINDING and not any(pilot.may_use(source.binding, actor) for source in sources.values()):
            raise AdmissionDenied("Enable an authorized ERP workflow before connecting your account")
        return lifecycle.start(actor, command.binding)

    @router.get("/oauth/attempts/{uid}/")
    def attempt_status(
        uid: UUID, binding: str, caller: Principal = Depends(identity)
    ) -> dict:
        return lifecycle.attempt_status(owner(caller, binding, admit=False), uid, binding)

    @router.post("/oauth/complete/")
    def complete(
        command: CompletionCommand, caller: Principal = Depends(identity)
    ) -> dict:
        return lifecycle.complete(
            owner(caller, command.binding, admit=True), command.attempt_uid, command.binding
        )

    @router.get("/connections/")
    def connections(binding: str, caller: Principal = Depends(identity)) -> dict:
        return {"items": lifecycle.connections(owner(caller, binding, admit=False))}

    @router.post("/connections/{uid}/disconnect/")
    def disconnect(
        uid: UUID, command: BindingCommand, caller: Principal = Depends(identity)
    ) -> dict:
        return lifecycle.disconnect(owner(caller, command.binding, admit=False), uid)

    if workspace:
        @router.post(f"/sources/{CALENDAR_CAPABILITY}/preview/")
        def calendar_preview(
            query: CalendarPreview, caller: Principal = Depends(identity),
        ) -> PreviewResult:
            return workspace.calendar.preview(caller, query)

        @router.get(f"/sources/{CALENDAR_CAPABILITY}/calendars/")
        def calendars(
            binding: str, caller: Principal = Depends(identity),
            page_token: Annotated[str | None, Query(max_length=1024)] = None,
        ) -> dict:
            if binding != CALENDAR_BINDING:
                raise AdmissionDenied("Calendar workflow is unavailable")
            actor = owner(caller, binding, admit=True)
            grant = workspace.calendar.current_grant(caller, binding, actor)
            if CALENDAR_LIST_SCOPE not in grant.scopes:
                raise AdmissionDenied("Google calendar list permission was not granted")
            access = lifecycle.refresh(actor, grant, CALENDAR_LIST_SCOPE)
            result = workspace.calendar_provider.calendars(access, page_token)
            if workspace.calendar.current_grant(caller, binding, actor).identity() != grant.identity():
                raise AdmissionDenied("The Google connection changed while listing calendars")
            return result

        @router.post(f"/sources/{GMAIL_CORRESPONDENTS}/preview/")
        def correspondents(
            query: GmailCorrespondents, caller: Principal = Depends(identity),
        ) -> PreviewResult:
            return workspace.correspondents.preview(caller, query)

        @router.post("/mailbox/search/")
        def search_messages(query: GmailSearch, caller: Principal = Depends(identity)):
            return workspace.gmail_reads.search_mailbox(owner(caller, GMAIL_BINDING, admit=True), query)

        @router.get("/mailbox/messages/{message_id}/")
        def review_message(message_id: str, caller: Principal = Depends(identity)):
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", message_id):
                raise HTTPException(422, "Invalid message reference")
            _, message = workspace.gmail_reads.selected_message(owner(caller, GMAIL_BINDING, admit=True), message_id)
            return {"message": message, "fingerprint": fingerprint(message)}

        @router.post("/mailbox/selections/")
        def submit_message(command: MailSelection, caller: Principal = Depends(identity)):
            return workspace.gmail_reads.submit_message(owner(caller, GMAIL_BINDING, admit=True), command)

    return router


def create_app(
    pilot: ContactsPilot | None = None,
    *,
    lifecycle: OAuthLifecycle | None = None,
    identity: Callable[[Request], Principal] = verified_principal,
    local: bool = False,
    workspace: WorkspaceSources | None = None,
) -> FastAPI:
    app = FastAPI(title="Google Workspace Connector")

    @app.exception_handler(LifecycleConflict)
    async def lifecycle_conflict(request, exc):
        return JSONResponse(
            {"detail": str(exc)}, status_code=409, headers=CACHE_HEADERS
        )

    @app.exception_handler(AdmissionDenied)
    async def admission_denied(request, exc):
        return JSONResponse(
            {"detail": str(exc)}, status_code=403, headers=CACHE_HEADERS
        )

    @app.exception_handler(PeopleUnavailable)
    @app.exception_handler(ProviderReadError)
    @app.exception_handler(OAuthUnavailable)
    async def provider_error(request, exc):
        return JSONResponse(
            {"detail": str(exc)}, status_code=502, headers=CACHE_HEADERS
        )

    @app.exception_handler(ValidationError)
    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(
            {"detail": "Invalid Google workflow request"}, status_code=422, headers=CACHE_HEADERS
        )

    @app.get("/healthz")
    def healthz():
        return {"ready": lifecycle is not None}

    if pilot is not None:
        app.include_router(contacts_router(pilot, identity, lifecycle, workspace))

    def callback(request: Request) -> HTMLResponse:
        status_code = 200
        if lifecycle is None:
            message = "Google Workspace account connection is unavailable."
            status_code = 503
        else:
            query = request.query_params
            ok = lifecycle.callback(
                query.get("state"), query.get("code"), query.get("error")
            )
            message = (
                "Google consent received. Return to Google Workspace configuration inside ERP."
                if ok
                else (
                    "Google consent did not complete. Return to Google Workspace configuration inside ERP to retry."
                )
            )
        return HTMLResponse(
            f"<!doctype html><title>Google Workspace</title><p>{message}</p>",
            status_code=status_code,
            headers={
                **CACHE_HEADERS,
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            },
        )

    app.add_api_route(CALLBACK, callback, methods=["GET"], include_in_schema=False)
    if lifecycle is not None and local:
        app.add_api_route(
            LOCAL_CALLBACK_ALIAS, callback, methods=["GET"], include_in_schema=False
        )
    install_request_identity(app)
    return app


def hosted_app() -> FastAPI:
    if os.environ.get("ERP_GOOGLE_CONTACTS_CONNECTOR_ENABLED") != "1":
        return create_app()
    from src.runtime import services

    pilot, lifecycle, workspace = services(local=False)
    return create_app(pilot, lifecycle=lifecycle, workspace=workspace)


app = hosted_app()
