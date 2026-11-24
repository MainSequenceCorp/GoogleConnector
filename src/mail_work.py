"""Encrypted connector-owned checkpoints. Every lookup is fenced by installation and actor."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from metatables import MetaTable
from metatables.compiled_sql.v1 import compile_sqlalchemy_statement
from sqlalchemy import insert, select, update

from mainsequence.client.exceptions import BadRequestError
from src.mail_schedule import scheduled_at
from src.oauth_models import MailWork
from src.oauth_store import LifecycleConflict, connection, guard, require_local_source

table = MailWork.__table__


class WorkStore:
    def __init__(self, oauth_store):
        self.store = oauth_store
        self.worker_lease = ContextVar("mail_worker_lease", default=None)

    @contextmanager
    def hold_worker_lease(self, lock, clock):
        token = self.worker_lease.set((lock, clock))
        try:
            yield
        finally:
            self.worker_lease.reset(token)

    def worker_guards(self, actor):
        current = self.worker_lease.get()
        if current is None:
            return []
        lock, clock = current
        if str(actor) != str(lock["actor_uid"]) or clock() >= lock["data"]["until"]:
            raise LifecycleConflict("The mailbox worker lease expired")
        return [
            guard(
                select(table.c.uid)
                .filter_by(
                    **self.store.attributes(),
                    uid=UUID(str(lock["uid"])),
                    actor_uid=actor,
                    status="owner_lease",
                    version=lock["version"],
                )
                .with_for_update()
            )
        ]

    def read(self, stmt, limit):
        if self.store.local_source:
            require_local_source(self.store.local_source)
        return MetaTable.execute_operation(
            compile_sqlalchemy_statement(
                stmt,
                operation="select",
                data_source_uid=self.store.data_source_uid,
                limits={"max_rows": limit, "statement_timeout_ms": 10000},
            )
        )["rows"]

    def get(self, actor, uid):
        row = self.store.query(table, actor_uid=actor, uid=uid)
        if row:
            row["data"] = json.loads(self.store.private_value(table, row, "private_data"))
            row.pop("private_data")
        return row

    def listing(self, actor, parent, status, *, after=None):
        stmt = (
            select(table.c.uid)
            .filter_by(**self.store.attributes(), actor_uid=actor, parent_uid=parent)
            .where(table.c.status.in_((status,) if isinstance(status, str) else status))
        )
        if after:
            stmt = stmt.where(table.c.uid > after)
        return [UUID(str(r["uid"])) for r in self.read(stmt.order_by(table.c.uid).limit(50), 50)]

    def insert_row(self, actor, parent, uid, status, data):
        return insert(table).values(
            **self.store.attributes(),
            uid=uid,
            actor_uid=actor,
            parent_uid=parent,
            status=status,
            scheduled_at=scheduled_at(status, data),
            version=1,
            private_data=json.dumps(data),
        )

    def update_row(self, row, status, data):
        keys = {
            key: UUID(str(row[key]))
            for key in ("uid", "actor_uid", "environment_uid", "installation_uid")
        }
        return guard(
            update(table)
            .filter_by(**keys, version=row["version"])
            .values(
                status=status,
                scheduled_at=scheduled_at(status, data),
                version=row["version"] + 1,
                private_data=json.dumps(data),
            )
            .returning(table.c.uid)
        )

    def create(self, actor, parent, uid, status, data, *, fence=None, grant=None):
        try:
            self.store.write(
                *self.worker_guards(actor),
                *self.fence_guards(actor, fence),
                *self.grant_guards(actor, grant),
                self.insert_row(actor, parent, uid, status, data),
            )
        except BadRequestError:
            existing = self.get(actor, uid)
            if not existing or str(existing["parent_uid"]) != str(parent):
                raise
            if status == "subject_decision" and existing["status"] == "subject_decision":
                return existing
            raise LifecycleConflict("This enrollment or message was updated concurrently") from None
        return self.get(actor, uid)

    def save(self, row, status, data, *, fence=None, grant=None):
        actor = UUID(str(row["actor_uid"]))
        self.store.write(
            *self.worker_guards(actor),
            *self.fence_guards(actor, fence),
            *self.grant_guards(actor, grant),
            self.update_row(row, status, data),
        )
        return self.get(actor, UUID(str(row["uid"])))

    def grant_guards(self, actor, grant):
        if not grant:
            return []
        return [
            guard(
                select(connection.c.uid)
                .filter_by(
                    **self.store.attributes(),
                    actor_uid=actor,
                    uid=grant.connection_uid,
                    status="connected",
                    generation=grant.generation,
                    subject=grant.subject,
                )
                .with_for_update()
            )
        ]

    def fence_guards(self, actor, fence):
        if not fence:
            return []
        return [
            guard(
                select(table.c.uid)
                .filter_by(
                    **self.store.attributes(),
                    uid=UUID(str(fence["uid"])),
                    actor_uid=actor,
                    version=fence["version"],
                    status="enabled",
                )
                .with_for_update()
            )
        ]

    def due_enrollments(self, through, after=None, *, limit=2, actor=None):
        stmt = (
            select(table.c.uid, table.c.actor_uid)
            .filter_by(**self.store.attributes(), status="enabled")
            .where(table.c.uid == table.c.parent_uid, table.c.scheduled_at <= through)
        )
        if actor is not None:
            stmt = stmt.where(table.c.actor_uid == actor)
        if after:
            stmt = stmt.where(table.c.uid > after)
        return self.read(stmt.order_by(table.c.uid).limit(limit), limit)

    def due_owners(self, through, after=None, *, limit=40):
        stmt = (
            select(table.c.actor_uid)
            .distinct()
            .filter_by(**self.store.attributes(), status="enabled")
            .where(table.c.uid == table.c.parent_uid, table.c.scheduled_at <= through)
        )
        if after is not None:
            stmt = stmt.where(table.c.actor_uid > after)
        return [
            UUID(str(row["actor_uid"]))
            for row in self.read(stmt.order_by(table.c.actor_uid).limit(limit), limit)
        ]
