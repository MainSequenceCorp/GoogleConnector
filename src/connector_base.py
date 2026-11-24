"""Shared connector services used by the hosted API and Job entrypoints."""

from erp_connector_base.manifest import connector_manifest
from erp_connector_base.migrations import migrate_hosted
from erp_connector_base.registration import (
    publish_deployment,
    require_job_context as _require_job_context,
    worker_run_receipt,
)


def require_job_context(operation):
    from src.mail_schedule import ROOT, WORKER_NAME

    path = "/worker/readiness/" if operation == WORKER_NAME else "/readiness/"
    return _require_job_context(operation, readiness_path=ROOT + path)


__all__ = ["connector_manifest", "migrate_hosted", "publish_deployment", "require_job_context", "worker_run_receipt"]
