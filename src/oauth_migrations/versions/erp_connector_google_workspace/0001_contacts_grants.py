"""Create the connector-owned Google Contacts grant and OAuth attempt tables."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "erp_connector_google_workspace__connection",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("actor_uid", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("subject", sa.String(255)),
        sa.Column("display_email", sa.String(320)),
        sa.Column("refresh_token", sa.Text()),
        sa.Column("destination_release_uid", sa.Uuid()),
        sa.Column("destination_local_origin", sa.String(160)),
        sa.Column("revocation_status", sa.String(16)),
        sa.Column("revoke_after", sa.BigInteger()),
        sa.UniqueConstraint("environment_uid", "installation_uid", "actor_uid"),
        sa.CheckConstraint("generation >= 0 AND version >= 1"),
        sa.CheckConstraint(
            "status IN ('connected', 'closing', 'revoking', 'disconnected')"
        ),
    )
    op.create_table(
        "erp_connector_google_workspace__oauth_attempt",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("actor_uid", sa.Uuid(), nullable=False),
        sa.Column("connection_uid", sa.Uuid(), nullable=False),
        sa.Column("expected_version", sa.Integer(), nullable=False),
        sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("nonce", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("private_state", sa.Text()),
    )


def downgrade():
    raise RuntimeError(
        "Export and close the private connector grants before retiring the tables"
    )
