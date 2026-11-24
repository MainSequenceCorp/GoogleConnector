"""Stable Settings bindings and the Google scopes they authorize."""

from erp_mail_contracts.commands import WORKFLOW_CLASSES

PEOPLE_BINDING = "google-workspace.base.people-import"
CONTACTS_BINDING = "crm.google-contacts"
GMAIL_BINDING = "crm.google-gmail"
CALENDAR_BINDING = "crm.google-calendar"
MANUAL_BINDINGS = {"contact": CONTACTS_BINDING, "correspondent": GMAIL_BINDING,
                   "event": CALENDAR_BINDING, "message": GMAIL_BINDING}
ACCOUNT_BINDING = "google-workspace.account"

CONTACTS_SCOPE = "https://www.googleapis.com/auth/contacts.readonly"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
CALENDAR_LIST_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"

REQUIRED_SCOPES = {
    **dict.fromkeys(WORKFLOW_CLASSES, GMAIL_SCOPE),
    CONTACTS_BINDING: CONTACTS_SCOPE,
    PEOPLE_BINDING: CONTACTS_SCOPE,
    GMAIL_BINDING: GMAIL_SCOPE,
    CALENDAR_BINDING: CALENDAR_SCOPE,
}
SOURCES = {
    CONTACTS_BINDING: "contacts",
    GMAIL_BINDING: "gmail",
    CALENDAR_BINDING: "calendar",
}
WORKSPACE_READ_PERMISSIONS = {
    "contacts": CONTACTS_SCOPE,
    "gmail": GMAIL_SCOPE,
    "calendar_list": CALENDAR_LIST_SCOPE,
    "calendar_events": CALENDAR_SCOPE,
}
SUPPORTED_SCOPES = frozenset(WORKSPACE_READ_PERMISSIONS.values())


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
    if binding == ACCOUNT_BINDING:
        return tuple(sorted(SUPPORTED_SCOPES))
    desired = set(existing) | required_scopes(binding)
    if binding == CALENDAR_BINDING:
        desired.add(CALENDAR_LIST_SCOPE)
    return tuple(sorted(desired))
