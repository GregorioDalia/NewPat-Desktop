"""Content identity of the dedicated WSL component, independent of the client."""

import hashlib
import json
from pathlib import Path
import re


SOURCE_FILES = ("Dockerfile", "component.py", "newpat-engine", "write-provenance.py", "wsl.conf")
_OTHER_STATES = {"not-installed", "config-files", "half-installed", "unpacked", "half-configured",
                 "triggers-awaited", "triggers-pending"}


def _package_record(name, version, status):
    return (isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9+.\-]*(?::[a-z0-9][a-z0-9\-]*)?", name)
            and isinstance(version, str) and (version or status == "not-installed")
            and not any(char.isspace() for char in version)
            and isinstance(status, str) and (status == "installed" or status in _OTHER_STATES))


def dpkg_inventory(tsv):
    """Split versioned binary package records by their actual dpkg database state."""
    installed, other = {}, {}
    for line in tsv.splitlines():
        fields = line.split("\t")
        if len(fields) != 3 or not _package_record(*fields):
            raise ValueError("Invalid dpkg inventory record")
        name, version, status = fields
        if name in installed or name in other:
            raise ValueError("Duplicate dpkg inventory record")
        if status == "installed":
            installed[name] = version
        else:
            other[name] = {"version": version, "status": status}
    if not installed:
        raise ValueError("Missing installed dpkg packages")
    return installed, other


def source_inventory(directory: Path) -> dict[str, str]:
    inventory = {}
    for name in SOURCE_FILES:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Runtime source missing or linked: {name}")
        inventory[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return inventory


def component_identity(provenance: dict) -> str:
    """Hash resolved software inputs, excluding the exported image's own ID."""
    identity = {key: value for key, value in provenance.items()
                if key not in {"component_sha256", "rootfs_image_id"}}
    if (type(identity.get("schema_version")) is not int or identity["schema_version"] not in (2, 3)
            or identity.get("vendor") != "newpat-desktop"
            or identity.get("purpose") != "dedicated-wsl-runtime"
            or set(identity.get("source_sha256", {})) != set(SOURCE_FILES)
            or not identity.get("apt_packages")
            or not identity.get("base_image") or not identity.get("docker_engine_version")
            or not identity.get("compose_version")):
        raise ValueError("Incomplete WSL component identity")
    if identity["schema_version"] == 3:
        installed, other = identity["apt_packages"], identity.get("dpkg_other_states")
        if (not isinstance(installed, dict) or not isinstance(other, dict)
                or not installed.keys().isdisjoint(other)
                or not all(_package_record(name, version, "installed") for name, version in installed.items())
                or not all(isinstance(row, dict) and set(row) == {"version", "status"}
                           and row["status"] != "installed" and _package_record(name, row["version"], row["status"])
                           for name, row in other.items())):
            raise ValueError("Invalid WSL package states")
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=True).encode("ascii")).hexdigest()
