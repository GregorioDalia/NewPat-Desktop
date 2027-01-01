"""Synthetic lab inputs only. No installed observation or public release."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

from stage_upgrade import stage
from test_candidate_evidence import companion_set, installer_set
from upgrade_snapshot import UPDATES
from upgrade_trial import TrialTransport, installed_transport
from newpat import updates


def staged_trial(tmp_path, channel, version):
    start, end = tmp_path / "start.json", tmp_path / "target.json"
    target = installer_set(version, "b" * 40)
    initial = dict(companion_set("1.0.0"), source_commit="a" * 40)
    start.write_text(json.dumps(initial), encoding="utf-8")
    names = {"windows": "NewPat-Setup.exe", **{
        "windows_payload" if role == "windows" else role: pattern.format(version=version)
        for role, pattern in UPDATES.items()}}
    for role, name in names.items():
        target[role]["file"] = name
        (tmp_path / name).write_bytes(role.encode())
    end.write_text(json.dumps(target), encoding="utf-8")
    output = tmp_path / "trial"
    pin = stage(start, 1, end, 2, tmp_path, channel, output)
    if hashlib.sha256((output / "trial.json").read_bytes()).hexdigest() != pin:
        raise AssertionError("Wrong trial digest")
    return output


class TrialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.trial = staged_trial(self.root, "testing", "1.0.10")
        self.index = self.trial / "trial.json"
        self.pin = self.hash()

    def hash(self):
        return hashlib.sha256(self.index.read_bytes()).hexdigest()

    def transport(self, pin=None, **options):
        options = {"current_version": "1.0.0", "source_commit": "a" * 40, **options}
        return TrialTransport(self.trial, pin or self.pin, **options)

    def rewrite(self, data):
        self.index.write_bytes(json.dumps(data).encode())
        return self.hash()

    def test_only_exact_gets_and_real_client_verifies_all_five_installable_formats(self):
        transport = self.transport()
        client = updates.UpdateClient(opener=transport)
        for platform in sorted(updates.PLATFORMS - {"windows-x86_64"}):
            with self.subTest(platform=platform):
                result = client.check("1.0.0", "testing", platform)
                self.assertEqual(result.status, "available")
                self.assertEqual(result.offer.source_commit, "b" * 40)
                self.assertEqual(result.offer.version, "1.0.10")
                path = client.download(result.offer, self.root / "cache")
                self.assertEqual(path.read_bytes(), (self.trial / path.name).read_bytes())
                self.assertIsNone(client.check("1.0.0", "stable", platform).offer)
        for request in (Request(updates.API), Request(updates.REPOSITORY_INFO_URL + "?extra"),
                        Request(updates.REPOSITORY_INFO_URL, method="POST")):
            with self.assertRaises(updates.UpdateError):
                transport(request, timeout=1)

    def test_binds_pin_both_identities_and_offline_scope(self):
        for arguments in (dict(pin="e" * 64), dict(source_commit="c" * 40), dict(current_version="1.0.1")):
            with self.assertRaises(updates.UpdateError):
                self.transport(**arguments)
        raw = self.index.read_bytes()
        for change in ({"scope": "published"}, {"publication_authorized": 0}, {"channel": "stable"},
                       {"feeds": {}}, {"feeds": {"../path": "b" * 64}}, {"channel": "beta"}):
            with self.assertRaises(updates.UpdateError):
                self.transport(self.rewrite(dict(json.loads(raw), **change)))
        for change in ({"version": "0.9.100"}, {"version": "1.0.10rc1"}, {"version": "1.0.0"},
                       {"source_commit": "a" * 40}, {"build_run_id": 1}, {"build_run_id": True},
                       {"installer_manifest_sha256": "bad"}):
            data = json.loads(raw)
            data["after"].update(change)
            with self.assertRaises(updates.UpdateError):
                self.transport(self.rewrite(data))
        self.index.write_bytes(b'{"channel":"testing",' + raw[1:])
        with self.assertRaises(updates.UpdateError):
            self.transport(self.hash())

    def test_staging_rejects_reuse_of_versioned_packages_but_allows_the_same_bootstrap(self):
        start, end = self.root / "start.json", self.root / "target.json"
        origin, target = json.loads(start.read_bytes()), json.loads(end.read_bytes())
        self.assertEqual(origin["windows"]["sha256"], target["windows"]["sha256"])
        origin["windows_payload"]["sha256"] = target["windows_payload"]["sha256"]
        start.write_bytes(json.dumps(origin).encode())
        output = self.root / "invalid"
        with self.assertRaisesRegex(ValueError, "windows_payload"):
            stage(start, 1, end, 2, self.root, "stable", output)
        self.assertFalse(output.exists())

    def test_pinned_feeds_and_canonical_packages(self):
        feed = self.trial / "update-manifest.json"
        data = json.loads(feed.read_bytes())
        feed.write_bytes(feed.read_bytes() + b" ")
        with self.assertRaisesRegex(updates.UpdateError, "SHA-256"):
            self.transport()
        for field, value in (("source_commit", "c" * 40), ("assets", [data["assets"][0]] * 2),
                             ("assets", [dict(item, name="../package") for item in data["assets"]])):
            feed.write_bytes(json.dumps(dict(data, **{field: value})).encode())
            trial = json.loads(self.index.read_bytes())
            trial["feeds"][feed.name] = hashlib.sha256(feed.read_bytes()).hexdigest()
            with self.assertRaises(updates.UpdateError):
                self.transport(self.rewrite(trial))

    def test_files_rechecked_during_transfer_and_failed_download_can_retry(self):
        client = updates.UpdateClient(opener=self.transport())
        offer = client.check("1.0.0", "testing", "linux-x86_64").offer
        path, cache = self.trial / offer.asset.name, self.root / "cache"
        raw = path.read_bytes()
        path.write_bytes(b"X" * len(raw))
        with self.assertRaisesRegex(updates.UpdateError, "Checksum"):
            client.download(offer, cache)
        self.assertEqual(list(cache.iterdir()), [])
        path.unlink()
        with self.assertRaises(updates.UpdateError):
            client.download(offer, cache)
        path.write_bytes(raw)
        self.assertEqual(client.download(offer, cache).read_bytes(), raw)

    def test_linked_inputs_are_not_served(self):
        path = self.trial / "NewPat-Setup.exe"
        path.unlink()
        try:
            path.symlink_to(self.root / path.name)
        except OSError:
            self.skipTest("File symlinks not available on this host")
        with self.assertRaisesRegex(updates.UpdateError, "linked"):
            self.transport()

    def test_checks_real_installed_manifest_bytes_and_distinct_macos_archives(self):
        distribution = self.root / ".distribution"
        distribution.mkdir()
        installed = {"version": "1.0.0", "source_commit": "a" * 40}
        common = distribution / "installer-manifest.json"
        common.write_bytes(json.dumps(installed).encode())
        record = json.loads(self.index.read_bytes())
        record["before"]["installer_manifest_sha256"] = hashlib.sha256(common.read_bytes()).hexdigest()
        pin = self.rewrite(record)

        def bind(platform):
            with patch("upgrade_trial.__version__", "1.0.0"), patch.object(updates, "detect_platform", return_value=platform):
                return installed_transport(self.root, self.trial, pin)

        self.assertIsInstance(bind("linux-x86_64"), TrialTransport)
        with (patch("newpat.update_handoff.windows_installation_platform", return_value="windows-zip-x86_64")
              as route):
            self.assertIsInstance(bind("windows-x86_64"), TrialTransport)
            route.assert_called_once_with(self.root)
        common.write_bytes(common.read_bytes() + b" ")
        with self.assertRaisesRegex(updates.UpdateError, "manifest"):
            bind("linux-x86_64")
        for arch in ("arm64", "x86_64"):
            archive = record["before"]["macos_scientific_sha256"][arch]
            mac = dict(installed, architecture=arch, provider="lima", scientific_asset={"sha256": archive})
            path = distribution / "macos-manifest.json"
            path.write_bytes(json.dumps(mac).encode())
            self.assertIsInstance(bind("darwin-" + arch), TrialTransport)
            for change in ({"provider": "other"}, {"architecture": "other"}, {"source_commit": "c" * 40},
                           {"scientific_asset": {"sha256": "0" * 64}}, {"version": "1.0.1"}):
                path.write_bytes(json.dumps(dict(mac, **change)).encode())
                with self.assertRaises(updates.UpdateError):
                    bind("darwin-" + arch)
