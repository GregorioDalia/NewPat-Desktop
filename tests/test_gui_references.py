import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import struct
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile

import pytest

from reference_fixtures import bgzf_block
from newpat.errors import ValidationError
from newpat.desktop.app import DesktopApplication
from newpat.desktop import references
from newpat.desktop.references import ReferenceCatalog, build_fasta_index
from newpat.validation import integrity


@pytest.fixture
def catalog(tmp_path):
    return ReferenceCatalog(tmp_path / "prefs" / "references.json", language="en")


def fasta(tmp_path, data=b">first chromosome\r\nACGT\r\nNntc\r\na\r\n>second\nAgc"):
    path = tmp_path / "sample.fa"
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("size", [0, 7, 8, 9, 15, 16, 33, 255])
def test_full_reference_digest_keeps_order_across_read_boundaries(tmp_path, monkeypatch, size):
    monkeypatch.setattr(integrity, "_BLOCK_SIZE", 8)
    monkeypatch.setattr(integrity, "_READ_AHEAD_MINIMUM", 8)
    data = bytes(range(size))
    path = fasta(tmp_path, data)
    expected = hashlib.sha256(data).hexdigest()
    assert references._file_sha256(path) == expected
    with patch.object(ThreadPoolExecutor, "submit", side_effect=RuntimeError("threads unavailable")) as submit:
        assert references._file_sha256(path) == expected
        assert submit.call_count == int(size >= 8)


def test_failed_read_ahead_aborts_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(integrity, "_READ_AHEAD_MINIMUM", 1)
    monkeypatch.setattr(integrity, "_BLOCK_SIZE", 8)
    with fasta(tmp_path).open("rb") as stream:
        reader = Mock(wraps=stream)
        reader.read.side_effect = [stream.read(8), OSError("read failed")]
        with pytest.raises(OSError, match="read failed"):
            integrity.reference_sha256(reader)


def test_full_check_rejects_unsampled_edit_after_review(tmp_path, monkeypatch, catalog):
    from newpat.errors import InputValidationError
    from newpat.experiments.workflow_inputs import ReviewedReference

    monkeypatch.setattr(integrity, "_READ_AHEAD_MINIMUM", 4096)
    monkeypatch.setattr(integrity, "_BLOCK_SIZE", 4096)
    monkeypatch.setattr(references, "_FULL_PREVIEW_LIMIT", 4096)
    path = fasta(tmp_path, b">chr1\n" + b"ACGT\n" * 8192)
    entry = catalog.register("custom", path)
    reviewed = ReviewedReference(path, entry["fasta_sha256"], entry["index_sha256"])
    reviewed.recheck()
    original_stamp = references._stamp
    stamp = original_stamp(path)
    with path.open("r+b") as stream:
        stream.seek(8192)
        stream.write(b"T")
    monkeypatch.setattr(references, "_stamp", lambda p: stamp if p == path else original_stamp(p))
    assert catalog.list()["entries"][0]["available"]
    with pytest.raises(ValidationError, match="missing or changed"):
        catalog.resolve(entry["id"])
    with pytest.raises(InputValidationError, match=path.name):
        reviewed.recheck()


def test_local_registration_index_restart_and_replacement(tmp_path, catalog):
    path = fasta(tmp_path)
    original = path.read_bytes()
    entry = catalog.register("custom", path)
    assert path.read_bytes() == original
    assert Path(entry["index"]).read_bytes() == b"first\t9\t19\t4\t6\nsecond\t3\t42\t3\t3\n"
    assert entry["naming"] == "other" and entry["available"] and entry["contigs"] == 2
    assert catalog.register("custom", path) == entry
    restored = ReferenceCatalog(catalog.path, language="en")
    assert restored.list()["entries"] == [entry]
    assert restored.resolve(entry["id"]) == entry
    path.write_bytes(original.replace(b"Agc", b"TGC"))
    assert not catalog.list()["entries"][0]["available"]
    with pytest.raises(ValidationError, match="missing or changed"):
        catalog.resolve(entry["id"])
    replacement = catalog.register("custom", path)
    assert replacement["id"] != entry["id"] and catalog.list()["entries"] == [replacement]
    path.unlink()
    assert not restored.list()["entries"][0]["available"]


@pytest.mark.parametrize("changed_file", ["fasta", "index"])
def test_same_metadata_rewrite_invalidates_registered_reference(tmp_path, catalog, monkeypatch, changed_file):
    path = fasta(tmp_path)
    entry = catalog.register("custom", path)
    target = Path(entry[changed_file])
    metadata = references._stamp
    old_stamp = metadata(target)
    original = target.read_bytes()
    updated = original.replace(b"Agc", b"TGC") if changed_file == "fasta" else original.replace(b"first", b"other")
    assert updated != original and len(updated) == len(original)
    target.write_bytes(updated)

    # Simulate the same file identity, size and timestamps after an in-place write.
    monkeypatch.setattr(references, "_stamp", lambda p: old_stamp if p == target else metadata(p))
    restored = ReferenceCatalog(catalog.path, language="en")
    assert not restored.list()["entries"][0]["available"]
    with pytest.raises(ValidationError, match="missing or changed"):
        restored.resolve(entry["id"])
    if changed_file == "fasta":
        replacement = restored.register("custom", path)
        assert replacement["id"] != entry["id"] and replacement["available"]
        assert restored.list()["entries"] == [replacement]
    else:
        with pytest.raises(ValidationError):
            restored.register("custom", path)


def test_legacy_metadata_only_reference_requires_explicit_reimport(tmp_path, catalog):
    path = fasta(tmp_path)
    old = catalog.register("custom", path)
    legacy = {key: old[key] for key in ("id", "build", "label", "fasta", "index", "naming", "contigs", "index_sha256")}
    legacy["stamps"] = {}
    for filename in (path, Path(old["index"])):
        stat = filename.stat()
        legacy["stamps"][filename.name] = [
            stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
        ]
    catalog.path.write_text(json.dumps({"schema_version": 1, "entries": [legacy]}), encoding="utf-8")
    restored = ReferenceCatalog(catalog.path, language="en")
    assert not restored.list()["entries"][0]["available"]
    with pytest.raises(ValidationError, match="missing or changed"):
        restored.resolve(old["id"])
    verified = restored.register("custom", path)
    assert verified["id"] != old["id"] and verified["available"]
    assert restored.list()["entries"] == [verified]
    assert restored.resolve(verified["id"]) == verified


@pytest.mark.parametrize(("header", "notation"), [("chr1", "chr"), ("1", "unprefixed"), ("NC_000001.10", "accession")])
def test_family_selection_uses_index_geometry_and_nuclear_lengths(tmp_path, catalog, monkeypatch, header, notation):
    # Scale the dictionary to keep registration and on-disk test data small.
    assert references._PRIMARY["grch37"][0] == 249250621
    assert references._PRIMARY["grch38"][0] == 248956422
    monkeypatch.setitem(references._PRIMARY, "grch37", (12,) + references._PRIMARY["grch37"][1:])
    path = fasta(tmp_path, (f">{header}\nACGTAC\nNNNNNN\n").encode())
    entry = catalog.register("grch37", path)
    assert entry["naming"] == notation and entry["build"] == "grch37"
    with pytest.raises(ValidationError, match="dictionary"):
        catalog.register("grch38", path)
    assert [x["id"] for x in catalog.list()["builds"]] == ["grch37", "grch38", "custom"]


def test_names_and_mitochondrial_contigs_do_not_establish_assembly(tmp_path, catalog):
    path = fasta(tmp_path, b">chrM\nACGT\n")
    hg = path.rename(tmp_path / "hg38.fa")
    with pytest.raises(ValidationError, match="No nuclear chromosome"):
        catalog.register("grch38", hg)


def test_different_fasta_indexes_with_matching_first_name_and_size(tmp_path, catalog):
    path = fasta(tmp_path, b">first\nAAAA\n>differ\nTGCA\n")
    index = build_fasta_index(path)
    index.write_bytes(index.read_bytes().replace(b"differ", b"second"))
    with pytest.raises(ValidationError, match="indexes do not match"):
        catalog.register("custom", path)


def test_shared_catalog_concurrent_register_is_idempotent(tmp_path, catalog):
    path = fasta(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: catalog.register("custom", path)["id"], range(8)))
    assert len(set(ids)) == len(catalog.list()["entries"]) == 1


@pytest.mark.parametrize("data", [b">a\nAAAA\nAA\nAAAA\n", b">z\nAC\n>z\nTT\n", b">a\n>z\nAC\n",
                                  b"not fasta\n", b">chr1\nAC GT\n"])
def test_invalid_fasta_leaves_input_and_registry_intact(tmp_path, catalog, data):
    path = fasta(tmp_path, data)
    with pytest.raises(ValidationError):
        catalog.register("custom", path)
    assert path.read_bytes() == data
    assert not Path(str(path) + ".fai").exists() and not catalog.path.exists()


def test_native_picker_cancel_register_resolve_and_no_network(tmp_path, catalog):
    file = fasta(tmp_path)
    picker = Mock(pick_files=Mock(side_effect=[None, [file]]))
    app = DesktopApplication(host=picker, service=SimpleNamespace(reference_catalog=lambda _: catalog))
    try:
        assert app.call("references.list", {})["entries"] == []
        assert app.call("references.register", {"build": "custom"}) == {"cancelled": True}
        result = app.call("references.register", {"build": "custom", "language": "en"})
        assert app.call("references.resolve", {"id": result["entry"]["id"]}) == result
    finally:
        app.server.close()


def test_bad_registry_not_overwritten_by_new_import(tmp_path, catalog):
    catalog.path.parent.mkdir()
    invalid = json.dumps({"schema_version": 1, "entries": [{"id": "missing"}]})
    catalog.path.write_text(invalid)
    with pytest.raises(ValidationError, match="Cannot read"):
        catalog.register("custom", fasta(tmp_path))
    assert catalog.path.read_text() == invalid


def test_bgzf_seeks_and_checks_real_dictionary_across_blocks(tmp_path, catalog, monkeypatch):
    first = b">chrTest\nAAAA\n"
    second = b">second\nTTTT\n"
    path = tmp_path / "genome.fa.bgzf"
    cfirst = bgzf_block(first)
    path.write_bytes(cfirst + bgzf_block(second) + bgzf_block(b""))
    index = Path(str(path) + ".fai")
    index.write_bytes(b"chrTest\t4\t9\t4\t5\nsecond\t4\t22\t4\t5\n")
    gzi = Path(str(path) + ".gzi")
    gzi.write_bytes(struct.pack("<QQQ", 1, len(cfirst), len(first)))
    entry = catalog.register("custom", path)
    assert entry["compressedIndex"] == str(gzi)
    metadata = references._stamp
    gzi_stamp = metadata(gzi)
    with monkeypatch.context() as patch:
        patch.setattr(references, "_stamp", lambda p: gzi_stamp if p == gzi else metadata(p))
        gzi.write_bytes(struct.pack("<QQQ", 1, 0, len(first)))
        with pytest.raises(ValidationError, match="missing or changed"):
            catalog.resolve(entry["id"])
        repaired = catalog.register("custom", path)
        assert repaired["available"] and Path(repaired["compressedIndex"]).read_bytes() == struct.pack(
            "<QQQ", 1, len(cfirst), len(first))
        assert repaired["fasta"] != str(path) and gzi.read_bytes() == struct.pack("<QQQ", 1, 0, len(first))
    gzi.write_bytes(struct.pack("<QQQ", 1, len(cfirst), len(first)))
    index.write_bytes(index.read_bytes().replace(b"second", b"wrongx"))
    assert catalog.register("custom", path) == repaired
    assert b"wrongx" in index.read_bytes()
    # The .bgzf suffix and leftover indexes do not turn an ordinary gzip
    # stream into BGZF. It gets an independently indexed canonical copy.
    path.write_bytes(gzip.compress(first + second))
    restored = catalog.register("custom", path)
    assert Path(restored["fasta"]).read_bytes() == first + second
    assert "compressedIndex" not in restored and restored["available"]


@pytest.mark.skipif(not shutil.which("samtools"), reason="native FASTA index interoperability requires samtools")
def test_bgzf_picker_repairs_both_indexes_and_samtools_seeks_across_blocks(tmp_path, catalog):
    dna = b"ACGT" * 50_000
    raw = b">first desc\r\n" + b"".join(dna[p:p + 79] + b"\r\n" for p in range(0, len(dna), 79))
    source = tmp_path / "custom.fa.gz"
    packed = b"".join(bgzf_block(raw[p:p + 63_000]) for p in range(0, len(raw), 63_000)) + bgzf_block(b"")
    source.write_bytes(packed)
    stale = Path(str(source) + ".fai")
    stale.write_text("first\t200000\t1\t80\t81\n")
    picker = Mock(pick_files=Mock(return_value=[source]))
    app = DesktopApplication(host=picker, service=SimpleNamespace(reference_catalog=lambda _: catalog))
    try:
        entry = app.call("references.register", {"direct": True, "build": "custom", "language": "en"})["entry"]
    finally:
        app.server.close()
    assert catalog.resolve(entry["id"]) == entry and catalog.register("custom", source) == entry
    assert source.read_bytes() == packed and not Path(str(source) + ".gzi").exists()
    assert Path(entry["fasta"]).read_bytes() == packed
    oracle = tmp_path / "oracle.fa.gz"
    oracle.write_bytes(packed)
    subprocess.run(["samtools", "faidx", oracle], check=True)
    for suffix in (".fai", ".gzi"):
        assert Path(entry["fasta"] + suffix).read_bytes() == Path(str(oracle) + suffix).read_bytes()
    result = subprocess.check_output(["samtools", "faidx", entry["fasta"], "first:60864-60884", "first:198432-198452"])
    assert result.splitlines()[1::2] == [dna[60863:60884], dna[198431:198452]]


def test_concurrent_bgzf_repair_reuses_a_single_valid_cache(tmp_path, catalog):
    source = tmp_path / "ref.fa.gz"
    source.write_bytes(bgzf_block(b">chr1\nACGT\n") + bgzf_block(b""))
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: catalog.register("custom", source)["id"], range(8)))
    assert len(set(ids)) == 1
    entry = catalog.resolve(ids[0])
    assert entry["available"] and list(Path(entry["fasta"]).parent.parent.iterdir()) == [Path(entry["fasta"]).parent]


def test_single_long_unwrapped_contig_can_be_indexed_and_reopened(tmp_path, catalog):
    path = fasta(tmp_path, b">single\n" + b"A" * (1024 * 1024 + 1) + b"\r\n")
    entry = catalog.register("custom", path)
    assert catalog.resolve(entry["id"])["available"]
    assert Path(entry["index"]).read_text().split()[1:] == ["1048577", "8", "1048577", "1048579"]


@pytest.mark.parametrize("sampled", [True, False])
def test_large_reference_list_is_bounded_and_resolution_checks_every_byte(tmp_path, catalog, monkeypatch, sampled):
    path = fasta(tmp_path, b">first\n" + b"A" * (2 * 1024 * 1024) + b"\n")
    metadata = references._stamp
    fasta_stamp = metadata(path)
    monkeypatch.setattr(references, "_stamp", lambda p: fasta_stamp if p == path else metadata(p))
    entry = catalog.register("custom", path)
    assert catalog.register("custom", path) == entry
    assert catalog.resolve(entry["id"]) == entry
    with path.open("r+b") as stream:
        stream.seek(path.stat().st_size - 2 if sampled else 700_000)
        stream.write(b"T")

    # Count bytes on the FASTA itself; index and registry reads have separate costs.
    with monkeypatch.context() as patch:
        open_file = Path.open
        read_sizes = []

        @contextmanager
        def track_reads(self, *args, **kwargs):
            with open_file(self, *args, **kwargs) as stream:
                if self != path:
                    yield stream
                    return
                observed = Mock(spec=stream, wraps=stream)
                def read(*arguments):
                    data = stream.read(*arguments)
                    read_sizes.append(len(data))
                    return data
                observed.read.side_effect = read
                observed.readinto.side_effect = AssertionError("Full FASTA digest during listing")
                yield observed

        patch.setattr(Path, "open", track_reads)
        assert catalog.list()["entries"][0]["available"] == (not sampled)
        assert 0 < sum(read_sizes) < 128 * 1024
    with pytest.raises(ValidationError, match="missing or changed"):
        catalog.resolve(entry["id"])
    replacement = catalog.register("custom", path)
    assert replacement["id"] != entry["id"]
    assert catalog.resolve(replacement["id"]) == replacement


def test_read_only_directory_help(tmp_path, catalog, monkeypatch):
    path = fasta(tmp_path)
    def readonly(*args, **kwargs):
        raise PermissionError("read-only")
    monkeypatch.setattr(references.tempfile, "NamedTemporaryFile", readonly)
    with pytest.raises(ValidationError, match="writable folder"):
        catalog.register("custom", path)


def test_cancel_and_failed_index_do_not_publish(tmp_path):
    path = fasta(tmp_path)
    with pytest.raises(RuntimeError, match="cancelled"):
        build_fasta_index(path, check_cancel=Mock(side_effect=RuntimeError("cancelled")))
    assert list(tmp_path.iterdir()) == [path]


def test_refseq_accession_version_must_match_the_selected_family(tmp_path, catalog, monkeypatch):
    monkeypatch.setitem(references._PRIMARY, "grch37", (4,) + references._PRIMARY["grch37"][1:])
    path = fasta(tmp_path, b">NC_000001.11\nAGCT\n")
    with pytest.raises(ValidationError, match="dictionary"):
        catalog.register("grch37", path)


def test_blank_lines_between_fasta_records_match_faidx(tmp_path, catalog):
    path = fasta(tmp_path, b">a\nACGT\n\n>b\nTC\n\n")
    entry = catalog.register("custom", path)
    assert Path(entry["index"]).read_bytes() == b"a\t4\t3\t4\t5\nb\t2\t12\t2\t3\n"


@pytest.mark.parametrize("compressed", [False, True])
def test_interior_line_geometry_incompatible_with_fai(tmp_path, catalog, compressed):
    # The first line, final base, chromosome size and total byte length still match.
    data = b">chr1\nACGT\nAC\nGTACGT\nACGT\nACGT\n"
    path = tmp_path / ("wrong.fa.bgz" if compressed else "wrong.fa")
    path.write_bytes(bgzf_block(data) + bgzf_block(b"") if compressed else data)
    if compressed:
        Path(str(path) + ".gzi").write_bytes(struct.pack("<Q", 0))
    Path(str(path) + ".fai").write_bytes(b"chr1\t20\t6\t4\t5\n")
    with pytest.raises(ValidationError, match="Cannot index|indexes do not match"):
        catalog.register("custom", path)
    assert catalog.list()["entries"] == []


def test_interior_gzi_entry_checked_even_in_one_contig(tmp_path, catalog):
    chunks = [b">chr1\nACGT\n", b"ACGT\n", b"TGCA\n"]
    blocks = [bgzf_block(chunk) for chunk in chunks]
    path = tmp_path / "sequence.fa.gz"
    path.write_bytes(b"".join(blocks) + bgzf_block(b""))
    Path(str(path) + ".fai").write_bytes(b"chr1\t12\t6\t4\t5\n")
    gzi = Path(str(path) + ".gzi")
    gzi.write_bytes(struct.pack("<QQQQQ", 2, len(blocks[0]), len(chunks[0]),
                                len(blocks[0]) + len(blocks[1]), len(chunks[0]) + len(chunks[1])))
    entry = catalog.register("custom", path)
    assert entry["fasta_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert entry["gzi_sha256"] == hashlib.sha256(gzi.read_bytes()).hexdigest()
    # Offset of the middle block is wrong, both contig endpoints remain correct.
    data = bytearray(gzi.read_bytes())
    data[16] += 1
    gzi.write_bytes(data)
    repaired = catalog.register("custom", path)
    assert repaired["available"] and repaired["gzi_sha256"] == entry["gzi_sha256"]
    assert Path(repaired["fasta"]).read_bytes() == path.read_bytes()
    assert gzi.read_bytes() == data


def test_existing_index_with_long_lines_and_sam_contig_name(tmp_path):
    from newpat.desktop.references import indexed_reference_identity
    count = 1024 * 1024 + 1
    path = tmp_path / "long.fa"
    path.write_bytes(b">chr@10|test\n" + (b"A" * count + b"\r\n") * 2 + b"GT")
    index = Path(str(path) + ".fai")
    index.write_text(f"chr@10|test\t{2*count+2}\t13\t{count}\t{count+2}\n")
    identity = indexed_reference_identity(path, index)
    assert identity["fasta_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_htslib_index_of_single_unterminated_sequence(tmp_path, catalog):
    path = fasta(tmp_path, b">a\nAC")
    Path(str(path) + ".fai").write_bytes(b"a\t2\t3\t2\t3\n")
    assert catalog.register("custom", path)["available"]


@pytest.mark.parametrize("kind", ["zip", "gzip", "nested-gzip"])
def test_reference_archive_picker_creates_reusable_sequence_and_igv_locus(tmp_path, catalog, kind):
    from newpat.desktop.igv import LocalIGV

    sequence = b">chr1 description\r\nACGT\r\nTGCA\r\n>chrX\nTTTA\n"
    source = tmp_path / ("genome.fa.gz" if kind == "gzip" else "download.zip")
    member = "data/assembly.fa.gz" if kind == "nested-gzip" else "data/assembly.fa"
    if kind == "gzip":
        source.write_bytes(gzip.compress(sequence))
    else:
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as packed:
            packed.writestr("README.md", "Sequence set")
            packed.writestr("__MACOSX/._assembly.fa", "metadata")
            packed.writestr(member, gzip.compress(sequence) if kind == "nested-gzip" else sequence)
    snapshot = (source.read_bytes(), source.stat().st_mtime_ns)
    picker = Mock(pick_files=Mock(return_value=[source]))
    app = DesktopApplication(host=picker, service=SimpleNamespace(reference_catalog=lambda _: catalog))
    try:
        entry = app.call("references.register", {"direct": True, "build": "custom", "language": "en"})["entry"]
        assert "zip" in picker.pick_files.call_args.args[1][0]["extensions"]
    finally:
        app.server.close()
    assert catalog.register("custom", source) == entry
    assert entry["archive"]["sha256"] == hashlib.sha256(snapshot[0]).hexdigest()
    assert entry["fasta_sha256"] == hashlib.sha256(sequence).hexdigest()
    assert entry["label"] == source.name and entry["available"]
    path, index = Path(entry["fasta"]), Path(entry["index"])
    assert path.is_relative_to(catalog.path.parent) and path.read_bytes() == sequence
    assert not Path(str(source) + ".fai").exists()
    assert not Path(str(source) + ".gzi").exists()
    assert (source.read_bytes(), source.stat().st_mtime_ns) == snapshot
    if kind != "gzip":
        assert entry["archive_member"] == member
    source.unlink()
    assert ReferenceCatalog(catalog.path).resolve(entry["id"])["fasta"] == str(path)
    viewer = LocalIGV(lambda p: {"url": p.as_uri()}, language="en")
    config = viewer.prepare({"reference": {"fasta": str(path), "index": str(index),
                                           "fasta_sha256": entry["fasta_sha256"], "index_sha256": entry["index_sha256"]},
                             "tracks": [], "locus": "chr1:3-6"})
    assert config["locus"] == "chr1:3-6"
    assert config["reference"]["fastaURL"] == path.as_uri()
    with path.open("rb") as stream:
        _, length, offset, bases, width = index.read_text().splitlines()[0].split("\t")
        assert int(length) == 8
        actual = bytearray()
        for position in range(2, 6):
            row, col = divmod(position, int(bases))
            stream.seek(int(offset) + row * int(width) + col)
            actual.extend(stream.read(1))
        assert actual == b"GTTG"


@pytest.mark.parametrize("names", [[], ["a.fa", "b.fasta"], ["../outside.fa"]])
def test_bad_fasta_member_count_leaves_registry_and_input_intact(tmp_path, catalog, names):
    source = tmp_path / "bad.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("README.md", "data")
        for name in names:
            archive.writestr(name, b">chr1\nA\n")
    with pytest.raises(ValidationError, match="exactly one FASTA|regular"):
        catalog.register("custom", source)
    assert not catalog.path.exists()
    assert not list((catalog.path.parent / "reference-genomes" / "imported").iterdir())
    assert not (tmp_path / "outside.fa").exists()


def test_archive_reimport_concurrent_cache_and_content_change(tmp_path, catalog):
    source = tmp_path / "sample.fa.gz"
    content = b">chr1\nACGT\n"
    source.write_bytes(gzip.compress(content))
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: catalog.register("custom", source)["id"], range(8)))
    assert len(set(ids)) == 1
    old = catalog.resolve(ids[0])
    old_fasta = Path(old["fasta"])
    replacement = b">chr1\nTGCA\n"
    source.write_bytes(gzip.compress(replacement))
    new = catalog.register("custom", source)
    assert new["id"] != old["id"] and catalog.list()["entries"] == [new]
    assert old_fasta.read_bytes() == content   # archived experiments still address the original sequence
    assert Path(new["fasta"]).read_bytes() == replacement


@pytest.mark.parametrize("initial", ["gzip", "bgzf"])
def test_source_replaced_while_registering_keeps_newer_reference(tmp_path, catalog, monkeypatch, initial):
    source = tmp_path / "source.fa.gz"
    raw = b">chr1\nAAAA\n"
    if initial == "gzip":
        source.write_bytes(gzip.compress(raw))
    else:
        source.write_bytes(bgzf_block(raw) + bgzf_block(b""))
        Path(str(source) + ".fai").write_bytes(b"chr1\t4\t6\t4\t5\n")
        Path(str(source) + ".gzi").write_bytes(bytes(8))
    # Reproduce Windows timestamps deterministically, even on a POSIX host.
    stamp = references._stamp
    original_stamp = stamp(source)
    monkeypatch.setattr(references, "_STAMP_HAS_CHANGE_TIME", False)
    monkeypatch.setattr(references, "_stamp", lambda p: original_stamp if p == source else stamp(p))
    changed = b">chr1\nGGGG\n"
    lock = references.settings_file_lock
    latest = {}

    @contextmanager
    def finish_newer_import_first(path):
        if path == catalog.path and not latest:
            latest["started"] = True
            source.write_bytes(gzip.compress(changed))
            latest["entry"] = catalog.register("custom", source)
        with lock(path):
            yield

    monkeypatch.setattr(references, "settings_file_lock", finish_newer_import_first)
    with pytest.raises(ValidationError, match="changed during import"):
        catalog.register("custom", source)
    entry = latest["entry"]
    assert catalog.list()["entries"] == [entry] and catalog.resolve(entry["id"]) == entry
    cached = Path(entry["fasta"])
    assert cached.read_bytes() == changed and list(cached.parent.parent.iterdir()) == [cached.parent]


def test_archive_reimport_repairs_unsampled_cache_damage(tmp_path, catalog, monkeypatch):
    raw = b">chr1\n" + b"A" * (2 * 1024**2) + b"\n"
    source = tmp_path / "source.fa.gz"
    source.write_bytes(gzip.compress(raw))
    entry = catalog.register("custom", source)
    damaged = Path(entry["fasta"])
    metadata = references._stamp
    stamp = metadata(damaged)
    with damaged.open("r+b") as output:
        output.seek(700_000)  # outside all three listing windows
        output.write(b"T")
    monkeypatch.setattr(references, "_stamp", lambda p: stamp if p == damaged else metadata(p))
    assert catalog.list()["entries"][0]["available"]
    with pytest.raises(ValidationError, match="missing or changed"):
        catalog.resolve(entry["id"])
    repaired = catalog.register("custom", source)
    assert repaired["id"] != entry["id"] and catalog.list()["entries"] == [repaired]
    assert Path(repaired["fasta"]).read_bytes() == raw and catalog.resolve(repaired["id"]) == repaired


def test_small_bgzf_and_gzip_with_misleading_suffix(tmp_path, catalog):
    raw = b">chr1\nTGCA\n"
    source = tmp_path / "genome.fa.gz"
    source.write_bytes(bgzf_block(raw) + bgzf_block(b""))
    prepared = catalog.register("custom", source)
    assert prepared["available"] and prepared["fasta"] != str(source)
    assert Path(prepared["compressedIndex"]).read_bytes() == bytes(8)
    assert not Path(str(source) + ".fai").exists() and not Path(str(source) + ".gzi").exists()
    Path(str(source) + ".fai").write_bytes(b"chr1\t4\t6\t4\t5\n")
    Path(str(source) + ".gzi").write_bytes(bytes(8))
    assert catalog.register("custom", source)["fasta"] == str(source)
    for mislabeled in (tmp_path / "genome.zip", source):
        mislabeled.write_bytes(gzip.compress(raw))
        entry = catalog.register("custom", mislabeled)
        assert entry["archive"]["format"] == "gzip" and Path(entry["fasta"]).read_bytes() == raw
    assert len(catalog.list()["entries"]) == 2  # one current entry for each source path
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("genome.fa", raw)
    assert catalog.register("custom", source)["archive"]["format"] == "zip"
    source.write_bytes(bgzf_block(raw) + bgzf_block(b""))
    restored = catalog.register("custom", source)
    entries = catalog.list()["entries"]
    assert restored["fasta"] == str(source) and len(entries) == 2 and all(e["available"] for e in entries)


def test_corrupt_archive_and_failed_catalog_write_leave_no_partial(tmp_path, catalog, monkeypatch):
    source = tmp_path / "partial.fa.gz"
    source.write_bytes(gzip.compress(b">chr1\nACGT\n")[:-1])
    with pytest.raises(ValidationError, match="Cannot prepare"):
        catalog.register("custom", source)
    source.write_bytes(gzip.compress(b">chr1\nACGT\n"))
    replace = references.os.replace
    def fail_publish(src, dest):
        if dest == catalog.path:
            raise OSError("no space")
        return replace(src, dest)
    monkeypatch.setattr(references.os, "replace", fail_publish)
    with pytest.raises(OSError, match="no space"):
        catalog.register("custom", source)
    assert not catalog.path.exists()
    assert not list((catalog.path.parent / "reference-genomes" / "imported").iterdir())

@pytest.mark.parametrize("kind", ["zip", "gzip"])
def test_reference_cache_refuses_output_when_disk_budget_is_too_small(tmp_path, catalog, monkeypatch, kind):
    from newpat.desktop import reference_imports

    raw = b">chr1\nACGT\n"
    if kind == "zip":
        source = tmp_path / "small.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("test.fna", raw)
    else:
        source = tmp_path / "small.fa.gz"
        source.write_bytes(gzip.compress(raw))
    monkeypatch.setattr(reference_imports.shutil, "disk_usage", lambda _: SimpleNamespace(free=16 * 1024**2 + 2))
    with pytest.raises(ValidationError, match="free disk space"):
        catalog.register("custom", source)
    assert source.is_file() and not catalog.path.exists()
    assert not list((catalog.path.parent / "reference-genomes" / "imported").iterdir())


def test_resolve_checks_legacy_layout_and_rejects_conflicting_index_digests(tmp_path, catalog):
    path = fasta(tmp_path)
    entry = catalog.register("custom", path)
    doc = json.loads(catalog.path.read_bytes())
    stored, = doc["entries"]
    del stored["validated_layout"]
    catalog.path.write_text(json.dumps(doc), encoding="utf-8")
    with patch.object(references, "verify_layout", wraps=references.verify_layout) as check:
        assert catalog.resolve(entry["id"]) == entry
        check.assert_called_once()
    stored["validated_layout"] = True
    stored["index_sha256"] = "0" * 64
    catalog.path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValidationError, match="missing or changed"):
        catalog.resolve(entry["id"])
    assert catalog.register("custom", path) == entry
    assert catalog.resolve(entry["id"]) == entry


@pytest.mark.parametrize("sep", [b"\n", b"\r\n"])
def test_regular_fasta_rows_check_separator_positions_and_every_byte(sep):
    from newpat_scientific.reference_index import _regular_rows

    row = b"ACGT" + sep
    rows = row * 3
    assert _regular_rows(rows, 4, sep, 3)
    assert not _regular_rows(rows[:-1], 4, sep, 3)
    for pos in range(len(row)):
        offset = len(row) + pos
        for value in range(256):
            data = rows[:offset] + bytes([value]) + rows[offset + 1:]
            expected = (33 <= value <= 126 and value != ord(">")) if pos < 4 else value == row[pos]
            assert _regular_rows(data, 4, sep, 3) == expected
    # A misplaced separator must fail even when the sequence of non-symbol bytes is identical.
    assert not _regular_rows(row + b"ACG" + sep + b"T" + row, 4, sep, 3)
