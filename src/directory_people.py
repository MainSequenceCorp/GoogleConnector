"""Remember the owner's choice when copying a Google contact to Business Directory."""

from uuid import uuid5

from src.oauth_store import LifecycleConflict


def copy_to_directory(store, peers, actor, grant, scope, claim, command):
    parent = uuid5(scope, "people/" + claim.account_key)
    uid = uuid5(parent, claim.external_id)
    choice = {
        "selected_uid": str(command.selected_uid) if command.selected_uid else None,
        "matches_revision": command.matches_revision,
    }
    receipt = store.get(actor, uid)
    if not receipt:
        try:
            receipt = store.create(actor, parent, uid, "person_adding", choice, grant=grant)
        except LifecycleConflict:
            receipt = store.get(actor, uid)
            if not receipt:
                raise

    if receipt["status"] == "person_ready":
        receipt = store.save(receipt, "person_adding", choice, grant=grant)
    saved_uid = receipt["data"].get("person_uid")
    if not saved_uid:
        # Retry the recorded decision after a lost response. Two tabs cannot
        # select different destinations for the same contact concurrently.
        if command.matches_revision and receipt["data"] != choice:
            raise LifecycleConflict("Another choice is in progress. Check this contact again.")
        choice = receipt["data"]

    candidate = command.candidate
    response = peers.add_directory_person(
        {
            "actor_uid": str(actor),
            "installation_uid": str(scope),
            "binding_generation": grant.binding_generation,
            "account_key": claim.account_key,
            "external_id": claim.external_id,
            "saved_person_uid": saved_uid,
            **choice,
            "person": {
                "kind": "person",
                "name": " ".join(filter(None, (candidate.first_name, candidate.last_name)))
                or candidate.email,
                "identity": {"first_name": candidate.first_name, "last_name": candidate.last_name},
                "emails": candidate.emails,
                "phones": candidate.phones,
            },
        }
    )
    if saved_uid:
        return response
    person_uid = response.get("uid")
    status, data = (
        ("person_added", {"person_uid": person_uid}) if person_uid else ("person_ready", {})
    )
    try:
        store.save(receipt, status, data, grant=grant)
    except LifecycleConflict:
        latest = store.get(actor, uid)
        if not latest or latest["status"] != status or latest["data"] != data:
            raise
    return response
