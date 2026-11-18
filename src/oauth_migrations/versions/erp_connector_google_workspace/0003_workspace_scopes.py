"""Record verified provider scopes and the capability admitted for each attempt."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "erp_connector_google_workspace__connection",
        sa.Column("granted_scopes", sa.String(1024), nullable=True),
    )
    op.add_column(
        "erp_connector_google_workspace__oauth_attempt",
        sa.Column("binding", sa.String(128), nullable=True),
    )


def downgrade():
    raise RuntimeError(
        "Close Gmail and Calendar grants before retiring the capability records"
    )
