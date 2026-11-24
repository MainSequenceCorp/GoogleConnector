"""Persist immutable analysis models and the scoped Job configuration."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    profiles = "erp_connector_google_workspace__mail_model_profile"
    op.create_table(
        profiles,
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(180), nullable=False),
        sa.Column("thinking_level", sa.String(16), nullable=False),
        sa.UniqueConstraint("environment_uid", "installation_uid", "uid"),
    )
    op.create_table(
        "erp_connector_google_workspace__mail_job_config",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("model_profile_uid", sa.Uuid(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("environment_uid", "installation_uid"),
        sa.ForeignKeyConstraint(
            ["environment_uid", "installation_uid", "model_profile_uid"],
            [profiles + "." + key for key in ("environment_uid", "installation_uid", "uid")],
        ),
    )


def downgrade():
    raise RuntimeError("Retain configured model references through a forward migration")
