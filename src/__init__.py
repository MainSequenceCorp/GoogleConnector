"""Load private connector packages from the source layer of a hosted image."""

import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

_vendor = Path(__file__).resolve().parent.parent / "vendor"
_private_packages = None
for _package, _version in (("erp_connector_base", "0.1.6"), ("erp_mail_contracts", "0.1.3")):
    if find_spec(_package) is None:
        _wheel = _vendor / f"{_package}-{_version}-py3-none-any.whl"
        if not _wheel.is_file():
            raise ImportError(f"Missing connector dependency: {_wheel.name}")
        # Mail contracts include implicit namespace packages that zipimport cannot see.
        if _private_packages is None:
            _private_packages = TemporaryDirectory(prefix="googleconnector-packages-")
            sys.path.insert(0, _private_packages.name)
        with ZipFile(_wheel) as _archive:
            _archive.extractall(_private_packages.name)
