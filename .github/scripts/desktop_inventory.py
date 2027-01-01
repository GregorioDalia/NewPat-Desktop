"""Read published NewPat packages on Linux without launching or installing them."""

from contextlib import contextmanager, ExitStack
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from installer.windows import zip_package
from scripts.build_macos_installer import archive_platform
from release_inputs import require


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def package_stream(path):
    """Convert the inner CPIO to a tar stream. Only Python writes regular files."""
    if path.suffix == ".deb":
        commands = [["dpkg-deb", "--fsys-tarfile", str(path)]]
    else:
        # Some libarchive versions repeat nested XAR path names.
        member = "NewPat-component.pkg/Payload"
        listing = subprocess.check_output(["bsdtar", "-tf", str(path)], text=True, timeout=120).splitlines()
        matches = [name for name in listing if name in (member, member * 2)]
        require(len(matches) == 1, "Missing or ambiguous Mac application payload")
        commands = [["bsdtar", "-xOf", str(path), matches[0]], ["bsdtar", "-cf", "-", "--format=pax", "@-"]]
    with ExitStack() as stack:
        stream = None
        jobs = []
        for command in commands:
            job = stack.enter_context(subprocess.Popen(command, stdin=stream, stdout=subprocess.PIPE))
            jobs.append(job)
            if stream:
                stream.close()
            stream = job.stdout
        try:
            yield stream
            # Consume tar block padding before checking both pipeline exit codes.
            trailing = stream.read(1024 * 1024)
            require(len(trailing) < 1024 * 1024 and not trailing.strip(b"\0"), "Unexpected data after package")
            for job in reversed(jobs):
                require(job.wait(timeout=60) == 0, "Package decoder failed")
        finally:
            for job in jobs:
                if job.poll() is None:
                    job.kill()


def stage_files(stream, root, inventory=None, *, limit=3 * 1024**3):
    """Check all recorded Mac files and links. Never materialize links or devices."""
    seen = set()
    total = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index, member in enumerate(archive):
            name = PurePosixPath(member.name)
            require(index < 50000 and not name.is_absolute() and ".." not in name.parts and "\\" not in member.name,
                    "Unsafe package member")
            if member.isdir():
                continue
            key = name.as_posix()
            require(name.parts and key not in seen, "Duplicate or empty package member")
            seen.add(key)
            if inventory is not None:
                require(key in inventory, "Unexpected Mac package member")
            if member.issym():
                require(inventory is not None and inventory[key].get("link") == member.linkname,
                        "Unverified package link")
                continue
            total += member.size
            require(member.isfile() and 0 <= member.size <= limit and total <= limit, "Invalid package size or type")
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
            if inventory is not None:
                require(sha256(target) == inventory[key].get("sha256"), "Mac payload file digest mismatch")
    require(seen and (inventory is None or seen == inventory.keys()), "Incomplete package file inventory")


def component(name, version, path, *, purl=None):
    require(isinstance(version, str) and re.fullmatch(r"[a-zA-Z0-9._+-]+", version), "Invalid component version")
    value = {"type": "library", "name": name, "version": version,
             "hashes": [{"alg": "SHA-256", "content": sha256(path)}],
             "properties": [{"name": "newpat:binary", "value": path.name}]}
    if purl:
        value["purl"] = purl + "@" + version
    return value


def web_components(app):
    # Minified JS has no installed npm package directory for a scanner to read.
    vendor = app / "src/newpat/desktop/web/vendor"
    result = []
    for package, folder in (("igv", vendor), ("pdfmake", vendor / "pdfmake")):
        manifest = json.loads((folder / "manifest.json").read_bytes())
        binary = folder / f"{package}.min.js"
        require(manifest["package"] == package and sha256(binary) == manifest["assets"][binary.name]["sha256"],
                "Web application dependency digest mismatch")
        result.append(component(package, manifest["version"], binary, purl="pkg:npm/" + package))
    return result


def windows_files(root, downloads, manifest):
    staged = root / "windows"
    zip_package.verify(downloads["windows"], manifest, downloads["application"].read_bytes(), extract_to=staged)
    app = staged / "app"
    shutil.copyfile(downloads["bootstrap"], app / ".distribution/NewPat-Setup.exe")
    archives = list((app / ".distribution").glob("python-*-embed-amd64.zip"))
    require(len(archives) == 1, "Unknown embedded Python archive")
    python = app / ".distribution/embedded"
    with ZipFile(archives[0]) as archive:
        members = zip_package.inspect_archive(archive)
        require(sum(item.file_size for item in members) <= 256 * 1024**2, "Embedded Python archive exceeds limit")
        for item in members:
            target = python / item.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
    native = app / "src/newpat/desktop/native/windows"
    sdk = json.loads((native / "dependencies.json").read_bytes())
    loader = native / "x64/WebView2Loader.dll"
    records = [row for row in sdk["files"] if row["path"] == "x64/WebView2Loader.dll"]
    require(len(records) == 1 and records[0]["sha256"] == sha256(loader), "WebView2 loader digest mismatch")
    return app, [
        component("CPython", archives[0].name.split("-")[1], python / "python.exe"),
        component(sdk["sdk"]["name"], sdk["sdk"]["version"], loader, purl="pkg:nuget/" + sdk["sdk"]["name"]),
        *web_components(app),
    ]


def check_image(path, asset):
    require(path.name == asset["file"] and path.stat().st_size == asset["size"] and sha256(path) == asset["sha256"],
            "Bundled scientific image differs from the release")


def mac_files(root, downloads, manifest, arch):
    kind = "macos_" + arch
    package = downloads[kind]
    record = json.loads(downloads[kind + "_build"].read_bytes())
    platform = "linux/arm64" if arch == "arm64" else "linux/amd64"
    require(record["architecture"] == arch and record["source_commit"] == manifest["source_commit"]
            and record["version"] == manifest["version"] and record["scientific_platform"] == platform
            and package.name == record["package"] and package.stat().st_size == record["package_size"]
            and sha256(package) == record["package_sha256"], "Mac package identity mismatch")
    with package_stream(package) as stream:
        stage_files(stream, root, record["payload_inventory"])
    resources = root / "Applications/NewPat.app/Contents/Resources"
    app = resources / "app"
    installed = json.loads((app / ".distribution/macos-manifest.json").read_bytes())
    require(all(installed[k] == record[k] for k in ("architecture", "scientific_platform", "source_commit",
                                                   "runtime_image", "version")), "Mac installation manifest mismatch")
    asset = installed["scientific_asset"]
    require(asset["sha256"] == record["scientific_asset_sha256"] and PurePosixPath(asset["name"]).name == asset["name"],
            "Invalid embedded image identity")
    image = app / ".distribution/assets" / asset["name"]
    check_image(image, {"file": asset["name"], "size": asset["size"], "sha256": asset["sha256"]})
    if arch == "x86_64":
        check_image(image, manifest["assets"]["scientific_image"])
    else:
        require(archive_platform(image) == platform, "The Mac package must contain an ARM64 scientific image")
    # Keep the large image and Lima out of the desktop scan. They have separate inventories.
    target = root.parent / "image.tar.gz"
    image.rename(target)
    lima = root.parent / "lima"
    (resources / "lima").rename(lima)
    python = resources / "python/bin" / ("python" + ".".join(installed["python_version"].split(".")[:2]))
    return target, asset, lima, [component("Lima", installed["lima_version"], lima / "bin/limactl"),
                                 component("CPython", installed["python_version"], python), *web_components(app)]


def desktop_scans(output, downloads, manifest, scan, scan_image, declared):
    """Keep only one expanded platform in temporary storage at a time."""
    with tempfile.TemporaryDirectory(dir=output) as temp:
        app, components = windows_files(Path(temp), downloads, manifest)
        declared("windows", components)
        scan("windows", "dir:" + str(app), ["windows", "application", "bootstrap"])
    with tempfile.TemporaryDirectory(dir=output) as temp:
        with package_stream(downloads["deb"]) as stream:
            stage_files(stream, Path(temp))
        app = Path(temp) / "opt/newpat-desktop"
        asset = manifest["assets"]["scientific_image"]
        archive = app / ".distribution" / asset["file"]
        check_image(archive, asset)
        archive.unlink()
        declared("deb", web_components(app))
        scan("deb", "dir:" + temp, ["deb"])
    for arch in ("arm64", "x86_64"):
        with tempfile.TemporaryDirectory(dir=output) as temp:
            root = Path(temp) / "desktop"
            kind = "macos_" + arch
            ids = [kind, kind + "_build"]
            image, asset, lima, components = mac_files(root, downloads, manifest, arch)
            declared(kind, components)
            if arch == "arm64":
                scan_image("scientific_arm64", image, ids, asset)
            scan("lima_" + arch, "dir:" + str(lima), ids)
            scan(kind, "dir:" + str(root), ids)
