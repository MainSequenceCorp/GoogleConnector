"""Independent migration provider for the Google Workspace connector."""

from metatables.migrations import (
    build_alembic_version_metatable,
    build_metatable_migration_provider,
    build_metatable_model_registry,
)

from src.oauth_models import MODELS, NAMESPACE, Base

registry = build_alembic_version_metatable(
    class_name="GoogleWorkspaceConnectorAlembicVersion",
    namespace=NAMESPACE,
    identifier="erp_connector_google_workspace.alembic_version",
    schema=None,
    table_name="erp_connector_google_workspace__alembic_version",
)
migration = build_metatable_migration_provider(
    package="src.oauth_migrations",
    migration_namespace=NAMESPACE,
    script_location="src.oauth_migrations:",
    version_location_prefix="src.oauth_migrations:versions",
    target_metadata=Base.metadata,
    alembic_registry=registry,
    metatable_models=build_metatable_model_registry(list(MODELS), base=Base),
    branch_access={NAMESPACE: "data_writer"},
)
