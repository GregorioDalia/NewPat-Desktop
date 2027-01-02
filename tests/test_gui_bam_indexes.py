"""The interactive viewer and report use the exact alignment, including off-panel reads."""
import gzip
import json
import os
from pathlib import Path
import subprocess
import shutil
import struct
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from newpat.desktop.analysis_report import report_cases
from newpat.desktop.app import DesktopApplication
from newpat.desktop.bam_tracks import BamTrackIndexes
from newpat.desktop.service import GuiService
from newpat.errors import ValidationError
from newpat.experiments.tracking import file_evidence, input_stat_snapshot
from newpat.paths import ProjectLayout
from newpat.preferences import PreferencesStore
from test_gui_igv import _bgzf, create_alignment_fixture
from test_gui_results import artifact, make_run, table, validation, write_json


def alignment_files(directory, large):
    selection = create_alignment_fixture(directory)
    bam = Path(selection["tracks"][0]["path"])
    bai = Path(str(bam) + ".bai")
    data = gzip.decompress(bam.read_bytes())
    offset = struct.unpack_from("<Q", bai.read_bytes(), 20)[0]
    header = data[:offset]
    records = []
    while offset < len(data):
        size = struct.unpack_from("<i", data, offset)[0] + 4
        records.append(bytearray(data[offset:offset + size]))
        offset += size
    # Ten earlier reads on 1, ten covering X:151. Split the latter over two
    # BGZF blocks so stale chunk boundaries can select exactly five or zero.
    for record in records[10:]:
        struct.pack_into("<ii", record, 4, 1, 150)
    blocks = [_bgzf(header), _bgzf(b"".join(records[:10]))]
    if large:
        # Force random access by exceeding the 64 KiB whole-BAM decode limit.
        # Put the additional alignments before X, outside the locus under test.
        blocks.extend([_bgzf(bytes(records[9]) * 300)] * 2)
    first_x = sum(map(len, blocks))
    blocks.append(_bgzf(b"".join(records[10:15])))
    last_x = sum(map(len, blocks))
    blocks.append(_bgzf(b"".join(records[15:])))
    bam.write_bytes(b"".join(blocks) + _bgzf(b""))

    def bin_chunk(start, end):
        return struct.pack("<iIiQQiQ", 1, 4681, 1, start << 16, end << 16, 1, start << 16)
    prefix = b"BAI\x01" + struct.pack("<i", 2) + bin_chunk(len(blocks[0]), first_x)
    sidecars = (prefix + bytes(8) + bytes(8), prefix + bin_chunk(first_x, last_x) + bytes(8))
    selection["locus"] = "X:120-200"
    selection["tracks"][0]["name"] = "sample"
    return selection, bam, bai, sidecars


def local_samtools(monkeypatch):
    samtools = shutil.which("samtools")
    if not samtools:
        pytest.skip("Install samtools to exercise private CSI creation")
    calls = []

    def command(args, _mounts):
        assert args[1:8] == ["run", "--rm", "--pull=never", "--network=none", "-i", "--entrypoint", "samtools"]
        calls.append(tuple(args))
        return [samtools, *args[args.index("index"):]]
    transport = SimpleNamespace(ensure_command=lambda: None, command=command)
    monkeypatch.setattr("newpat.desktop.bam_tracks.DockerTransport.from_environment", lambda: transport)
    return calls


READ_COUNT = """async prepared => {
    const host = document.createElement('div'); document.body.appendChild(host);
    try {
        const browser = await NewPatIGV.mount(host, prepared);
        const view = browser.trackViews.find(v => v.track.type === 'alignment');
        const cache = view.viewports[0].featureCache;
        if (cache.chr !== 'X') throw new Error('Wrong reference');
        return cache.features.allAlignments().filter(read => read.chr === 'X' && read.blocks.some(
          b => b.start <= 150 && 150 < b.start + b.len)).length;
    } finally { NewPatIGV.dispose(); host.remove(); }
}"""


@pytest.mark.parametrize("large", (False, True), ids=("whole-bam", "private-csi"))
def test_stale_sidecars_cannot_hide_complete_or_partial_coverage(tmp_path, monkeypatch, large):
    playwright = pytest.importorskip("playwright.sync_api")
    chromium = next((exe for name in ("chromium", "google-chrome", "chromium-browser")
                     if (exe := shutil.which(name))), None)
    if not chromium:
        pytest.skip("System Chromium is required for IGV")
    calls = local_samtools(monkeypatch) if large else None
    selection, bam, bai, stale = alignment_files(tmp_path / "input", large)
    original = bam.read_bytes()
    layout = ProjectLayout.discover(runs_dir=tmp_path / "runs", data_dir=tmp_path / "data")
    app = DesktopApplication(host=object(), service=GuiService(layout, preferences_store=PreferencesStore(tmp_path / "settings")))
    with app.server, playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium, args=["--no-sandbox"])
        page = browser.new_page()
        page.goto(app.server.url)
        capture = "p => NewPatReportIGV.capture(p, {language:'en'})"
        for content, count in zip(stale, (0, 5)):
            bai.write_bytes(content)
            os.utime(bai, ns=(bam.stat().st_atime_ns, bam.stat().st_mtime_ns))
            prepared = app.prepare_igv(selection)
            assert prepared["tracks"][0]["indexed"] is large
            bad = {**prepared["tracks"][0], "indexed": True, "indexURL": app.server.register(bai)["url"]}
            # Demonstrate the actual incorrect IGV reading, then the correct
            # reading through the normal application path with the same files.
            assert page.evaluate(READ_COUNT, {**prepared, "tracks": [bad]}) == count
            assert page.evaluate(READ_COUNT, prepared) == 10
            with pytest.raises(ValidationError, match="BAI"):
                app.prepare_igv({**selection, "tracks": [
                    {**selection["tracks"][0], "index_mode": "external", "index": str(bai)}]})
            figure = {**prepared, "available": True, "site": "X:151-151", "marker": "SNP"}
            if not count:
                assert page.evaluate(capture, {**figure, "tracks": [bad]}) is None
            actual = page.evaluate(capture, figure)
            assert actual and actual["image"].startswith("data:image/png;base64,")
            empty = {**figure, "locus": "X:400-500", "site": "X:450-450"}
            assert page.evaluate(capture, empty) is None
            assert bai.read_bytes() == content and bam.read_bytes() == original
        if not large:
            # IGV's built-in alias generation merges these distinct sequences.
            # Verify its decoded reads on both, even when navigating natively.
            both = create_alignment_fixture(tmp_path / "ambiguous", ("1", "chr1"))
            options = app.prepare_igv(both)
            assert page.evaluate("""async p => {
                const host = document.createElement('div'); document.body.appendChild(host);
                try {
                    const b = await NewPatIGV.mount(host, p);
                    const sample = () => {
                        const cache = b.trackViews.find(v => v.track.type === 'alignment').viewports[0].featureCache;
                        return [cache.chr, cache.features.allAlignments().length];
                    };
                    const first = sample();
                    await NewPatIGV.search('chr1:120-200');
                    return [first, sample()];
                } finally { NewPatIGV.dispose(); host.remove(); }
            }""", options) == [["1", 20], ["chr1", 0]]
        if shutil.which("samtools"):
            selected = tmp_path / "chosen.bai"
            subprocess.run(["samtools", "index", "-b", "-o", selected, bam], check=True)
            selection["tracks"][0].update(index_mode="external", index=str(selected))
            explicit = app.prepare_igv(selection)
            assert explicit["sources"]["tracks"][0]["index"] == str(selected)
            assert explicit["tracks"][0]["indexed"] and page.evaluate(READ_COUNT, explicit) == 10
            # A selected index is guarded for later HTTP range requests too.
            selected.write_bytes(stale[1])
            url = explicit["tracks"][0]["indexURL"]
            assert page.request.get(url).status == 409
            with pytest.raises(ValidationError, match="BAI"):
                app.prepare_igv(selection)
        if large:
            assert len(calls) == 1
        browser.close()


def test_index_is_rebuilt_on_input_change_and_cleaned_on_failure(tmp_path, monkeypatch):
    calls = local_samtools(monkeypatch)
    _, bam, _, _ = alignment_files(tmp_path / "inputs", True)
    cache = BamTrackIndexes()
    try:
        index, _ = cache.prepare(bam, input_stat_snapshot(bam.stat()), "en")
        assert gzip.decompress(index.read_bytes()).startswith(b"CSI\x01")
        original = bam.stat()
        bam.write_bytes(bam.read_bytes()[:-28] + _bgzf(b"") * 2)
        os.utime(bam, ns=(original.st_atime_ns, original.st_mtime_ns))
        newer, _ = cache.prepare(bam, input_stat_snapshot(bam.stat()), "en")
        assert newer != index and len(calls) == 2
        newer.unlink()
        with patch("newpat.desktop.bam_tracks._write_index", side_effect=OSError("interrupted")):
            with pytest.raises(ValidationError, match="Coverage could not be verified"):
                cache.prepare(bam, input_stat_snapshot(bam.stat()), "en")
        assert list(index.parent.iterdir()) == [index]
        rebuilt, _ = cache.prepare(bam, input_stat_snapshot(bam.stat()), "en")
        assert rebuilt.exists() and len(calls) == 3
    finally:
        cache.close()
    assert not index.parent.exists()


def test_cram_viewer_and_report_use_private_full_file_index(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    chromium = next((exe for name in ("chromium", "google-chrome", "chromium-browser")
                     if (exe := shutil.which(name))), None)
    if not chromium:
        pytest.skip("System Chromium is required for IGV")
    calls = local_samtools(monkeypatch)
    selection, bam, _, _ = alignment_files(tmp_path / "input", False)
    fasta = selection["reference"]["fasta"]
    sam = subprocess.check_output(["samtools", "view", "--no-PG", "-h", bam], text=True).splitlines()
    headers = [line for line in sam if line.startswith("@")]
    reads = [line for line in sam if not line.startswith("@")]
    old_indexes = []
    for count in (10, 15, 20):
        cram = tmp_path / f"sample-{count}.cram"
        subprocess.run(["samtools", "view", "--no-PG", "-O", "cram,seqs_per_slice=5,slices_per_container=1",
                        "-T", fasta, "-o", cram, "-"], input=("\n".join(headers + reads[:count]) + "\n").encode(),
                       check=True)
        if count < 20:
            subprocess.run(["samtools", "index", cram], check=True)
            old_indexes.append(Path(str(cram) + ".crai"))
    sidecar = Path(str(cram) + ".crai")
    original = cram.read_bytes()
    selection["tracks"] = [{"name": "sample", "path": str(cram)}]
    layout = ProjectLayout.discover(runs_dir=tmp_path / "runs", data_dir=tmp_path / "data")
    app = DesktopApplication(host=object(), service=GuiService(layout, preferences_store=PreferencesStore(tmp_path / "settings")))
    with app.server, playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium, args=["--no-sandbox"])
        page = browser.new_page()
        page.goto(app.server.url)
        prepared = app.prepare_igv(selection)
        assert not sidecar.exists() and prepared["sources"]["tracks"][0]["index"] == ""
        assert page.evaluate(READ_COUNT, prepared) == 10
        selection["tracks"][0]["index"] = str(sidecar)
        for previous, expected in zip(old_indexes, (0, 5), strict=True):
            sidecar.write_bytes(previous.read_bytes())
            os.utime(sidecar, ns=(cram.stat().st_atime_ns, cram.stat().st_mtime_ns))
            prepared = app.prepare_igv(selection)
            wrong = {**prepared["tracks"][0], "indexURL": app.server.register(sidecar)["url"]}
            assert page.evaluate(READ_COUNT, {**prepared, "tracks": [wrong]}) == expected
            assert page.evaluate(READ_COUNT, prepared) == 10
            assert sidecar.read_bytes() == previous.read_bytes()
        # Open the same original through the archived case and the PDF's own source verifier.
        run = make_run(layout.runs_dir, "snp-call", marker="SNP",
                       mapping=[{"sample_id": "sample", "original_path": str(cram)}])
        metadata = json.loads((run / "run.json").read_bytes())
        metadata["inputs"] = [file_evidence(p) for p in (Path(fasta), Path(fasta + ".fai"), cram)]
        write_json(run / "run.json", metadata)
        write_json(run / "gui.json", {"schema_version": 1, "draft": {"reference": fasta, "samples": [
            {"id": "sample", "kind": "bam", "path": str(cram)}]}})
        relative = "output/SNPcall_output.txt"
        table(run / relative, ["chr", "pos", "GT", "total_count"], [["X", 151, "0/1", 10]])
        validation(run, "snp-call", {"snp-tables": [artifact(run, relative, sample="sample")]})
        case, = report_cases(app.service._results(), "example")
        figure = app.report_igv({"case_id": case["id"], "run_id": "example"})
        assert figure["available"] and figure["samples"] == ["sample"] and figure["site"] == "X:151-151"
        capture = "p => NewPatReportIGV.capture(p, {language:'en'})"
        image = page.evaluate(capture, figure)
        assert image and image["image"].startswith("data:image/png;base64,")
        assert page.evaluate(capture, {**figure, "locus": "X:400-500", "site": "X:450-450"}) is None
        assert cram.read_bytes() == original and len(calls) == 1
        # A report tied to the old evidence cannot use a later alignment at the same path.
        shutil.copyfile(tmp_path / "sample-15.cram", cram)
        assert not app.report_igv({"case_id": case["id"], "run_id": "example"})["available"]
        browser.close()


def test_cram_regeneration_fails_closed_in_both_languages(tmp_path, monkeypatch):
    cache = BamTrackIndexes()
    path = tmp_path / "sample.cram"
    path.write_bytes(b"CRAM-first")
    writes = []

    def make_index(source, destination, cram):
        assert cram
        writes.append(source.read())
        destination.write(gzip.compress(b"0\t1\t1\t40\t1\t20\n"))

    try:
        monkeypatch.setattr("newpat.desktop.bam_tracks._write_index", make_index)
        first = cache.prepare(path, input_stat_snapshot(path.stat()), "it", cram=True)
        assert cache.prepare(path, input_stat_snapshot(path.stat()), "it", cram=True) == first
        path.write_bytes(b"CRAM-updated-data")
        second = cache.prepare(path, input_stat_snapshot(path.stat()), "it", cram=True)
        assert first != second and writes == [b"CRAM-first", b"CRAM-updated-data"]
        second[0].unlink()
        with patch("newpat.desktop.bam_tracks._write_index", side_effect=OSError("unavailable")):
            for language, message in (("en", "Coverage could not be verified"), ("it", "Impossibile verificare")):
                with pytest.raises(ValidationError, match=message):
                    cache.prepare(path, input_stat_snapshot(path.stat()), language, cram=True)
        assert list(first[0].parent.iterdir()) == [first[0]]
    finally:
        cache.close()
    assert not first[0].parent.exists()
