"""Publish this connector's active configuration site to ERP."""

import json
from pathlib import Path

from src.connector_base import publish_deployment


def main() -> None:
    declaration = Path(__file__).resolve().parents[1] / "erp-connector.json"
    publish_deployment(**json.loads(declaration.read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
