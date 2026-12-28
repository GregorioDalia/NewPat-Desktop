"""Offline regression checks for the upstream report. No public registry access."""
import gzip
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

import dependency_watch as watch
import upstream_sources as upstream

SHA = "sha256:" + "d" * 64
REVISION = "3" * 40


def metadata(doc):
    return upstream.Metadata(lambda url: json.dumps(doc).encode())


def github(repo, tag, names):
    release = f"https://github.com/{repo}/releases/tag/{tag}"
    prefix = release.replace("/tag/", "/download/") + "/"
    return {"draft": False, "prerelease": False, "tag_name": tag, "html_url": release,
            "assets": [{"name": name, "browser_download_url": prefix + name.replace("+", "%2B"),
                        "size": 20, "digest": SHA} for name in names]}


def image(name, arches=("amd64", "arm64")):
    return {"name": name, "digest": SHA, "images": [
        {"os": "linux", "architecture": arch, "digest": SHA} for arch in arches]}


class SourceTests(unittest.TestCase):
    def test_numeric_order_and_r_version_rules(self):
        for old, new, policy, expected in [
            ("1.9.9", "1.10.0", "version", "newer"),
            ("1.2-7", "1.2.7.0", "cran", "same"),
            ("2.0.0", "1.9.9", "version", "older"),
            ("1.2.0", "2.0.0", "version", "migration"),
            ("3.12.10", "3.13.0", "minor", "migration"),
            ("3.12.10", "3.12.16", "minor", "newer"),
            ("3.12.16+20261026", "3.12.16+20261211", "standalone", "rebuild"),
            ("20260926", "20261017", "date", "newer"),
            ("sha256:" + "0" * 64, SHA, "digest", "digest_changed"),
        ]:
            with self.subTest(old=old, new=new):
                self.assertEqual(watch.classify(watch.Pin("test", old, "path", None, policy), new, {}), expected)

    def test_cran_shared_gzip_handles_missing_duplicate_and_damaged_entries(self):
        records = b"Package: one\nVersion: 1.2-7\n\nPackage: two\nVersion: 3.2\n\n"
        read = Mock(return_value=gzip.compress(records))
        source = upstream.Metadata(read)
        self.assertEqual(upstream.cran(source, "one")[0], "1.2-7")
        self.assertEqual(upstream.cran(source, "two")[0], "3.2")
        with self.assertRaises(ValueError):
            upstream.cran(source, "missing")
        read.assert_called_once_with(upstream.CRAN)
        with self.assertRaises(ValueError):
            upstream.cran(upstream.Metadata(lambda _: gzip.compress(records * 2)), "one")
        with patch.object(upstream, "MAX_INDEX", 20), self.assertRaises(ValueError):
            upstream.cran(upstream.Metadata(read), "one")
        with self.assertRaises(OSError):
            upstream.cran(upstream.Metadata(lambda _: b"bad gzip"), "one")

    @unittest.skipUnless(shutil.which("dpkg"), "The scheduled report runs on Ubuntu with dpkg")
    def test_bookworm_uses_dpkg_epoch_revision_and_architecture_without_relying_on_order(self):
        index = "\n\n".join(f"Package: docker-ce\nVersion: {v}\nArchitecture: {arch}\nSHA256: {'f'*64}"
                            for v, arch in (("9:1.0", "arm64"), ("29.11.0", "amd64"),
                                            ("5:29.10.2-10", "amd64"), ("5:29.10.2-2", "amd64"),
                                            ("5:29.9.3-1", "amd64")))
        selected, _ = upstream.docker_package(upstream.Metadata(lambda _: gzip.compress(index.encode())),
                                             "docker-ce")
        self.assertEqual(selected, "5:29.10.2-10")
        self.assertTrue(upstream.deb_less("2.0~rc1", "2.0"))
        with self.assertRaises(ValueError):
            upstream.deb_less("--help", "1.0")

    def test_registry_prereleases_or_wrong_package_cannot_replace_stable_pin(self):
        self.assertEqual(upstream.webview(metadata({"versions": ["1.0.100.1", "1.0.301-prerelease",
                                                                 "1.0.99.9"]}))[0], "1.0.100.1")
        with self.assertRaises(ValueError):
            upstream.webview(metadata({"versions": ["1.0.301-prerelease"]}))
        with self.assertRaises(ValueError):
            upstream.npm(metadata({"name": "unrelated"}), "igv")
        with self.assertRaises(ValueError):
            watch.classify(watch.Pin("igv", "1.1.1", "file", None), "1.1.2-rc.1", {})
        pin = watch.Pin("igv", "3.1.0", "file", None, identity={"integrity": "previous"})
        self.assertEqual(watch.classify(pin, "3.1.0", {"integrity": "different"}), "digest_changed")

    def test_windows_uses_actual_stable_embeds_only_and_separates_minor_migrations(self):
        page = "".join(f'href="https://www.python.org/ftp/python/{v}/python-{v}-embed-{arch}.zip"'
                       for v, arch in (("3.12.10", "amd64"), ("3.12.9", "amd64"), ("3.12.20", "arm64"),
                                       ("3.14.2", "amd64"), ("3.15.0rc1", "amd64")))
        version, extra = upstream.windows_python(upstream.Metadata(lambda _: page.encode()), "3.12.10")
        self.assertEqual((version, extra["same_minor"]), ("3.14.2", "3.12.10"))

    def test_standalone_keeps_selected_minor_and_requires_both_macs_on_one_build(self):
        files = [f"cpython-{v}+20261211-{arch}-apple-darwin-install_only.tar.gz"
                 for v in ("3.12.16", "3.15.3") for arch in ("aarch64", "x86_64")]
        doc = github("astral-sh/python-build-standalone", "20261211", files)
        version, info = upstream.mac_python(metadata(doc), "3.12.16")
        self.assertEqual(version, "3.12.16+20261211")
        self.assertEqual(set(info["files"]), set(files[:2]))
        doc["assets"].pop(0)
        with self.assertRaisesRegex(ValueError, "asset"):
            upstream.mac_python(metadata(doc), "3.12.16")

    def test_release_checks_stability_identity_and_exact_assets(self):
        repo = "lima-vm/lima"
        patterns = ["lima-{}-Darwin-arm64.tar.gz", "lima-{}-Darwin-x86_64.tar.gz"]
        release = github(repo, "v2.3.1", [name.format("2.3.1") for name in patterns])
        self.assertEqual(upstream.github(metadata(release), repo, patterns)[0], "2.3.1")
        for diff in ({"prerelease": True}, {"draft": True}, {"html_url": "https://example.org"},
                     {"assets": release["assets"][:1]}, {"assets": release["assets"] * 2}):
            with self.subTest(diff=list(diff)), self.assertRaises(ValueError):
                upstream.github(metadata({**release, **diff}), repo, patterns)
        release["assets"][0]["browser_download_url"] = "https://example.org/wrong"
        with self.assertRaises(ValueError):
            upstream.github(metadata(release), repo, patterns)

    def test_compiler_checks_the_x86_installer_after_major_rename(self):
        repo = "jrsoftware/issrc"
        doc = github(repo, "is-7_1_1", ["innosetup-7.1.1-x86.exe", "innosetup-7.1.1-x64.exe"])
        version, details = upstream.github(metadata(doc), repo, ["innosetup-{}.exe"])
        self.assertEqual((version, list(details["files"])), ("7.1.1", ["innosetup-7.1.1-x86.exe"]))

    def test_docker_hub_checks_every_page_and_does_not_follow_external_links(self):
        pages = [{"next": "https://example.org/untrusted", "results": [image("4.4.3"), image("latest")]},
                 {"next": None, "results": [image("4.10.0"), image("4.9.4"), image("4.11.0rc1")]}]
        source = upstream.Metadata(Mock(side_effect=[json.dumps(p).encode() for p in pages]))
        version, detail = upstream.r_image(source, "4.4.2")
        self.assertEqual((version, detail["same_minor"]), ("4.10.0", "4.4.3"))
        self.assertTrue(all(u.startswith(upstream.HUB) for u in source.used))
        with self.assertRaises(ValueError):
            upstream.image_digest(metadata(image("4.4.2", ["amd64"])), "rocker/r-ver", "4.4.2",
                                  ("amd64", "arm64"))
        with self.assertRaises(ValueError):
            upstream.image_digest(metadata(image("wrong")), "library/debian", "bookworm-slim", ("amd64",))

    def test_guest_requires_both_files_in_the_same_dated_image_set(self):
        index = b'href="release-20261017/" href="release-20260926/" href="release/"'
        lines = [f"{'f'*64} *ubuntu-24.04-server-cloudimg-{arch}.img" for arch in ("amd64", "arm64")]
        read = lambda url: index if url == upstream.NOBLE else "\n".join(lines).encode()
        self.assertEqual(upstream.guest(upstream.Metadata(read))[0], "20261017")
        lines.pop()
        with self.assertRaises(ValueError):
            upstream.guest(upstream.Metadata(read))


class ReportTests(unittest.TestCase):
    def test_pins_are_read_from_the_current_checkout_and_watched_on_push(self):
        pins = list(watch.pins(watch.ROOT))
        self.assertEqual(len(pins), len({pin.name for pin in pins}))
        packages = (watch.ROOT / watch.R_PACKAGES).read_text(encoding="utf-8").splitlines()[1:]
        self.assertEqual({p.name[7:]: p.current for p in pins if p.policy == "cran"},
                         dict(line.split("\t") for line in packages))
        self.assertEqual({p.name[6:] for p in pins if p.policy == "deb"}, set(watch.DOCKER_ARGS))
        self.assertEqual(len(pins), 20 + len(packages))
        codec = next(p for p in pins if p.name == "libdeflate")
        filename = f"libdeflate-{codec.current}.tar.gz"
        self.assertEqual(set(codec.identity["files"]), {filename})
        self.assertRegex(codec.identity["files"][filename], r"^sha256:[a-f0-9]{64}$")
        workflow = (watch.ROOT / ".github/workflows/dependency-watch.yml").read_text(encoding="utf-8")
        for path in {p.path for p in pins}:
            self.assertIn(f"- '{path}'", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("schedule:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn(": write", workflow)
        self.assertNotIn("continue-on-error", workflow)
        self.assertIn("if: always()", workflow.split("Retain the report", 1)[1])

    def test_pins_follow_the_manifest_and_invalid_bindings_are_not_assumed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for path in {p.path for p in watch.pins(watch.ROOT)}:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(watch.ROOT / path, root / path)
            igv = root / watch.VENDOR / "manifest.json"
            doc = json.loads(igv.read_text(encoding="utf-8"))
            doc["version"] = "33.0.4"
            igv.write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(next(p.current for p in watch.pins(root) if p.name == "igv"), "33.0.4")
            dockerfile = root / watch.WSL
            dockerfile.write_text(dockerfile.read_text(encoding="utf-8").replace(
                "docker-ce-cli=", "other-package="), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "docker-ce-cli"):
                list(watch.pins(root))

    def test_shared_outage_is_reported_once_and_other_sources_are_still_checked(self):
        def read(url):
            if url == upstream.WEBVIEW:
                return b'{"versions":["99.0.0.1"]}'
            raise urllib.error.HTTPError(url, 503, "not available", {}, None)

        mock = Mock(side_effect=read)
        report = watch.collect(watch.ROOT, REVISION, upstream.Metadata(mock))
        rows = {r["component"]: r for r in report["checks"]}
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(rows["WebView2 SDK"]["status"], "migration")
        self.assertEqual(report["counts"]["unavailable"], len(rows) - 1)
        self.assertTrue(all("observed" not in row for row in rows.values() if row["status"] == "unavailable"))
        self.assertEqual(mock.call_count, len(report["sources"]))
        self.assertEqual(report["sources"][upstream.CRAN], {"error": "HTTP 503"})
        self.assertIn("**incomplete**", watch.summary(report))
        self.assertEqual(report["source_commit"], REVISION)

    def test_partial_run_writes_both_artifacts_before_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            meta = upstream.Metadata(Mock(side_effect=TimeoutError()))
            with patch.object(upstream, "Metadata", return_value=meta), \
                    patch.object(sys, "argv", ["watch", "--output-dir", temp]), \
                    patch.object(subprocess, "check_output", return_value=REVISION), patch("builtins.print"):
                self.assertEqual(watch.main(), 1)
            report = json.loads((Path(temp) / "versions.json").read_text(encoding="utf-8"))
            self.assertEqual(report["counts"], {"unavailable": len(report["checks"])})
            self.assertEqual((Path(temp) / "summary.md").read_text(encoding="utf-8"), watch.summary(report))

    def test_candidate_is_report_only_and_a_later_manifest_failure_replaces_success(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "versions.json"
            pin = watch.Pin("Example", "1.0", watch.SCIENCE, lambda _: ("1.1", {}))
            with patch.object(sys, "argv", ["watch", "--output-dir", temp]), \
                    patch.object(subprocess, "check_output", return_value=REVISION), patch("builtins.print"), \
                    patch.object(watch, "pins", side_effect=[[pin], ValueError("invalid version input")]):
                self.assertEqual(watch.main(), 0)
                self.assertEqual(json.loads(path.read_bytes())["counts"], {"newer": 1})
                self.assertEqual(watch.main(), 1)
            report = json.loads(path.read_bytes())
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["source_error"], "invalid version input")
            self.assertFalse(report["checks"])
            self.assertIn("**incomplete**", (Path(temp) / "summary.md").read_text(encoding="utf-8"))

    def test_exhausted_budget_prevents_new_reads_and_preserves_partial_records(self):
        read = Mock()
        source = upstream.Metadata(read)
        source.deadline = 0
        report = watch.collect(watch.ROOT, REVISION, source)
        self.assertEqual(report["status"], "incomplete")
        self.assertTrue(all(row["status"] == "unavailable" for row in report["checks"]))
        read.assert_not_called()

    def test_network_retries_are_bounded_and_redirects_refused(self):
        opener = Mock()
        opener.open.side_effect = TimeoutError()
        with patch.object(upstream.urllib.request, "build_opener", return_value=opener), \
                patch.object(upstream.time, "sleep"), self.assertRaises(TimeoutError):
            upstream.fetch(upstream.CRAN)
        self.assertEqual(opener.open.call_count, 3)
        with self.assertRaisesRegex(ValueError, "redirect"):
            upstream.NoRedirect().redirect_request(None, None, 301, None, None, "https://example.org/")


if __name__ == "__main__":
    unittest.main()
