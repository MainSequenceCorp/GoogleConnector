"""Index the next automatic check of each enrolled Gmail stream."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    table = "erp_connector_google_workspace__mail_work"
    # Existing enabled rows become due once under their original enrollment.
    # The worker queries only enabled enrollment rows, never old message rows.
    op.add_column(
        table,
        sa.Column("scheduled_at", sa.BigInteger(), nullable=True, server_default=sa.text("0")),
    )
    op.create_index(
        "ix_google_mail_schedule_due",
        table,
        ["environment_uid", "installation_uid", "status", "scheduled_at", "uid"],
    )


def downgrade():
    raise RuntimeError("Retain Gmail schedule checkpoints through a forward migration")
