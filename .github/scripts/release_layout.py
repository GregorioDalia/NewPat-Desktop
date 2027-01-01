"""Resolve build inputs against the source layout of the release being verified."""
import re


def is_modern_release(version):
    """The shipped installers accept canonical numeric versions, including testing builds."""
    # Match the canonical numeric subset accepted by the installed update client.
    return (isinstance(version, str) and len(version) <= 80
            and re.fullmatch(r"[1-9][0-9]*(?:\.(?:0|[1-9][0-9]*)){2}", version) is not None)


def gui_contract(version):
    """All supported GUI releases retain the full desktop evidence contract."""
    return is_modern_release(version) or (
        isinstance(version, str) and re.fullmatch(r"0\.9\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", version) is not None
    )


def uses_newpat_layout(version):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:(?:a|b|rc)\d+)?", version)
    if not match:
        raise ValueError("Invalid source layout version")
    return tuple(map(int, match.groups())) >= (0, 9, 99)


def source_path(path, version):
    """Historical acceptance records and frozen references retain their original file names."""
    if not uses_newpat_layout(version):
        return path
    if path.startswith(("src/nipat_scientific/", "lib/nipat_scientific/")):
        return path.replace("/nipat_scientific/", "/newpat_scientific/", 1)
    if path.startswith("assets/branding/nipat-"):
        return path.replace("/nipat-", "/newpat-", 1)
    return {"installer/runtime/nipat-engine": "installer/runtime/newpat-engine",
            "src/nipat/cli.py": "src/newpat/cli.py",
            "installer/windows/NIPAT.iss": "installer/windows/NewPat.iss"}.get(path, path)


INSTALLED_SCHEMA = 9


def research_schema(record, minimum=2):
    """Select cumulative research checks consistently in acceptance CI and publication."""
    schema = record.get("schema_version") if isinstance(record, dict) else None
    return type(schema) is int and minimum <= schema <= INSTALLED_SCHEMA
