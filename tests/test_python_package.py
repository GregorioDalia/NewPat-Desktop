"""Verify the development wheel against the files selected for the installers."""

from email.parser import BytesParser
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

from newpat import __version__
from scripts.distribution_support import source_files


ROOT = Path(__file__).resolve().parents[1]


def test_wheel_preserves_client_scientific_files_and_licenses(tmp_path):
    # Build outside the checkout, without downloading a backend or using stale build output.
    payload, licenses = {}, {}
    for source in source_files(ROOT):
        relative = source.relative_to(ROOT)
        if relative.parts[0] == "src":
            payload[relative.relative_to("src").as_posix()] = source
        elif relative.match("scientific/vendor/*/LICENSE") or relative.as_posix() in {
            "LICENSE", "THIRD_PARTY_NOTICES.md"
        }:
            licenses[relative.as_posix()] = source
        elif relative.as_posix() not in {"pyproject.toml", "README.md"}:
            continue
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    subprocess.run(
        [sys.executable, "-I", "-c", "from setuptools.build_meta import build_wheel; build_wheel('dist')"],
        cwd=tmp_path, check=True, timeout=90,
    )
    wheel, = (tmp_path / "dist").glob("*.whl")
    info = f"newpat_desktop-{__version__}.dist-info/"
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert {n for n in names if not n.startswith(info)} == set(payload)
        metadata = BytesParser().parsebytes(archive.read(info + "METADATA"))
        assert metadata["Version"] == __version__
        assert metadata["License-Expression"] == "GPL-3.0-or-later"
        assert set(metadata.get_all("License-File", [])) == set(licenses)
        assert all('extra == "dev"' in dep for dep in metadata.get_all("Requires-Dist", []))
        for name, source in payload.items():
            assert archive.read(name) == source.read_bytes(), name
        for name, source in licenses.items():
            assert archive.read(info + "licenses/" + name) == source.read_bytes(), name
