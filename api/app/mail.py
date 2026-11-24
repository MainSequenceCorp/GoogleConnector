"""Authorized mailbox-owner controls for import enrollment and exception resolution."""

from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from erp_mail_contracts import FINANCE_MAIL, VERSION, Strict
from erp_mail_contracts.commands import WORKFLOW_CLASSES
from erp_mail_contracts.registry import CATALOGUE, binding_for
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from src.capabilities import ACCOUNT_BINDING
from src.mail_labels import InvalidRule, OwnerLabelRules, RuleChange
from src.mail_schedule import Frequency
from src.pilot import Principal


class Enrollment(Strict):
    enabled: bool
    start: date
    allow_pdf: bool = False
    processor: str
    model_profile_uid: UUID | None = None
    frequency: Frequency = "daily"


class ScheduleChange(Strict):
    frequency: Frequency
    expected_revision: UUID | None


class Resolution(Strict):
    version: int = Field(ge=1)
    answers: dict[str, Annotated[str, Field(max_length=12000)]] = Field(
        default_factory=dict, max_length=800
    )
    dismiss: bool = False


Stream = Literal["inbox", "sent"]


def mail_routes(service, identity, owner, require_job=None):
    router = APIRouter(prefix="/mail-import")

    def require_daily():
        if service.job_settings is not None and not service.job_settings.scheduled_available:
            raise HTTPException(503, "Daily imports require a verified mailbox extraction Agent in this Environment.")
        if require_job:
            require_job()

    def label_settings(caller, stream):
        return OwnerLabelRules(service, owner(caller, ACCOUNT_BINDING), stream)

    @router.get("/label-rules/options/")
    def label_options(stream: Stream, caller: Principal = Depends(identity)):
        return label_settings(caller, stream).options()

    @router.get("/label-rules/")
    def label_rules(stream: Stream, caller: Principal = Depends(identity)):
        return label_settings(caller, stream).get()

    @router.put("/label-rules/")
    def save_label_rules(data: RuleChange, stream: Stream, caller: Principal = Depends(identity)):
        try:
            return label_settings(caller, stream).replace(data)
        except InvalidRule as exc:
            raise HTTPException(422, {"field": exc.path, "message": str(exc)}) from exc

    @router.get("/concepts/")
    def concepts(
        caller: Principal = Depends(identity),
        stream: Stream = "inbox",
        binding: str = FINANCE_MAIL,
        classification: str | None = None,
    ):
        owner(caller, binding)
        if classification:
            try:
                concept = binding_for(stream, classification)
            except ValueError:
                raise HTTPException(404, "Unknown classification for this stream") from None
            return {
                "version": VERSION,
                "stream": stream,
                "classification": concept.key,
                "schema": concept.assertion_type().model_json_schema(),
            }
        return {
            "version": VERSION,
            "stream": stream,
            "items": [
                {
                    "classification": concept.key,
                    "owner": concept.module + "." + concept.owner,
                    "extraction": concept.kind,
                    "workflow": next(
                        (
                            key
                            for key, streams in WORKFLOW_CLASSES.items()
                            if concept.key in streams[stream]
                        ),
                        None,
                    ),
                }
                for concept in CATALOGUE.values()
                if stream in concept.streams
            ],
        }

    @router.get("/enrollment/")
    def status(
        caller: Principal = Depends(identity), stream: Stream = "inbox", binding: str = FINANCE_MAIL
    ):
        actor = owner(caller, binding)
        return service.for_binding(binding).for_stream(stream, actor).status(actor)

    @router.put("/enrollment/")
    def enroll(
        data: Enrollment,
        caller: Principal = Depends(identity),
        stream: Stream = "inbox",
        binding: str = FINANCE_MAIL,
    ):
        actor = owner(caller, binding)
        target = service.for_binding(binding).for_stream(stream, actor)
        selected_uid = str(data.model_profile_uid) if data.model_profile_uid else None
        if data.enabled and (
            target.processor != data.processor or target.model_profile_uid != selected_uid
        ):
            raise HTTPException(409, "The analysis model changed. Reopen this import to review the current model.")
        if data.enabled and data.frequency != "off":
            require_daily()
        try:
            return target.setup(
                actor,
                int(
                    datetime.combine(
                        data.start, datetime.min.time(), tzinfo=timezone.utc
                    ).timestamp()
                ),
                data.allow_pdf,
                data.enabled,
                data.frequency,
            )
        except ValueError as exc:
            raise HTTPException(422, "Invalid enrollment start date") from exc

    @router.put("/schedule/")
    def schedule(
        data: ScheduleChange,
        caller: Principal = Depends(identity),
        stream: Stream = "inbox",
        binding: str = FINANCE_MAIL,
    ):
        actor = owner(caller, binding)
        if data.frequency != "off":
            require_daily()
        return (
            service.for_binding(binding)
            .for_stream(stream, actor)
            .change_schedule(
                actor,
                data.frequency,
                str(data.expected_revision) if data.expected_revision else None,
            )
        )

    @router.post("/run/")
    def run(
        caller: Principal = Depends(identity), stream: Stream = "inbox", binding: str = FINANCE_MAIL
    ):
        actor = owner(caller, binding)
        return service.for_binding(binding).for_stream(stream, actor).run_page(actor)

    @router.get("/activity/")
    def activity(
        after: UUID | None = None,
        caller: Principal = Depends(identity),
        stream: Stream = "inbox",
        binding: str = FINANCE_MAIL,
    ):
        actor = owner(caller, binding)
        return (
            service.for_binding(binding).for_stream(stream, actor).activity(actor, after)
        )

    @router.get("/reviews/")
    def reviews(
        after: UUID | None = None,
        caller: Principal = Depends(identity),
        stream: Stream = "inbox",
        binding: str = FINANCE_MAIL,
    ):
        actor = owner(caller, binding)
        return (
            service.for_binding(binding).for_stream(stream, actor).listing(actor, after)
        )

    @router.post("/reviews/{uid}/resolve/")
    def resolve(
        uid: UUID,
        data: Resolution,
        caller: Principal = Depends(identity),
        stream: Stream = "inbox",
        binding: str = FINANCE_MAIL,
    ):
        actor = owner(caller, binding)
        try:
            return (
                service.for_binding(binding)
                .for_stream(stream, actor)
                .resolve(actor, uid, data.version, data.answers, data.dismiss)
            )
        except ValueError as exc:
            raise HTTPException(422, "Check the answers for the open review issues") from exc

    return router
