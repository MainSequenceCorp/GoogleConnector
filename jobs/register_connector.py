"""Publish this connector's active configuration site to ERP."""

from erp_connector_base.registration import publish_deployment


def main() -> None:
    publish_deployment("google-workspace", "Google Workspace configuration")


if __name__ == "__main__":
    main()
