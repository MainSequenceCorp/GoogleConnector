"""Track which CRM workflows can have an open grant for this connection."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    name = "erp_connector_google_workspace__connection"
    op.add_column(name, sa.Column("fence_bindings", sa.String(256), nullable=False, server_default=""))
    table = sa.table(name, sa.column("granted_scopes", sa.String()), sa.column("generation"),
                     sa.column("status"), sa.column("fence_bindings", sa.String()))
    # Older generations closed every workflow covered by their saved grant.
    scopes = " " + sa.func.coalesce(table.c.granted_scopes, "") + " "
    bindings = sa.literal("")
    for service, scope in (("contacts", "contacts.readonly"), ("gmail", "gmail.readonly"),
                           ("calendar", "calendar.events.readonly")):
        granted = scopes.contains(f" https://www.googleapis.com/auth/{scope} ")
        if service == "contacts":
            granted = sa.or_(granted, table.c.granted_scopes.is_(None) & (table.c.generation > 0))
        bindings += sa.case((granted, f" crm.google-{service}"), else_="")
    op.execute(table.update().where(table.c.status != "disconnected").values(fence_bindings=sa.func.trim(bindings)))


def downgrade():
    raise RuntimeError("Retain open workflow grants through a forward migration")
