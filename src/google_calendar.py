"""Google Calendar list and bounded event reads for the Calendar Interaction workflow."""

from datetime import timedelta
from urllib.parse import quote

import httpx
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, model_validator

from src.pilot_contract import CalendarCandidate, PreviewInput
from src.provider_http import ProviderReadError, google_json, page_token

ROOT = "https://www.googleapis.com/calendar/v3"
CAPABILITY = "calendar.events"


class CalendarPreview(PreviewInput):
    calendar_id: str = Field(min_length=1, max_length=512)
    time_min: AwareDatetime
    time_max: AwareDatetime

    @model_validator(mode="after")
    def bounded(self):
        if self.time_max <= self.time_min or self.time_max - self.time_min > timedelta(days=365):
            raise ValueError("Calendar preview range must be at most 365 days")
        return self


class CalendarPage(BaseModel):
    items: list[CalendarCandidate]
    next_page_token: str | None


def events(document: dict, calendar_id: str) -> list[CalendarCandidate]:
    result = []
    items = document.get("items") or []
    if not isinstance(items, list):
        raise ProviderReadError("Google returned invalid Calendar events")
    for event in items[:50]:
        if not isinstance(event, dict) or event.get("eventType", "default") not in {
            "default",
            "fromGmail",
        }:
            continue
        start, end = event.get("start") or {}, event.get("end") or {}
        organizer = event.get("organizer") or {}
        attendees = event.get("attendees") or []
        if (
            not isinstance(start, dict)
            or not isinstance(start.get("dateTime"), str)
            or not isinstance(attendees, list)
        ):
            continue
        event_id = event.get("id")
        if not isinstance(event_id, str) or not event_id:
            continue
        summary = event.get("summary")
        try:
            result.append(
                CalendarCandidate(
                    external_id=f"calendar:{calendar_id}:{event_id}",
                    subject=(summary.strip()[:255] if isinstance(summary, str) else "")
                    or "Calendar event",
                    scheduled_at=start["dateTime"],
                    end_at=end.get("dateTime") if isinstance(end, dict) else None,
                    time_zone=start.get("timeZone"),
                    organizer=organizer.get("email") if isinstance(organizer, dict) else None,
                    attendees=[
                        attendee.get("email")
                        for attendee in attendees[:99]
                        if isinstance(attendee, dict)
                    ],
                    attendees_omitted=bool(event.get("attendeesOmitted")) or len(attendees) > 99,
                    status="cancelled" if event.get("status") == "cancelled" else "planned",
                )
            )
        except ValidationError:
            continue
    return result


class GoogleCalendar:
    def __init__(self, http: httpx.Client):
        self.http = http

    def calendars(self, access: str, token: str | None) -> dict:
        document = google_json(
            self.http,
            ROOT + "/users/me/calendarList",
            access,
            {
                "maxResults": 100,
                "fields": "items(id,summary,primary),nextPageToken",
                **({"pageToken": token} if token else {}),
            },
        )
        items = []
        calendars = document.get("items") or []
        if not isinstance(calendars, list):
            raise ProviderReadError("Google returned an invalid Calendar list")
        for calendar in calendars[:100]:
            if not isinstance(calendar, dict):
                continue
            uid = calendar.get("id")
            if not isinstance(uid, str) or not 0 < len(uid) <= 512:
                continue
            summary = calendar.get("summary")
            items.append(
                {
                    "id": uid,
                    "summary": summary[:512] if isinstance(summary, str) else uid,
                    "primary": bool(calendar.get("primary")),
                }
            )
        return {"items": items, "next_page_token": page_token(document)}

    def page(self, access: str, query: CalendarPreview, _grant) -> CalendarPage:
        calendar_id = quote(query.calendar_id, safe="")
        # A dot segment can be normalized by the HTTP stack, even in a Google-owned URL.
        if calendar_id in {".", ".."}:
            raise ProviderReadError("Invalid calendar selection")
        document = google_json(
            self.http,
            f"{ROOT}/calendars/{calendar_id}/events",
            access,
            {
                "timeMin": query.time_min.isoformat(),
                "timeMax": query.time_max.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "showDeleted": "true",
                "maxResults": 50,
                **({"pageToken": query.page_token} if query.page_token else {}),
            },
        )
        return CalendarPage(
            items=events(document, query.calendar_id), next_page_token=page_token(document)
        )
