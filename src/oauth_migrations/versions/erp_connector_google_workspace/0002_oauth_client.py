"""Add the private, application-encrypted Google OAuth client registration."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "erp_connector_google_workspace__oauth_client",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("client_secret", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.String(2048), nullable=False),
        sa.UniqueConstraint("environment_uid", "installation_uid"),
    )


def downgrade():
    raise RuntimeError(
        "Retire consent and credential access before removing the private registration"
    )
