import os
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from textwrap import dedent

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


ROOT = Path(__file__).resolve().parents[1]


class HostedPackages(unittest.TestCase):
    def test_dependency_image_can_build_before_the_private_wheels_are_available(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        private = set(project["tool"]["uv"]["sources"])
        requirements = {
            canonicalize_name(Requirement(line).name)
            for line in (ROOT / "requirements.txt").read_text().splitlines()
            if line and not line.startswith("#")
        }
        declared = {canonicalize_name(Requirement(item).name) for item in project["project"]["dependencies"]}
        self.assertFalse(private & requirements)
        self.assertTrue((declared - private) <= requirements)

    def test_source_layer_can_load_the_shipped_packages_and_entrypoints(self):
        code = dedent("""
            import calendar
            from importlib.util import find_spec
            from unittest.mock import patch

            assert callable(calendar.timegm)
            private = {"erp_connector_base", "erp_mail_contracts"}
            # The local environment may already have installed the private wheels.
            with patch("importlib.util.find_spec", side_effect=lambda name: None if name in private else find_spec(name)):
                from src import connector_base
            import erp_connector_base, erp_mail_contracts
            from src import _private_packages
            from pathlib import Path
            for package in (erp_connector_base, erp_mail_contracts):
                assert Path(package.__file__).is_relative_to(_private_packages.name)
            import api.app.main, jobs.migrate, jobs.import_mail, jobs.import_owner, jobs.register_connector
        """)
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (ROOT / "src", ROOT)))}
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)
