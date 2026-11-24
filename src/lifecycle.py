"""Owner consent and durable coordination of CRM grant closure."""

import hashlib
import json
import secrets
from dataclasses import replace
from time import time
from uuid import UUID, uuid4

from src.capabilities import (
    ACCOUNT_BINDING,
    CONTACTS_BINDING,
    CONTACTS_SCOPE,
    SOURCES,
    WORKSPACE_READ_PERMISSIONS,
    granted_scopes,
    requested_scopes,
    required_scopes,
)
from src.google_oauth import GoogleOAuth, GrantRevoked, OAuthUnavailable
from src.oauth_store import LifecycleConflict, OAuthStore, attempt, connection
from src.pilot import AdmissionDenied, Binding, Grant, account_key


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class OAuthLifecycle:
    def __init__(
        self,
        binding: Binding,
        store: OAuthStore,
        google: GoogleOAuth,
        peers,
        clock=time,
    ):
        self.binding = binding
        self.store = store
        self.google = google
        self.peers = peers
        self.clock = clock

    @staticmethod
    def summary(row):
        scopes = granted_scopes(row) if row["status"] == "connected" else frozenset()
        return {
            "uid": row["uid"],
            "status": "disconnect_pending"
            if row["status"] in {"closing", "revoking"}
            else row["status"],
            "display_email": row["display_email"],
            "generation": row["generation"],
            "revocation_status": row["revocation_status"],
            "granted_sources": [
                source for key, source in SOURCES.items()
                if required_scopes(key) <= scopes
            ],
            "missing_permissions": [name for name, scope in WORKSPACE_READ_PERMISSIONS.items() if scope not in scopes],
        }

    def _matches_destination(self, row: dict, binding: Binding) -> bool:
        return (
            str(binding.destination_release_uid) == row["destination_release_uid"]
            and self.peers.crm_local_origin == row["destination_local_origin"]
        )

    def _can_authorize(self, row: dict) -> bool:
        return row["status"] == "disconnected" or (
            row["status"] == "connected" and self._matches_destination(row, self.binding)
        )

    def start(self, actor: UUID, binding: str = CONTACTS_BINDING) -> dict:
        row = self.store.get_connection(actor)
        if row is None:
            self.store.create_connection(actor, uuid4())
            row = self.store.get_connection(actor)
        if not self._can_authorize(row):
            raise LifecycleConflict("Disconnect the existing Google grant before adding access")
        existing = granted_scopes(row) if row["status"] == "connected" else frozenset()
        requested = requested_scopes(binding, existing)
        if row["status"] == "connected" and set(requested) <= existing:
            raise LifecycleConflict("The current Google account already granted this access")
        state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        attempt_uid = uuid4()
        self.store.create_attempt(
            row,
            uid=attempt_uid,
            binding=binding,
            state_hash=digest(state),
            nonce=nonce,
            expires_at=int(self.clock()) + 600,
            status="waiting",
            private_state=json.dumps({"verifier": verifier, "scopes": requested}),
        )
        return {
            "attempt_uid": attempt_uid,
            "authorization_url": self.google.url(state, verifier, nonce, requested),
            "expires_in_seconds": 600,
        }

    def callback(self, state: str | None, code: str | None, error: str | None) -> bool:
        if not state or len(state) > 128:
            return False
        row = self.store.by_state(digest(state))
        if not row or row["status"] != "waiting" or row["expires_at"] <= self.clock():
            return False
        try:
            self.store.update_attempt(row, status="exchanging")
        except LifecycleConflict:
            return False
        row["status"] = "exchanging"
        try:
            if error or not code or len(code) > 4096:
                raise OAuthUnavailable("Google consent did not complete")
            active = self.store.get_connection(UUID(row["actor_uid"]))
            binding = row["binding"] or CONTACTS_BINDING
            if (
                not active
                or active["version"] != row["expected_version"]
                or active["uid"] != row["connection_uid"]
                or not self._can_authorize(active)
                or (
                    binding != ACCOUNT_BINDING
                    and not self.peers.may_use(
                        replace(self.binding, key=binding), UUID(row["actor_uid"])
                    )
                )
            ):
                raise OAuthUnavailable("Consent no longer matches the connection")
            existing = granted_scopes(active) if active["status"] == "connected" else frozenset()
            private_state = self.store.private_value(attempt, row, "private_state")
            if private_state.startswith("{"):
                request = json.loads(private_state)
                verifier, desired = request["verifier"], set(request["scopes"])
            else:
                # Older attempts stored only the PKCE verifier. Account sign-in requested identity only.
                verifier = private_state
                desired = existing if binding == ACCOUNT_BINDING else set(requested_scopes(binding, existing))
            result = self.google.exchange(code, verifier, row["nonce"], existing | required_scopes(binding))
            if active["status"] == "connected" and result["subject"] != active["subject"]:
                raise OAuthUnavailable("Use the currently connected Google account to add access")
            result["scopes"] = sorted(desired & set(result["scopes"]))
            self.store.update_attempt(
                row,
                status="ready",
                private_state=json.dumps(result, separators=(",", ":")),
            )
        except (OAuthUnavailable, LifecycleConflict):
            try:
                self.store.update_attempt(row, status="failed", private_state=None)
            except LifecycleConflict:
                pass
            return False
        return True

    def attempt_status(
        self, actor: UUID, uid: UUID, binding: str = CONTACTS_BINDING
    ) -> dict:
        row = self.store.get_attempt(actor, uid)
        if not row or (row["binding"] or CONTACTS_BINDING) != binding:
            raise AdmissionDenied("Google authorization attempt was not found")
        status = row["status"]
        if status not in {"completed", "failed"} and row["expires_at"] <= self.clock():
            status = "expired"
        return {"status": "waiting" if status == "exchanging" else status}

    def complete(
        self, actor: UUID, uid: UUID, binding: str = CONTACTS_BINDING
    ) -> dict:
        consent = self.store.get_attempt(actor, uid)
        row = self.store.get_connection(actor)
        if (
            not consent
            or not row
            or consent["status"] != "ready"
            or consent["expires_at"] <= self.clock()
            or not self._can_authorize(row)
            or (consent["binding"] or CONTACTS_BINDING) != binding
            or row["uid"] != consent["connection_uid"]
            or row["version"] != consent["expected_version"]
        ):
            raise LifecycleConflict(
                "Google authorization expired or the connection changed"
            )
        pending = json.loads(
            self.store.private_value(attempt, consent, "private_state")
        )
        updated = self.store.activate(
            row,
            consent,
            status="connected",
            generation=row["generation"] + int(row["status"] == "disconnected"),
            granted_scopes=" ".join(pending.get("scopes", [CONTACTS_SCOPE])),
            subject=pending["subject"],
            display_email=pending["display_email"],
            refresh_token=pending["refresh_token"],
            destination_release_uid=self.binding.destination_release_uid,
            destination_local_origin=self.peers.crm_local_origin,
            revocation_status=None,
            revoke_after=None,
            **({"fence_bindings": ""} if row["status"] == "disconnected" else {}),
        )
        return self.summary(updated)

    def connections(self, actor: UUID) -> list[dict]:
        row = self.store.get_connection(actor)
        return [self.summary(row)] if row and row["generation"] else []

    def active_grant(self, binding: Binding, actor: UUID) -> Grant | None:
        row = self.store.get_connection(actor)
        if (
            not row
            or row["status"] != "connected"
            or not self._matches_destination(row, binding)
        ):
            return None
        return Grant(
            connection_uid=UUID(row["uid"]),
            subject=row["subject"],
            generation=row["generation"],
            scopes=granted_scopes(row),
            display_email=row["display_email"],
        )

    def refresh(
        self, actor: UUID, grant: Grant, scope: str = CONTACTS_SCOPE
    ) -> str:
        row = self.store.get_connection(actor)
        if (
            not row
            or row["status"] != "connected"
            or not self._matches_destination(row, self.binding)
            or UUID(row["uid"]) != grant.connection_uid
            or row["generation"] != grant.generation
            or row["subject"] != grant.subject
            or scope not in granted_scopes(row)
        ):
            raise AdmissionDenied("The Google grant changed or required access is unavailable")
        try:
            return self.google.refresh(
                self.store.private_value(connection, row, "refresh_token"),
                frozenset({scope}),
            )
        except GrantRevoked:
            try:
                revoked = self.store.update_connection(
                    row,
                    status="closing",
                    revocation_status="pending",
                )
                self._finish_close(actor, revoked)
            except LifecycleConflict:
                pass
            raise AdmissionDenied(
                "Google access expired; reconnect the account"
            ) from None

    def open_fence(
        self, actor: UUID, grant: Grant, binding: str = CONTACTS_BINDING
    ) -> bool:
        row = self.store.get_connection(actor)
        if (
            not row
            or row["status"] != "connected"
            or not self._matches_destination(row, self.binding)
            or UUID(row["uid"]) != grant.connection_uid
            or row["generation"] != grant.generation
            or row["subject"] != grant.subject
            or not required_scopes(binding) <= granted_scopes(row)
        ):
            return False
        self.store.remember_fence(row, binding)
        return self._fence(actor, row, "open", binding)

    def _fence(self, actor: UUID, row: dict, action: str, binding: str) -> bool:
        return self.peers.fence(
            release_uid=UUID(row["destination_release_uid"]),
            local_origin=row["destination_local_origin"],
            data={
                "action": action,
                "binding": binding,
                "installation_uid": str(self.binding.installation_uid),
                "connection_uid": row["uid"],
                "actor_uid": str(actor),
                "account_key": account_key(actor, row["subject"]),
                "generation": row["generation"],
            },
        )

    def disconnect(self, actor: UUID, uid: UUID) -> dict:
        row = self.store.get_connection(actor)
        if not row or row["uid"] != str(uid):
            raise AdmissionDenied("Google connection was not found")
        if row["status"] == "disconnected":
            # An explicit cancellation also invalidates older pending OAuth attempts.
            row = self.store.update_connection(row, status="disconnected")
        elif row["status"] == "connected":
            row = self.store.update_connection(
                row, status="closing", revocation_status="pending"
            )
        return self.summary(self._finish_close(actor, row))

    def _finish_close(self, actor: UUID, row: dict) -> dict:
        if row["status"] == "closing":
            closed = [
                self._fence(actor, row, "close", binding)
                for binding in row["fence_bindings"].split()
            ]
            if not all(closed):
                return row
            row = self.store.update_connection(row, status="revoking", revoke_after=0)
        if row["status"] != "revoking" or row["revoke_after"] > self.clock():
            return row
        # The lease outlasts the bounded Google request. An interrupted process
        # leaves closed ERP fences and can retry the exact old grant.
        row = self.store.update_connection(row, revoke_after=int(self.clock()) + 60)
        refresh = self.store.private_value(connection, row, "refresh_token")
        revoked = self.google.revoke(refresh) if refresh else False
        return self.store.update_connection(
            row,
            status="disconnected",
            refresh_token=None,
            revoke_after=None,
            revocation_status="revoked" if revoked else "failed",
        )
