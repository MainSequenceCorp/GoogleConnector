"""Connector-owned OAuth grant and authorization attempt contracts."""

from uuid import UUID

from metatables import PlatformManagedMetaTable, schema_table_name
from metatables.encryption import EncryptedString
from sqlalchemy import BigInteger, CheckConstraint, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMESPACE = "erp-connector-google-workspace"
KEY_SECRET = "GOOGLE_CONNECTOR_DATA_KEY"


class Base(DeclarativeBase):
    pass


def describe(label, description):
    return {"label": label, "description": description}


class Connection(PlatformManagedMetaTable, Base):
    __tablename__ = schema_table_name("erp_connector_google_workspace", "connection")
    __metatable_identifier__ = "erp_connector_google_workspace.connection"
    __metatable_namespace__ = NAMESPACE
    __metatable_description__ = (
        "One person's Google Workspace connection in an ERP connector installation. "
        "Tracks verified scopes, consent generation and closure of destination writes."
    )
    __metatable_labels__ = ["integration", "google-workspace", "oauth"]
    __table_args__ = (
        UniqueConstraint("environment_uid", "installation_uid", "actor_uid"),
        CheckConstraint("generation >= 0 AND version >= 1"),
        CheckConstraint(
            "status IN ('connected', 'closing', 'revoking', 'disconnected')"
        ),
    )

    uid: Mapped[UUID] = mapped_column(
        primary_key=True,
        info=describe(
            "Connection UID",
            "Stable connection identity shared with the approved destination.",
        ),
    )
    environment_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Environment", "Verified ERP Environment that owns the installation."
        )
    )
    installation_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Installation", "Configured connector instance in the Environment."
        )
    )
    actor_uid: Mapped[UUID] = mapped_column(
        info=describe("Owner", "Main Sequence person who authorized Google Workspace access.")
    )
    generation: Mapped[int] = mapped_column(
        info=describe("Grant generation", "Increases on every newly authorized grant.")
    )
    version: Mapped[int] = mapped_column(
        info=describe(
            "Version",
            "Orders connection status changes and concurrent consent attempts.",
        )
    )
    status: Mapped[str] = mapped_column(
        String(16),
        info=describe(
            "Connection status", "Current source access and disconnect progress."
        ),
    )
    subject: Mapped[str | None] = mapped_column(
        String(255),
        info=describe(
            "Google account identity",
            "Stable Google subject from the verified consent.",
        ),
    )
    display_email: Mapped[str | None] = mapped_column(
        String(320),
        info=describe("Google account email", "Label shown to the connected person."),
    )
    granted_scopes: Mapped[str | None] = mapped_column(
        String(1024),
        info=describe(
            "Google scopes",
            "Space-separated Google API scopes confirmed by the token exchange.",
        ),
    )
    refresh_token: Mapped[str | None] = mapped_column(
        EncryptedString(secret=KEY_SECRET),
        info=describe("Offline access", "Application-encrypted Google refresh grant."),
    )
    destination_release_uid: Mapped[UUID | None] = mapped_column(
        info=describe(
            "Destination release",
            "Exact CRM target that may need to acknowledge closure.",
        )
    )
    destination_local_origin: Mapped[str | None] = mapped_column(
        String(160),
        info=describe(
            "Local destination",
            "Approved loopback target for local connector verification.",
        ),
    )
    revocation_status: Mapped[str | None] = mapped_column(
        String(16),
        info=describe(
            "Google revocation status",
            "Last result of the separate upstream revocation.",
        ),
    )
    revoke_after: Mapped[int | None] = mapped_column(
        BigInteger,
        info=describe(
            "Revocation retry time",
            "UTC Unix second when an interrupted attempt may resume.",
        ),
    )


class OAuthAttempt(PlatformManagedMetaTable, Base):
    __tablename__ = schema_table_name("erp_connector_google_workspace", "oauth_attempt")
    __metatable_identifier__ = "erp_connector_google_workspace.oauth_attempt"
    __metatable_namespace__ = NAMESPACE
    __metatable_description__ = (
        "One time-limited request for Google Workspace consent by a person. "
        "Tracks a verified callback until the person completes the connection in ERP Settings."
    )
    __metatable_labels__ = ["integration", "google-workspace", "consent"]

    uid: Mapped[UUID] = mapped_column(
        primary_key=True,
        info=describe(
            "Attempt UID",
            "Identity used to check the owner-authorized consent outcome.",
        ),
    )
    environment_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Environment", "Verified ERP Environment where consent was initiated."
        )
    )
    installation_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Installation", "Connector installation for this consent attempt."
        )
    )
    actor_uid: Mapped[UUID] = mapped_column(
        info=describe("Owner", "Main Sequence person who began the request.")
    )
    connection_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Connection UID",
            "Connection that would receive the newly authorized grant.",
        )
    )
    binding: Mapped[str | None] = mapped_column(
        String(128),
        info=describe(
            "Settings binding",
            "Workflow activated by the person who began the authorization.",
        ),
    )
    expected_version: Mapped[int] = mapped_column(
        info=describe(
            "Expected connection version",
            "Connection state observed when consent began.",
        )
    )
    state_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        info=describe(
            "OAuth state fingerprint", "One-time callback correlation value."
        ),
    )
    nonce: Mapped[str] = mapped_column(
        String(128),
        info=describe(
            "Identity challenge", "Challenge checked against the Google ID token."
        ),
    )
    expires_at: Mapped[int] = mapped_column(
        BigInteger,
        info=describe(
            "Consent expiry", "UTC Unix second when the attempt stops being usable."
        ),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        info=describe(
            "Consent status", "Waiting, exchanging, ready, failed, or completed."
        ),
    )
    private_state: Mapped[str | None] = mapped_column(
        EncryptedString(secret=KEY_SECRET),
        info=describe(
            "Consent exchange data",
            "Application-encrypted verifier or pending OAuth grant.",
        ),
    )


class OAuthClient(PlatformManagedMetaTable, Base):
    __tablename__ = schema_table_name("erp_connector_google_workspace", "oauth_client")
    __metatable_identifier__ = "erp_connector_google_workspace.oauth_client"
    __metatable_namespace__ = NAMESPACE
    __metatable_description__ = (
        "One private Google OAuth application registration for an ERP connector installation. "
        "Provides server credential material and the approved callback for Google Contacts consent."
    )
    __metatable_labels__ = ["integration", "google-contacts", "oauth-application"]
    __table_args__ = (UniqueConstraint("environment_uid", "installation_uid"),)

    uid: Mapped[UUID] = mapped_column(
        primary_key=True,
        info=describe(
            "OAuth client UID",
            "Stable identity of the connector's OAuth application registration.",
        ),
    )
    environment_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Environment", "Verified ERP Environment that owns this registration."
        )
    )
    installation_uid: Mapped[UUID] = mapped_column(
        info=describe(
            "Installation", "Connector instance permitted to use the OAuth application."
        )
    )
    client_id: Mapped[str] = mapped_column(
        EncryptedString(secret=KEY_SECRET),
        info=describe(
            "OAuth client identifier",
            "Application-encrypted identifier assigned by Google.",
        ),
    )
    client_secret: Mapped[str] = mapped_column(
        EncryptedString(secret=KEY_SECRET),
        info=describe(
            "OAuth client secret",
            "Application-encrypted secret used for server token exchanges.",
        ),
    )
    redirect_uri: Mapped[str] = mapped_column(
        String(2048),
        info=describe(
            "Callback URI",
            "Exact callback URI approved for the registration in Google Cloud.",
        ),
    )


MODELS = (Connection, OAuthAttempt, OAuthClient)
