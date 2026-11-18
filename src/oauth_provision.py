"""Register a Google OAuth client with an approved loopback callback on the exact local SQLite DataSource."""

import json
import os
import sys

from src.google_oauth import OAuthConfig
from src.oauth_store import OAuthStore
from src.runtime import (
    configure_local_keyring,
    configured_key,
    local_environment,
    setting_uuid,
    verified_local_source,
)


def main():
    if os.environ.get("ERP_GOOGLE_CONTACTS_LOCAL_ENABLED") != "1":
        raise RuntimeError("Enable the verified local Contacts pilot explicitly")
    source = verified_local_source()
    environment = local_environment(source)
    installation = setting_uuid("ERP_GOOGLE_CONTACTS_INSTALLATION_UID")
    configure_local_keyring(configured_key())
    try:
        submitted = json.loads(sys.stdin.read(16385))
        if not isinstance(submitted, dict) or set(submitted) != {
            "client_id",
            "client_secret",
            "redirect_uri",
        }:
            raise ValueError
        if any(not isinstance(value, str) for value in submitted.values()):
            raise ValueError
        oauth = OAuthConfig.from_values(**submitted, local=True)
    except (RuntimeError, ValueError):
        raise RuntimeError(
            "Expected one valid Google OAuth registration with a loopback callback on stdin"
        ) from None
    try:
        OAuthStore(environment, installation, local_source=source).register_client(
            oauth
        )
    except Exception:
        raise RuntimeError(
            "Local OAuth registration failed or is already present"
        ) from None
    print("Connector OAuth client registration is ready in local SQLite")


if __name__ == "__main__":
    main()
