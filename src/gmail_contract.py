"""Typed and bounded Gmail read requests and normalized messages."""

from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from src.pilot_contract import PreviewInput

GmailIdentifier = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[a-zA-Z0-9_-]+$")]
AccountKey = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Version = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Address(StrictModel):
    email: EmailStr
    name: str | None = Field(default=None, max_length=255)


class MessageFields(StrictModel):
    sender: Address
    to: list[Address] = Field(default_factory=list, max_length=100)
    cc: list[Address] = Field(default_factory=list, max_length=100)
    subject: str = Field(max_length=2000)
    sent_at: AwareDatetime | None = None
    body_text: str = Field(max_length=100000)
    body_state: Literal["complete", "unavailable"] = "complete"
    original_url: str = Field(max_length=2048)

    @field_validator("subject", "body_text")
    @classmethod
    def no_nul(cls, value):
        if "\0" in value:
            raise ValueError("Email text contains NUL")
        return value


class GmailSearch(StrictModel):
    query: str = Field(min_length=1, max_length=200)
    time_min: AwareDatetime
    time_max: AwareDatetime
    page_token: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def bounded(self):
        if (
            not self.query.strip()
            or self.time_max <= self.time_min
            or self.time_max - self.time_min > timedelta(days=90)
        ):
            raise ValueError("Choose a Gmail query and date range of at most 90 days")
        return self


class GmailCorrespondents(PreviewInput):
    gmail_query: str = Field(min_length=1, max_length=200)
    time_min: AwareDatetime
    time_max: AwareDatetime

    @model_validator(mode="after")
    def bounded(self):
        self.search()
        return self

    def search(self):
        return GmailSearch(
            query=self.gmail_query,
            time_min=self.time_min,
            time_max=self.time_max,
            page_token=self.page_token,
        )


class EmailContext(StrictModel):
    contact_uid: UUID
    contact_version: Version
    company_uid: UUID | None = None
    company_version: Version | None = None
    deal_uid: UUID | None = None
    deal_version: Version | None = None
    lead_uid: UUID | None = None
    expected_lead_version: Version | None = None
    interaction_uid: UUID | None = None
    interaction_version: Version | None = None

    @model_validator(mode="after")
    def versioned(self):
        linked = (
            (self.company_uid, self.company_version),
            (self.deal_uid, self.deal_version),
            (self.lead_uid, self.expected_lead_version),
            (self.interaction_uid, self.interaction_version),
        )
        if any(bool(uid) != (version is not None) for uid, version in linked):
            raise ValueError("Review requires the current version of each selected CRM record")
        return self


class Reviewed(StrictModel):
    context: EmailContext
    audience: Literal["shared_crm_readers"]


class MessagePreview(Reviewed):
    message_id: GmailIdentifier


class ConversationPreview(MessagePreview):
    offset: int = Field(default=0, ge=0, le=1000, strict=True)


class MessageRedeem(Reviewed):
    preview_token: str = Field(min_length=32, max_length=16000)


class ConversationRedeem(Reviewed):
    review_token: str = Field(min_length=32, max_length=24000)
    message_ids: list[GmailIdentifier] = Field(min_length=1, max_length=25)

    @field_validator("message_ids")
    @classmethod
    def unique(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Select each message once")
        return value


class SyncSelection(StrictModel):
    selection_uid: UUID
    thread_id: GmailIdentifier
    account_key: AccountKey
    cutoff_ms: int = Field(strict=True, ge=0, le=2**63 - 1)
    selection_version: Version


class SyncMessage(SyncSelection):
    message_id: GmailIdentifier
