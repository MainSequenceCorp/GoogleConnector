"""Shared connector services used by the hosted API and Job entrypoints."""

from erp_connector_base.manifest import connector_manifest
from erp_connector_base.migrations import migrate_hosted
from erp_connector_base.registration import publish_deployment, require_job_context

__all__ = ["connector_manifest", "migrate_hosted", "publish_deployment", "require_job_context"]
