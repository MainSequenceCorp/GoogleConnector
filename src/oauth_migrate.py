"""Explicit connector migration for the verified local pilot DataSource."""

from metatables import upgrade_application

from src.runtime import verified_local_source

if __name__ == "__main__":
    expected = verified_local_source()
    result = upgrade_application("src.oauth_migrations:migration")
    if result["data_source_uid"] != str(expected):
        raise RuntimeError(
            "Connector migration left the expected local SQLite DataSource"
        )
    print(f"Connector revision {result['revision']} ready on local SQLite {expected}")
