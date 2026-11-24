"""Personal Google record selection and review in the embedded connector."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from src.capabilities import MANUAL_BINDINGS
from src.manual_import import Decision, Input, Kind, Start
from src.pilot import Principal


class Lookup(Input):
    resource: Literal["contacts", "interactions", "companies", "deals"]
    search: str = Field(default="", max_length=250)
    company_uid: UUID | None = None
    page: int = Field(default=0, ge=0)


def manual_routes(service, identity, owner):
    router = APIRouter(prefix="/record-import")

    @router.post("/selections/")
    def select(command: Start, caller: Principal = Depends(identity)):
        owner(caller, MANUAL_BINDINGS[command.kind], admit=True)
        try:
            return service.prepare(caller, command)
        except ValueError as exc:
            raise HTTPException(422, "Select a current Google record from its source.") from exc

    @router.get("/{kind}/")
    def listing(kind: Kind, after: UUID | None = None, caller: Principal = Depends(identity)):
        owner(caller, MANUAL_BINDINGS[kind], admit=True)
        return service.listing(caller, kind, after)

    @router.post("/{kind}/{uid}/options/")
    def options(kind: Kind, uid: UUID, command: Lookup, caller: Principal = Depends(identity)):
        owner(caller, MANUAL_BINDINGS[kind], admit=True)
        return service.peer(
            service.load(caller, kind, uid),
            "options",
            **command.model_dump(mode="json", exclude_none=True),
        )

    @router.post("/{kind}/{uid}/resolve/")
    def resolve(kind: Kind, uid: UUID, command: Decision, caller: Principal = Depends(identity)):
        owner(caller, MANUAL_BINDINGS[kind], admit=True)
        try:
            return service.decide(caller, kind, uid, command)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    return router
