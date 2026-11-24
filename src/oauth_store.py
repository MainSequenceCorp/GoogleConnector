"""Governed connector-owned state with portable, versioned transitions."""

from functools import cached_property
from uuid import UUID, uuid4

from erp_connector_base.migrations import require_local_source
from metatables import MetaTable, MetaTableTransactionGuardError
from metatables.compiled_sql.v1 import (
    GuardedStatement,
    compile_sqlalchemy_statement,
    compile_sqlalchemy_statements,
)
from metatables import decrypt_value
from metatables.models.encryption import keyring_for_secret
from sqlalchemy import insert, select, update

from src.oauth_models import (
    KEY_SECRET,
    MODELS,
    NAMESPACE,
    Connection,
    OAuthAttempt,
    OAuthClient,
)

connection = Connection.__table__
attempt = OAuthAttempt.__table__
client = OAuthClient.__table__


class LifecycleConflict(Exception):
    """Another connector request changed the saved authorization state."""


def guard(statement):
    return GuardedStatement(
        statement, expect_rows=1, label="connector_oauth_state_changed"
    )


class OAuthStore:
    def __init__(
        self,
        environment_uid: UUID,
        installation_uid: UUID,
        *,
        local_source: UUID | None,
    ):
        self.environment_uid = environment_uid
        self.installation_uid = installation_uid
        self.local_source = local_source

    @cached_property
    def data_source_uid(self):
        return self.verified_data_source(self.local_source)

    @staticmethod
    def verified_data_source(local_source):
        expected = {
            model.__metatable_identifier__: model.__tablename__ for model in MODELS
        }
        rows = MetaTable.filter(
            identifier__in=list(expected), provisioning_status="active"
        )
        if (
            len(rows) != len(expected)
            or {row.identifier: row.physical_table_name for row in rows} != expected
            or any(
                row.management_mode != "platform_managed"
                or row.schema_management_mode != "alembic_managed"
                or row.migration_namespace != NAMESPACE
                or row.alembic_revision != "0007"
                or not any(namespace.name == NAMESPACE for namespace in row.namespaces)
                for row in rows
            )
        ):
            raise RuntimeError("Connector OAuth migration bindings are incomplete")
        sources = {str(row.data_source_uid) for row in rows}
        if len(sources) != 1 or (
            local_source and sources != {str(local_source)}
        ):
            raise RuntimeError(
                "Connector OAuth tables do not match the selected DataSource"
            )
        return sources.pop()

    def attributes(self):
        return {
            "environment_uid": self.environment_uid,
            "installation_uid": self.installation_uid,
        }

    def query(self, table, **criteria):
        if self.local_source:
            require_local_source(self.local_source)
        result = MetaTable.execute_operation(
            compile_sqlalchemy_statement(
                select(table).filter_by(**self.attributes(), **criteria),
                operation="select",
                data_source_uid=self.data_source_uid,
                limits={"max_rows": 1, "statement_timeout_ms": 10000},
            )
        )
        return result["rows"][0] if result["rows"] else None

    def write(self, *statements):
        if self.local_source:
            require_local_source(self.local_source)
        try:
            MetaTable.execute_transaction(
                compile_sqlalchemy_statements(
                    list(statements),
                    operation="update",
                    data_source_uid=self.data_source_uid,
                    limits={"max_rows": 5, "statement_timeout_ms": 10000},
                )
            )
        except MetaTableTransactionGuardError:
            raise LifecycleConflict(
                "The Google connection changed; reload and try again"
            ) from None

    def get_client(self):
        return self.query(client)

    def register_client(self, oauth):
        # This pilot registration is write-once. The database owns the uniqueness
        # guarantee, including when two operators register concurrently.
        self.write(
            insert(client).values(
                **self.attributes(),
                uid=uuid4(),
                client_id=oauth.client_id,
                client_secret=oauth.client_secret,
                redirect_uri=oauth.redirect_uri,
            )
        )

    def get_connection(self, actor_uid: UUID):
        return self.query(connection, actor_uid=actor_uid)

    def get_attempt(self, actor_uid: UUID, uid: UUID):
        return self.query(attempt, actor_uid=actor_uid, uid=uid)

    def by_state(self, state_hash: str):
        return self.query(attempt, state_hash=state_hash)

    def create_connection(self, actor_uid: UUID, uid: UUID):
        self.write(
            insert(connection).values(
                **self.attributes(),
                uid=uid,
                actor_uid=actor_uid,
                generation=0,
                version=1,
                status="disconnected",
            )
        )

    def _connection_change(self, row, values):
        return guard(
            update(connection)
            .where(
                connection.c.uid == UUID(row["uid"]),
                connection.c.version == row["version"],
                connection.c.status == row["status"],
            )
            .values(version=row["version"] + 1, **values)
            .returning(connection.c.uid)
        )

    def update_connection(self, row, **values):
        self.write(self._connection_change(row, values))
        return self.get_connection(UUID(row["actor_uid"]))

    def remember_fence(self, row, binding):
        # Persist before calling CRM so a concurrent disconnect also closes an in-flight open.
        # Adding a workflow must not invalidate a pending Google consent for the same account.
        while binding not in row["fence_bindings"].split():
            previous = row["fence_bindings"]
            try:
                self.write(guard(
                    update(connection).where(
                        connection.c.uid == UUID(row["uid"]), connection.c.status == "connected",
                        connection.c.version == row["version"], connection.c.fence_bindings == previous,
                    ).values(fence_bindings=" ".join([*previous.split(), binding])).returning(connection.c.uid)
                ))
                return
            except LifecycleConflict:
                current = self.get_connection(UUID(row["actor_uid"]))
                if not current or current["version"] != row["version"] or current["fence_bindings"] == previous:
                    raise
                row = current

    def create_attempt(self, row, **values):
        self.write(
            guard(
                select(connection.c.uid)
                .where(
                    connection.c.uid == UUID(row["uid"]),
                    connection.c.version == row["version"],
                    connection.c.status == row["status"],
                )
                .with_for_update()
            ),
            insert(attempt).values(
                **self.attributes(),
                actor_uid=UUID(row["actor_uid"]),
                connection_uid=UUID(row["uid"]),
                expected_version=row["version"],
                **values,
            ),
        )

    def _attempt_change(self, row, values):
        return guard(
            update(attempt)
            .where(
                attempt.c.uid == UUID(row["uid"]),
                attempt.c.status == row["status"],
            )
            .values(**values)
            .returning(attempt.c.uid)
        )

    def update_attempt(self, row, **values):
        self.write(self._attempt_change(row, values))

    def activate(self, row, consent, **values):
        self.write(
            self._connection_change(row, values),
            self._attempt_change(
                consent, {"status": "completed", "private_state": None}
            ),
        )
        return self.get_connection(UUID(row["actor_uid"]))

    @staticmethod
    def private_value(table, row, column):
        value = row[column]
        if value is None:
            return None
        return decrypt_value(
            value,
            keyring=keyring_for_secret(KEY_SECRET),
            context=table.c[column].type.context,
        )
