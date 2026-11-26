"""Main Sequence FastAPI entry point for the Google Contacts connector."""

import asyncio
import os
import re
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mainsequence.client import User
from mainsequence.server.fastapi import install_request_identity
from src.capabilities import (
    ACCOUNT_BINDING,
    CALENDAR_BINDING,
    CALENDAR_LIST_SCOPE,
    GMAIL_BINDING,
    PEOPLE_BINDING,
    WORKFLOW_CLASSES,
)
from src.connector_base import connector_manifest as build_manifest
from src.contacts import ContactCandidate, PeopleUnavailable
from src.directory_people import copy_to_directory
from src.gmail import fingerprint, publication_message
from src.gmail_contract import GmailCorrespondents, GmailSearch
from src.google_calendar import CAPABILITY as CALENDAR_CAPABILITY
from src.google_calendar import CalendarPreview
from src.google_oauth import CALLBACK, LOCAL_CALLBACK_ALIAS, OAuthUnavailable
from src.lifecycle import OAuthLifecycle
from src.oauth_store import LifecycleConflict
from src.pilot import (
    CAPABILITY,
    candidate_digest,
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
from src.runtime import GMAIL_CORRESPONDENTS, WorkspaceSources, hosted_release_uid

CACHE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class BindingCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    binding: str = Field(min_length=1, max_length=128)


class AddPerson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: str = Field(min_length=1, max_length=16384)
    candidate: ContactCandidate
    selected_uid: UUID | None = None
    matches_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class CompletionCommand(BindingCommand):
    attempt_uid: UUID


def verified_principal(request: Request) -> Principal:
    try:
        caller = User.get_logged_user()
        person = User.get_requester() or caller
        if (
            UUID(str(request.state.resource_release_uid))
            != hosted_release_uid()
        ):
            raise ValueError("Unexpected connector release")
        return Principal(
            environment_uid=UUID(str(request.state.organization_environment_uid)),
            caller_uid=UUID(str(caller.uid)),
            actor_uid=UUID(str(person.uid)),
            is_organization_admin=person.is_organization_admin is True,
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
            "gmail.purchasing-import": {"operations":["enroll","run","reviews","resolve"],"contract_version":"1"},
            "gmail.erp-import": {"operations": ["enroll", "run", "reviews", "resolve"], "contract_version": "1"},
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
    require_mail_job=None,
) -> APIRouter:
    router = APIRouter(prefix="/api/connector/v1")
    sources = {pilot.binding.key: pilot}
    if workspace:
        sources.update({CALENDAR_BINDING: workspace.calendar, GMAIL_BINDING: workspace.correspondents})

    people = getattr(workspace, "directory_contacts", None)
    if people:
        sources[PEOPLE_BINDING] = people

    if workspace and getattr(workspace, "mail_import", None):
        sources.update({key:workspace.mail_import.for_binding(key) for key in WORKFLOW_CLASSES})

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
            if not source or command.binding in WORKFLOW_CLASSES:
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
        if admit:
            if binding == ACCOUNT_BINDING:
                if not any(pilot.may_use(source.binding, caller.actor_uid) for source in sources.values()):
                    raise AdmissionDenied("Enable an authorized ERP workflow before connecting your account")
            elif not pilot.may_use(sources[binding].binding, caller.actor_uid):
                raise HTTPException(403, "This Google workflow is unavailable for this person")
        return caller.actor_uid

    @router.post("/directory-contacts/preview/")
    def browse_contacts(query: PreviewInput, caller: Principal = Depends(identity)):
        if query.binding not in {pilot.binding.key, PEOPLE_BINDING} or query.binding not in sources:
            raise AdmissionDenied("Saved contacts are unavailable")
        owner(caller, query.binding, admit=False)
        source = sources[query.binding]
        page = source.preview(caller, query, read_only=True)
        can_add = bool(people and query.binding == PEOPLE_BINDING and
                       lifecycle.peers.may_use(people.binding, caller.actor_uid, operation="configure"))
        return {**page.model_dump(), "can_add_to_people": can_add}

    @router.post("/directory-contacts/add/")
    def add_contact_to_people(command: AddPerson, caller: Principal = Depends(identity)):
        actor = owner(caller, PEOPLE_BINDING, admit=False)
        if not people or command.candidate.source != "contacts":
            raise AdmissionDenied("A saved Google contact is required")
        grant = people.current_grant(caller, PEOPLE_BINDING, actor)
        claim = people._open_claim(caller, RedemptionInput(
            actor_uid=actor, binding=PEOPLE_BINDING, purpose="resolve", claim_token=command.claim,
        ), grant=grant)
        candidate = command.candidate
        if claim.payload_hash != candidate_digest(candidate) or claim.external_id != candidate.external_id:
            raise LifecycleConflict("This contact changed. Refresh contacts and select it again.")
        from src.mail_work import WorkStore
        result = copy_to_directory(WorkStore(lifecycle.store), lifecycle.peers, actor, grant,
                                   people.binding.installation_uid, claim, command)
        if result.get("status") == "rejected":
            raise HTTPException(result["code"], result["reason"])
        return result

    @router.get("/configuration/")
    def configuration(caller: Principal = Depends(identity)) -> dict:
        actor = owner(caller, ACCOUNT_BINDING, admit=False)
        return {"bindings": [key for key, source in sources.items() if pilot.may_use(source.binding, actor)],
                "can_manage_mail_job": bool(workspace and getattr(getattr(workspace, "mail_import", None), "job_settings", None))}

    @router.post("/selections/")
    def deliver_selection(command: SelectedEvidence, caller: Principal = Depends(identity)):
        owner(caller, command.binding, admit=True)
        raise HTTPException(410, "Reload Google Workspace to review and import the selected record.")

    @router.post("/oauth/start/")
    def start(command: BindingCommand, caller: Principal = Depends(identity)) -> dict:
        actor = owner(caller, command.binding, admit=True)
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
            return {"message": message, "fingerprint": fingerprint(publication_message(message))}

        @router.post("/mailbox/selections/")
        def submit_message(command: MailSelection, caller: Principal = Depends(identity)):
            owner(caller, GMAIL_BINDING, admit=True)
            raise HTTPException(410, "Reload Google Workspace to choose the Contact and publish this email.")

        from api.app.manual import manual_routes
        from src.manual_import import ManualImports
        from src.mail_work import WorkStore
        router.include_router(manual_routes(ManualImports(sources, lifecycle, workspace.gmail_reads, WorkStore(lifecycle.store)), identity, owner))

    if workspace and getattr(workspace, "mail_import", None):
        from api.app.mail import mail_routes
        from api.app.mail_job_settings import settings_routes

        if workspace.mail_import.job_settings is not None:
            router.include_router(settings_routes(workspace.mail_import.job_settings, identity,
                                                  lambda p: owner(p, ACCOUNT_BINDING, admit=True)))

        router.include_router(
            mail_routes(
                workspace.mail_import,
                identity,
                lambda caller, key: owner(caller, key, admit=True),
                require_job=require_mail_job,
            )
        )

    return router


def create_app(
    pilot: ContactsPilot | None = None,
    *,
    lifecycle: OAuthLifecycle | None = None,
    identity: Callable[[Request], Principal] = verified_principal,
    local: bool = False,
    workspace: WorkspaceSources | None = None,
    setup_required: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        importer = getattr(workspace, "mail_import", None)
        worker = None
        if local and importer:
            from src.scheduled_extraction import watch_local

            worker = asyncio.create_task(watch_local(importer))
        try:
            yield
        finally:
            if worker:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    app = FastAPI(title="Google Workspace Connector", lifespan=lifespan)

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
        if isinstance(exc, RequestValidationError) and getattr(request.scope.get("route"), "name", "") == "save_label_rules":
            issue = exc.errors()[0]
            field = ".".join(str(part) for part in issue["loc"] if part not in ("body", "query"))
            return JSONResponse(
                {"detail": {"field": field, "message": "Check the value for this field."}},
                status_code=422, headers=CACHE_HEADERS,
            )
        return JSONResponse(
            {"detail": "Invalid Google workflow request"}, status_code=422, headers=CACHE_HEADERS
        )

    @app.get("/healthz")
    def healthz():
        return {"ready": lifecycle is not None}

    if pilot is not None:
        from api.app.scheduled_extraction import require_jobs

        app.include_router(
            contacts_router(
                pilot, identity, lifecycle, workspace,
                require_mail_job=None if local else require_jobs,
            )
        )
    elif setup_required:
        @app.get("/api/connector/v1/configuration/")
        def configuration(_: Principal = Depends(identity)) -> JSONResponse:
            return JSONResponse(
                {"bindings": [], "setup_required": setup_required}, headers=CACHE_HEADERS
            )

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
    if not local:
        from api.app.scheduled_extraction import scheduled_routes

        app.include_router(scheduled_routes(getattr(workspace, "mail_import", None)))
    install_request_identity(app)
    return app


def hosted_app() -> FastAPI:
    if os.environ.get("ERP_GOOGLE_CONTACTS_CONNECTOR_ENABLED") != "1":
        return create_app()
    from src.runtime import HostedOAuthSetupRequired, MissingOAuthRegistration, services

    try:
        pilot, lifecycle, workspace = services(local=False)
    except (HostedOAuthSetupRequired, MissingOAuthRegistration):
        return create_app(setup_required="Ask your administrator to finish setting up Google Workspace for this environment.")
    return create_app(pilot, lifecycle=lifecycle, workspace=workspace)


app = hosted_app()
