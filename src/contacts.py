"""Bounded Google People API reads for the Contacts pilot."""

from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field


class ContactCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    external_id: str = Field(min_length=1, max_length=512)
    source: Literal["contacts", "gmail"] = "contacts"
    first_name: str | None = Field(default=None, max_length=255)
    last_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=320)
    emails: list[Annotated[str, Field(max_length=320)]] = Field(default_factory=list, max_length=20)
    phones: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=20)


class ContactsPage(BaseModel):
    items: list[ContactCandidate] = Field(max_length=50)
    next_page_token: str | None = Field(default=None, max_length=1024)


class PeopleUnavailable(Exception):
    """Google returned an unavailable or invalid Contacts response."""


def values(person: dict, field: str, limit: int, *, email: bool = False) -> list[str]:
    result: list[str] = []
    records = person.get(field)
    if not isinstance(records, list):
        return result
    for entry in records:
        value = entry.get("value") if isinstance(entry, dict) else None
        if not isinstance(value, str):
            continue
        value = value.strip()
        if email:
            value = value.casefold() if "@" in value else ""
        if value and len(value) <= limit and value not in result:
            result.append(value)
        if len(result) == 20:
            break
    return result


def name_field(name: dict, field: str) -> str | None:
    value = name.get(field)
    return value.strip()[:255] or None if isinstance(value, str) else None


def candidate(person: object) -> ContactCandidate | None:
    if not isinstance(person, dict):
        return None
    identifier = person.get("resourceName")
    if not isinstance(identifier, str) or not identifier or len(identifier) > 505:
        return None
    names = person.get("names")
    name = names[0] if isinstance(names, list) and names and isinstance(names[0], dict) else {}
    first, last = name_field(name, "givenName"), name_field(name, "familyName")
    emails = values(person, "emailAddresses", 320, email=True)
    if not (first or last or emails):
        return None
    return ContactCandidate(
        external_id=f"people:{identifier}",
        first_name=first,
        last_name=last,
        email=emails[0] if emails else None,
        emails=emails,
        phones=values(person, "phoneNumbers", 100),
    )


class GooglePeopleContacts:
    url = "https://people.googleapis.com/v1/people/me/connections"

    def __init__(self, http: httpx.Client):
        self.http = http

    def page(self, access_token: str, page_token: str | None) -> ContactsPage:
        params = {
            "personFields": "names,emailAddresses,phoneNumbers,organizations",
            "pageSize": 50,
        }
        if page_token:
            params["pageToken"] = page_token
        try:
            result = self.http.get(
                self.url,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                follow_redirects=False,
                timeout=10,
            )
            result.raise_for_status()
            body = result.json()
            if not isinstance(body, dict):
                raise ValueError("Expected an object")
            connections = body.get("connections", [])
            if not isinstance(connections, list) or len(connections) > 50:
                raise ValueError("Invalid Contacts page")
            items = [item for person in connections if (item := candidate(person)) is not None]
            return ContactsPage(items=items, next_page_token=body.get("nextPageToken"))
        except (httpx.HTTPError, ValueError) as exc:
            raise PeopleUnavailable("Google Contacts could not be read") from exc
