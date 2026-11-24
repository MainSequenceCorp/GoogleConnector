"""Mailbox-owner settings for scheduled and manual email imports."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from src.mail_schedule import daily_time_utc
from src.mail_subscription import ProviderChoice
from src.pilot import Principal


class SelectModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_profile_uid: UUID | None = None
    choice: ProviderChoice | None = None
    expected_version: int = Field(ge=0)


def settings_routes(settings, identity, authorize_owner=None):
    router = APIRouter(prefix="/mail-import/job")

    def owner(caller: Principal = Depends(identity)):
        if caller.environment_uid != settings.store.environment_uid:
            raise HTTPException(403, "Email import settings belong to another Environment.")
        return authorize_owner(caller) if authorize_owner else caller.actor_uid

    @router.get("/")
    def configuration(actor: UUID = Depends(owner)):
        version, profile = settings.current(actor)
        return {
            "owner_uid": str(actor),
            "environment_uid": str(settings.store.environment_uid),
            "version": version,
            "model_profile": profile.public() if profile else None,
            "daily_time_utc": daily_time_utc(),
        }

    @router.get("/models/")
    def options(search: str = Query("", max_length=180), actor: UUID = Depends(owner)):
        matches = [
            choice.public()
            for choice in settings.options(actor)
            if search.strip().casefold() in choice.display_name.casefold()
        ]
        return {"items": matches[:50], "more": len(matches) > 50}

    @router.put("/")
    def save(command: SelectModel, actor: UUID = Depends(owner)):
        try:
            settings.select(
                actor,
                command.model_profile_uid,
                command.expected_version,
                choice=command.choice,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return configuration(actor)

    return router
