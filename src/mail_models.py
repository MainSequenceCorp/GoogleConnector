"""Historical installation-wide model profiles retained for pre-ADR-0006 reviews."""

from uuid import UUID

from pydantic import BaseModel

from src.oauth_models import MailExtractionJobConfig, MailModelProfile

profiles = MailModelProfile.__table__
settings = MailExtractionJobConfig.__table__


class HistoricalModelProfile(BaseModel):
    uid: UUID
    provider: str
    model: str
    thinking_level: str


def historical_profile(oauth_store, uid):
    row = oauth_store.query(profiles, uid=uid)
    return HistoricalModelProfile.model_validate(row) if row else None
