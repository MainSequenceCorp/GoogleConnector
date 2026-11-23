"""Stable Settings bindings and the Google scopes they authorize."""

CONTACTS_BINDING = "crm.google-contacts"
GMAIL_BINDING = "crm.google-gmail"
CALENDAR_BINDING = "crm.google-calendar"
ACCOUNT_BINDING = "google-workspace.account"

CONTACTS_SCOPE = "https://www.googleapis.com/auth/contacts.readonly"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
CALENDAR_LIST_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"

REQUIRED_SCOPES = {
    CONTACTS_BINDING: CONTACTS_SCOPE,
    GMAIL_BINDING: GMAIL_SCOPE,
    CALENDAR_BINDING: CALENDAR_SCOPE,
}
SOURCES = {
    CONTACTS_BINDING: "contacts",
    GMAIL_BINDING: "gmail",
    CALENDAR_BINDING: "calendar",
}
SUPPORTED_SCOPES = frozenset({*REQUIRED_SCOPES.values(), CALENDAR_LIST_SCOPE})


def granted_scopes(row: dict) -> frozenset[str]:
    """A migrated Contacts-only row has no explicit scope document."""
    scopes = row.get("granted_scopes")
    return (
        frozenset(scopes.split()) & SUPPORTED_SCOPES
        if scopes is not None
        else frozenset({CONTACTS_SCOPE})
        if row.get("generation", 0)
        else frozenset()
    )


def required_scopes(binding: str) -> frozenset[str]:
    if binding == ACCOUNT_BINDING:
        return frozenset()
    return frozenset({REQUIRED_SCOPES[binding]})


def requested_scopes(binding: str, existing: frozenset[str]) -> tuple[str, ...]:
    desired = set(existing) | required_scopes(binding)
    if binding == CALENDAR_BINDING:
        desired.add(CALENDAR_LIST_SCOPE)
    # Keep the Contacts-only consent URL byte-for-byte compatible with the pilot.
    return tuple(sorted(desired))
