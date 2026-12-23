"""Optional parts of the Python standard library that Entware / OpenWrt ship as separate packages.

On a router Python comes as ``python3-light`` plus small packages; a module that is missing there
breaks only the feature that needs it, and the admins are told which package to install.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

# module that is imported -> the Entware / OpenWrt package that contains it
ENTWARE_MODULES: dict[str, str] = {
    "ssl": "python3-openssl",
    "urllib.request": "python3-urllib",
    "email.parser": "python3-email",
    "logging": "python3-logging",
    "unicodedata": "python3-codecs",
    "uuid": "python3-uuid",
    "xml.etree.ElementTree": "python3-xml",
}

PACKAGES_FILE = Path(__file__).resolve().parent.parent / "deploy" / "entware-packages.txt"
_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")


def _available(module: str) -> bool:
    """Whether the module could be imported, without loading it (find_spec only imports its parents)."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def missing_packages(modules: dict[str, str] | None = None) -> list[str]:
    """Packages whose modules are missing, in a stable order (empty when all is well)."""
    missing: list[str] = []
    for module, package in (modules or ENTWARE_MODULES).items():
        if not _available(module) and package not in missing:
            missing.append(package)
    return missing


def valid_package_names(names: list[str]) -> list[str]:
    return [n for n in names if _PKG_RE.match(str(n))]


def required_packages(path: Path = PACKAGES_FILE) -> list[str]:
    """The package list the installer and the updater make sure is installed (deploy/entware-packages.txt)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[str] = []
    for line in lines:
        name = line.split("#", 1)[0].strip()
        if name and _PKG_RE.match(name) and name not in out:
            out.append(name)
    return out
