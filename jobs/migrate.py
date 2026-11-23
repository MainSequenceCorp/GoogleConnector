"""Apply this connector's migrations on the verified deployment DataSource."""

from erp_connector_base.migrations import migrate_hosted


def main() -> None:
    migrate_hosted("src.oauth_migrations:migration", "GOOGLE_CONNECTOR_DATA_SOURCE_UID")


if __name__ == "__main__":
    main()
