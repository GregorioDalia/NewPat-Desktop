"""Fetch immutable-by-digest build/scan inputs from the official public release."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
import re
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from newpat.repository import OFFICIAL_REPOSITORIES, REPOSITORY_ID, REPOSITORY_INFO_URL, build_repository

REPOSITORY = build_repository()
MAX_BYTES = 2 * 1024**3
DESKTOP_FILES = {
    "windows": "NewPat-{version}-Windows-complete.zip",
    "bootstrap": "NewPat-Setup.exe",
    "application": "application-files.json",
    **{f"macos_{arch}": f"NewPat-{{version}}-macos-{arch}.pkg" for arch in ("arm64", "x86_64")},
    **{f"macos_{arch}_build": f"macos-{arch}-installer-build.json" for arch in ("arm64", "x86_64")},
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def allowed_url(url):
    parsed = urllib.parse.urlsplit(url)
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and parsed.port in (None, 443) and parsed.hostname in {
                "api.github.com", "github.com", "release-assets.githubusercontent.com",
                "objects.githubusercontent.com", "github-releases.githubusercontent.com",
                "github-production-release-asset-2e65be.s3.amazonaws.com",
            })


class RestrictedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        require(allowed_url(newurl), "Release download redirected to an unapproved host")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def fetch_json(url, *, repository=REPOSITORY):
    require(allowed_url(url), "Invalid release metadata URL")
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                 "User-Agent": "newpat-ci-evidence"})
    parsed = urllib.parse.urlsplit(url)
    token = os.environ.get("GH_TOKEN", "")
    if (token and repository in OFFICIAL_REPOSITORIES and parsed.scheme == "https" and parsed.netloc == "api.github.com"
            and not parsed.query and not parsed.fragment
            and (url == REPOSITORY_INFO_URL or re.fullmatch(
                rf"/repos/{re.escape(repository)}/releases/(?:latest|tags/v[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?)",
                parsed.path))):
        # Authenticate only this repository's metadata request. urllib excludes
        # unredirected headers when following even an approved-host redirect.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.build_opener(RestrictedRedirect()).open(request, timeout=60) as response:
        data = response.read(4 * 1024 * 1024 + 1)
    require(len(data) <= 4 * 1024 * 1024, "Release metadata is too large")
    return json.loads(data)


def official_release(suffix):
    info = fetch_json(REPOSITORY_INFO_URL)
    repository = info.get("full_name")
    require(info.get("id") == int(REPOSITORY_ID) and repository in OFFICIAL_REPOSITORIES,
            "Release source differs from the official repository identity")
    return repository, fetch_json(f"https://api.github.com/repos/{repository}/releases/{suffix}",
                                  repository=repository)


def checked_download(url, destination, expected_hash, expected_size, *, maximum=MAX_BYTES):
    require(allowed_url(url) and re.fullmatch(r"[0-9a-f]{64}", expected_hash) is not None,
            "Invalid download identity")
    require(type(expected_size) is int and 0 < expected_size <= maximum, "Invalid download size")
    destination.parent.mkdir(parents=True, exist_ok=True)
    require(not destination.is_symlink(), "Download destination is a symlink")
    temporary = destination.with_name(destination.name + ".partial")
    require(not temporary.exists() and not temporary.is_symlink(), "Partial destination already exists")
    try:
        digest = hashlib.sha256()
        total = 0
        with urllib.request.build_opener(RestrictedRedirect()).open(url, timeout=120) as response:
            with temporary.open("xb") as handle:
                while block := response.read(1024 * 1024):
                    total += len(block)
                    require(total <= expected_size, "Download exceeds declared size")
                    digest.update(block)
                    handle.write(block)
        require(total == expected_size and digest.hexdigest() == expected_hash, "Release asset checksum mismatch")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def release_inputs(tag, kinds, output):
    require(tag == "latest" or re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", tag),
            "Invalid release tag")
    suffix = "latest" if tag == "latest" else "tags/" + tag
    repository, release = official_release(suffix)
    require(not release.get("draft") and isinstance(release.get("assets"), list), "Published release required")
    resolved_tag = release["tag_name"]
    require(isinstance(resolved_tag, str) and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", resolved_tag),
            "Invalid published release tag")
    require(tag == "latest" or tag == resolved_tag, "Release tag mismatch")
    assets = {entry["name"]: entry for entry in release["assets"]}
    require(len(assets) == len(release["assets"]), "Ambiguous release assets")

    def download(name, expected=None):
        require(name in assets and Path(name).name == name and "\\" not in name, "Missing or invalid release asset")
        record = assets[name]
        api_digest = record.get("digest", "")
        require(isinstance(api_digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", api_digest),
                "GitHub did not provide the exact asset digest")
        url = record["browser_download_url"]
        require(url == f"https://github.com/{repository}/releases/download/{resolved_tag}/{name}",
                "Release asset URL mismatch")
        if expected is not None:
            require(expected["sha256"] == api_digest[7:] and expected["size"] == record["size"],
                    "Manifest and GitHub asset identities differ")
        return checked_download(url, output / name, api_digest[7:], record["size"])

    manifest_path = download("installer-manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    require(manifest["version"] == resolved_tag.removeprefix("v")
            and manifest.get("release_tag") == resolved_tag
            and re.fullmatch(r"[0-9a-f]{40}", manifest["source_commit"]), "Release source identity mismatch")
    downloaded = {}
    for kind in kinds:
        if kind in DESKTOP_FILES:
            downloaded[kind] = download(DESKTOP_FILES[kind].format(version=manifest["version"]))
        elif kind == "deb":
            names = [name for name in assets if name.startswith("newpat-desktop_") and name.endswith("_amd64.deb")]
            deb_version = re.sub(r"(a|b|rc)([0-9]+)$", r"~\1\2", manifest["version"])
            require(names == [f"newpat-desktop_{deb_version}_amd64.deb"],
                    "Expected one Ubuntu package matching the requested release version")
            downloaded[kind] = download(names[0])
        else:
            require(kind in {"rootfs", "scientific_image"}, "Unknown release input kind")
            record = manifest["assets"][kind]
            downloaded[kind] = download(record["file"], record)
    (output / "release-inputs.json").write_text(json.dumps({
        "schema_version": 1, "repository": repository, "repository_id": int(REPOSITORY_ID), "tag": resolved_tag,
        "release_id": release["id"], "source_commit": manifest["source_commit"],
        "files": {kind: {"file": path.name, "sha256": assets[path.name]["digest"][7:],
                         "size": assets[path.name]["size"]} for kind, path in downloaded.items()},
    }, indent=2) + "\n", encoding="utf-8")
    return downloaded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="latest")
    parser.add_argument("--kind", action="append", choices=("rootfs", "scientific_image", "deb"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    for name, path in release_inputs(args.tag, args.kind, args.output_dir).items():
        print(f"Verified {name}: {path.name}")


if __name__ == "__main__":
    main()
