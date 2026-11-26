import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import Request
from mainsequence.client import ResourceRelease

from api.app.main import hosted_app
from erp_connector_base import migrations, registration
from jobs import migrate, register_connector
from src.google_oauth import CALLBACK
from src.oauth_migrations import migration
from src.oauth_models import NAMESPACE


class DeploymentHookTests(unittest.TestCase):
    def setUp(self):
        self.environment_uid = str(uuid4())
        self.connector_branch_uid = str(uuid4())
        self.erp_branch_uid = str(uuid4())
        self.erp_branch = SimpleNamespace(
            uid=self.erp_branch_uid,
            code_repository_name="MainSequenceCRMAPI",
            organization_environment_uid=self.environment_uid,
        )
        self.erp_release = ResourceRelease.model_construct(
            uid=str(uuid4()),
            name="crm",
            release_kind="fastapi",
            code_repository_branch_uid=self.erp_branch_uid,
        )

    def test_hosted_hook_discovers_erp_and_registers_active_site_without_uid_settings(self):
        site = registration.ConfigurationSite.model_construct(
            public_url="https://google.example.test",
            uid=str(uuid4()),
            active_revision=str(uuid4()),
            code_repository_branch_uid=self.connector_branch_uid,
            release_kind="static_site",
            name="Google Workspace configuration",
        )
        context = SimpleNamespace(
            is_authenticated_runtime=True,
            code_repository_branch_uid=self.connector_branch_uid,
            organization_environment_uid=self.environment_uid,
        )
        other_environment = SimpleNamespace(
            uid=str(uuid4()),
            code_repository_name="MainSequenceCRMAPI",
            organization_environment_uid=str(uuid4()),
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(registration, "require_code_repository_branch_context", return_value=context),
            patch.object(ResourceRelease, "filter", return_value=[site]),
            patch.object(ResourceRelease, "get", return_value=site),
            patch.object(registration.CodeRepositoryBranch, "filter",
                         return_value=[other_environment, self.erp_branch]) as branches,
            patch.object(ResourceRelease, "filter_admin", return_value=[self.erp_release]) as releases,
            patch.object(registration, "register", return_value=1) as register,
        ):
            register_connector.main()
        branches.assert_called_once_with(code_repository_name="MainSequenceCRMAPI", timeout=10)
        releases.assert_called_once_with(
            code_repository_branch_uid=self.erp_branch_uid,
            name="crm",
            release_kind="fastapi",
            timeout=10,
        )
        register.assert_called_once_with(
            self.erp_release, "google-workspace",
            {
                "site_origin": site.public_url,
                "site_release_uid": site.uid,
                "site_revision_uid": site.active_revision,
                "required_module_keys": [],
            },
        )

    def test_hook_rejects_multiple_erp_releases(self):
        with (
            patch.object(registration.CodeRepositoryBranch, "filter", return_value=[self.erp_branch]),
            patch.object(ResourceRelease, "filter_admin", return_value=[self.erp_release] * 2),
            self.assertRaisesRegex(RuntimeError, "exactly one visible registration release"),
        ):
            registration.erp_release(self.environment_uid)

    def test_hook_rejects_site_without_active_revision(self):
        site = ResourceRelease.model_construct(
            uid=str(uuid4()),
            code_repository_branch_uid=self.connector_branch_uid,
            release_kind="static_site",
            name="Google Workspace configuration",
            active_revision=None,
        )
        with (
            patch.object(ResourceRelease, "filter", return_value=[site]),
            patch.object(ResourceRelease, "get", return_value=site),
            self.assertRaisesRegex(RuntimeError, "site has no active revision"),
        ):
            registration.current_site(self.connector_branch_uid, "Google Workspace configuration")

    def test_disabled_hosted_oauth_mounts_ingress_without_initializing_provider(self):
        hosted_settings = {
            "APP_NAME": str(uuid4()),
            "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID": self.environment_uid,
            "MAINSEQUENCE_CALLER_ASSERTION_ISSUER": "https://platform.example.test",
            "MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL": "https://platform.example.test/keys",
            "FASTAPI_PUBLIC_INGRESS": json.dumps([{"method": "GET", "path": CALLBACK}]),
        }
        with (
            patch.dict(os.environ, hosted_settings, clear=True),
            patch("src.runtime.services") as services,
        ):
            app = hosted_app()
            app.build_middleware_stack()
            route = next(route for route in app.routes if route.path == CALLBACK)
            response = route.endpoint(
                Request({"type": "http", "query_string": b"state=fixture-state&code=fixture-code"})
            )
        services.assert_not_called()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn(b"fixture-code", response.body)

    def test_enabled_hosted_configuration_reports_missing_installation(self):
        with patch.dict(os.environ, {
            "APP_NAME": str(uuid4()),
            "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID": self.environment_uid,
            "MAINSEQUENCE_CALLER_ASSERTION_ISSUER": "https://platform.example.test",
            "MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL": "https://platform.example.test/keys",
            "ERP_GOOGLE_CONTACTS_CONNECTOR_ENABLED": "1",
        }, clear=True):
            app = hosted_app()
            app.build_middleware_stack()
        config = next(route for route in app.routes if route.path == "/api/connector/v1/configuration/")
        response = config.endpoint(None)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(json.loads(response.body)["bindings"], [])
        self.assertIn("setup_required", json.loads(response.body))
        self.assertEqual(len(config.dependant.dependencies), 1)
        self.assertNotIn("/api/connector/v1/oauth/start/", app.openapi()["paths"])


class HostedMigrationTests(unittest.TestCase):
    def setUp(self):
        self.source_uid = str(uuid4())
        self.status = {
            "local_mode": False,
            "bootstrap": {"active": True, "status": "ready"},
            "data_source": {"uid": self.source_uid},
        }

    def test_provider_declares_data_access_for_google_branch_workloads(self):
        self.assertEqual(migration.branch_access, {NAMESPACE: "data_writer"})

    def test_migration_uses_the_ready_hosted_data_source_without_a_pin(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(migrations, "get_runtime_status", return_value=self.status),
            patch.object(migrations, "upgrade_application", return_value={"data_source_uid": self.source_uid})
            as upgrade,
        ):
            migrate.main()
        upgrade.assert_called_once_with("src.oauth_migrations:migration")

    def test_migration_rejects_a_conflicting_pin(self):
        with (
            patch.dict(os.environ, {"GOOGLE_CONNECTOR_DATA_SOURCE_UID": str(uuid4())}, clear=True),
            patch.object(migrations, "get_runtime_status", return_value=self.status),
            patch.object(migrations, "upgrade_application") as upgrade,
            self.assertRaisesRegex(RuntimeError, "does not match the configured DataSource"),
        ):
            migrate.main()
        upgrade.assert_not_called()

    def test_migration_rejects_a_data_source_error(self):
        with (
            patch.object(migrations, "get_runtime_status", return_value={
                **self.status, "data_source_error": "fixture unavailable",
            }),
            patch.object(migrations, "upgrade_application") as upgrade,
            self.assertRaisesRegex(RuntimeError, "ready hosted DataSource"),
        ):
            migrate.main()
        upgrade.assert_not_called()

    def test_migration_checks_the_result_data_source(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(migrations, "get_runtime_status", return_value=self.status),
            patch.object(migrations, "upgrade_application", return_value={"data_source_uid": str(uuid4())}),
            self.assertRaisesRegex(RuntimeError, "Unexpected migration DataSource"),
        ):
            migrate.main()
