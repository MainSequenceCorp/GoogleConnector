"""Normalized Google acquisition and reviewed evidence contracts."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.contacts import ContactCandidate


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    binding: str = Field(min_length=1, max_length=128)
    page_token: str | None = Field(default=None, max_length=1024)


class CalendarCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    external_id: str = Field(min_length=1, max_length=1024)
    source: Literal["calendar"] = "calendar"
    subject: str = Field(min_length=1, max_length=255)
    scheduled_at: AwareDatetime
    end_at: AwareDatetime | None = None
    time_zone: str | None = Field(default=None, max_length=100)
    organizer: str | None = Field(default=None, max_length=320)
    attendees: list[Annotated[str, Field(max_length=320)] | None] = Field(max_length=99)
    attendees_omitted: bool
    status: Literal["planned", "cancelled"]


Candidate = ContactCandidate | CalendarCandidate
