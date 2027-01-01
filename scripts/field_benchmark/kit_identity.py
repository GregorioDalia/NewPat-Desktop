"""Verify the extracted kit against the installed package before starting its runtime."""

import json
import platform
import re
import sys
from pathlib import Path


def manifest_path(app: Path) -> Path:
    name = "macos-manifest.json" if sys.platform == "darwin" else "installer-manifest.json"
    return app / ".distribution" / name


def read_identity(kit: Path, app: Path) -> dict:
    version = (kit / "source-version.txt").read_text(encoding="ascii").strip()
    commit = (kit / "source-commit.txt").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Identità del kit non valida. Estrai nuovamente lo ZIP della build.")
    manifest = json.loads(manifest_path(app).read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict) or manifest.get("version") != version or manifest.get("source_commit") != commit:
        raise ValueError(f"Installa NewPat {version} della stessa build del kit ({commit[:12]}).")
    if sys.platform == "darwin" and (platform.machine() != "arm64" or manifest.get("architecture") != "arm64"):
        raise ValueError("Su Mac questo kit richiede la versione nativa Apple Silicon.")
    return manifest
