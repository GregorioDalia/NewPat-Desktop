"""Verify repeatable pages, bounded work and file identity through the desktop result reader."""
from concurrent.futures import ThreadPoolExecutor
import csv
import os
from types import SimpleNamespace

import pytest

from newpat.desktop import result_tables
from newpat.desktop.results import ResultsStore
from test_gui_results import file_named, make_run, table


@pytest.fixture
def rows_read(monkeypatch):
    observed = []
    checked = result_tables._checked_records

    def count(reader, width):
        observed.append(0)
        for fields in checked(reader, width):
            observed[-1] += 1
            yield fields

    monkeypatch.setattr(result_tables, "_checked_records", count)
    return observed


@pytest.mark.parametrize(("extension", "delimiter", "ending"), [
    ("csv", ",", "\r"), ("tsv", "\t", "\r\n"), ("csv", ",", "\n")])
def test_filtered_pages_seek_across_empty_blocks_and_preserve_native_rows(tmp_path, rows_read, extension, delimiter, ending):
    run = make_run(tmp_path)
    path = run / f"output/paging.{extension}"
    columns = ["site", "tag", "note"]
    expected = []
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=delimiter, lineterminator=ending, quoting=csv.QUOTE_ALL)
        writer.writerow(columns)
        for i in range(6500):
            if i % 53 == 0:
                writer.writerow([])
            site = ("\ufeff" if i % 128 == 0 else "") + str(i)
            note = f'Straße{delimiter}"声"\r\nè' + ("à" * 10000 if i in (127, 6200) else "")
            tag = "yes" if i < 150 or 6200 <= i < 6350 else "no"
            cells = [site, tag, note]
            writer.writerow(cells)
            if tag == "yes":
                expected.append((i, dict(zip(columns, cells))))
    store = ResultsStore(tmp_path)
    file_id = file_named(store, path.name)["id"]
    filters = {"tag": ["yes", "not present"]}
    first = store.table("example", file_id, limit=3, query="STRASSE", filters=filters)
    assert first["rows"] == [r for _, r in expected[:3]]
    assert rows_read[-1] == 6500

    for offset, limit in ((145, 18), (128, 2), (290, 40), (3, 10), (300, 10), (9999, 10)):
        scans = len(rows_read)
        page = store.table("example", file_id, offset, limit, query="straße",
                           filters={"tag": ["not present", "yes", "yes"]})
        selected = expected[offset:offset + limit]
        assert page["rows"] == [r for _, r in selected] and page["row_numbers"] == [i for i, _ in selected]
        assert (page["total"], page["matched"], page["has_more"]) == (6500, 300, offset + limit < 300)
        if selected:
            assert 0 < rows_read[-1] < 300
        else:
            assert len(rows_read) == scans
    raw_number, expected_row = expected[151]
    details = store.table("example", file_id, offset=raw_number, limit=1)
    assert details["rows"] == [expected_row] and details["row_numbers"] == [raw_number]


@pytest.mark.parametrize("replace", [False, True])
def test_same_size_edit_or_replacement_invalidates_cached_counts_with_restored_mtime(tmp_path, rows_read, replace):
    run = make_run(tmp_path)
    path = run / "output/cells.tsv"
    table(path, ["number", "tag"], ([i, "old"] for i in range(550)))
    store = ResultsStore(tmp_path)
    file_id = file_named(store, path.name)["id"]
    assert store.table("example", file_id, filters={"tag": "old"})["matched"] == 550
    before = path.stat()
    content = path.read_bytes().replace(b"old", b"new", 1)
    target = path.with_suffix(".tmp") if replace else path
    target.write_bytes(content)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    if replace:
        target.replace(path)
    page = store.table("example", file_id, offset=400, limit=2, filters={"tag": ["old"]})
    assert rows_read[-1] == 550 and page["matched"] == 549 and page["row_numbers"] == [401, 402]
    with path.open("ab") as stream:
        stream.write(b"incomplete\r\n")
    with pytest.raises(ValueError, match="riga 552"):
        store.table("example", file_id, offset=2, limit=1, filters={"tag": "old"})


def test_change_during_a_cached_read_rejects_the_page(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    path = run / "output/cells.tsv"
    table(path, ["number"], ([i] for i in range(600)))
    store = ResultsStore(tmp_path, language="en")
    file_id = file_named(store, path.name)["id"]
    store.table("example", file_id)
    checked = result_tables._checked_records

    def change(reader, width):
        for i, fields in enumerate(checked(reader, width)):
            if i == 0:
                with path.open("ab") as stream:
                    stream.write(b"600\r\n")
            yield fields

    with monkeypatch.context() as patch:
        patch.setattr(result_tables, "_checked_records", change)
        with pytest.raises(ValueError, match="changed while reading"):
            store.table("example", file_id, offset=500, limit=2)
    assert store.table("example", file_id, offset=600, limit=1)["row_numbers"] == [600]


def test_missing_change_time_falls_back_to_full_reads(tmp_path, monkeypatch, rows_read):
    run = make_run(tmp_path)
    path = run / "output/cells.tsv"
    table(path, ["number"], ([i] for i in range(600)))
    store = ResultsStore(tmp_path)
    file_id = file_named(store, path.name)["id"]
    named = path.stat()
    fstat = os.fstat

    def unstamped(fd):
        opened = fstat(fd)
        if os.path.samestat(named, opened):
            return SimpleNamespace(st_dev=opened.st_dev, st_ino=opened.st_ino, st_size=opened.st_size,
                                   st_mtime_ns=opened.st_mtime_ns, st_ctime_ns=0)
        return opened

    monkeypatch.setattr(result_tables.os, "fstat", unstamped)
    for offset in (0, 400):
        page = store.table("example", file_id, offset=offset, limit=1)
        assert page["row_numbers"] == [offset] and rows_read[-1] == 600


def test_index_compaction_and_eviction_keep_each_filter_and_file_separate(tmp_path, rows_read, monkeypatch):
    monkeypatch.setattr(result_tables, "_INITIAL_ROW_STRIDE", 2)
    monkeypatch.setattr(result_tables, "_MAX_CHECKPOINTS", 4)
    monkeypatch.setattr(result_tables, "_MAX_VIEWS", 2)
    run = make_run(tmp_path)
    for name in ("first", "second"):
        table(run / f"output/{name}.tsv", ["number", "sample"], ([i, name] for i in range(101)))
    store = ResultsStore(tmp_path)
    first, second = [file_named(store, name + ".tsv")["id"] for name in ("first", "second")]
    store.table("example", first)
    store.table("example", first, query="absent")
    page = store.table("example", first, offset=76, limit=3)
    assert 0 < rows_read[-1] < 101 and page["row_numbers"] == [76, 77, 78]
    page = store.table("example", second, offset=90, limit=1)
    assert page["rows"] == [{"number": "90", "sample": "second"}] and rows_read[-1] == 101
    assert store.table("example", first, offset=80, limit=2)["row_numbers"] == [80, 81]
    assert rows_read[-1] < 101
    assert store.table("example", first, query="absent")["matched"] == 0 and rows_read[-1] == 101
    indexes = list(store._table_indexes._indexes.values())
    assert len(indexes) == 2 and all(len(index.checkpoints) <= 4 for index in indexes)


def test_concurrent_requests_use_independent_file_positions(tmp_path):
    run = make_run(tmp_path)
    path = run / "output/cells.tsv"
    table(path, ["number", "tag"], ([i, i % 3] for i in range(2400)))
    store = ResultsStore(tmp_path)
    file_id = file_named(store, path.name)["id"]
    def verify(request):
        tag, offset = request
        page = store.table("example", file_id, offset=offset, limit=7, filters={"tag": str(tag)})
        expected = [n * 3 + tag for n in range(offset, offset + 7)]
        assert page["matched"] == 800 and page["row_numbers"] == expected
        assert page["rows"] == [{"number": str(i), "tag": str(tag)} for i in expected]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(verify, [(tag, offset) for offset in (0, 460, 110, 700) for tag in (0, 1, 0, 2)]))


def test_interactive_verified_table_reuses_digest_and_rejects_replaced_result(tmp_path, monkeypatch, rows_read):
    from newpat.errors import DesktopMessageError
    from test_gui_results import artifact, validation

    run = make_run(tmp_path)
    path = run / "output/cells.tsv"
    table(path, ["number", "sample"], ([i, "Mother"] for i in range(1200)))
    relative = "output/cells.tsv"
    original = artifact(run, relative)
    validation(run, "contamination", {"sites": original})
    store = ResultsStore(tmp_path, language="en")
    file = file_named(store, path.name)
    digest = file["recorded_sha256"]
    calls = []
    real_digest = result_tables.hashlib.file_digest

    def counted(stream, *args, **kwargs):
        if stream.name == str(path):
            calls.append(stream.name)
        return real_digest(stream, *args, **kwargs)

    monkeypatch.setattr(result_tables.hashlib, "file_digest", counted)

    def read(**kw):
        return store.table("example", file["id"], expected_version=digest, **kw)

    assert read()["total"] == 1200
    assert read(offset=600, limit=1)["rows"][0]["sample"] == "Mother"
    assert rows_read[-1] < 256
    assert read(query="Mother")["matched"] == 1200
    assert len(calls) == 1
    # Replace even with size and mtime identical. Diagnostic browsing must
    # neither silently reuse a digest nor confer trust on the new bytes.
    stamp = path.stat()
    copy = path.with_suffix(".tmp")
    copy.write_bytes(path.read_bytes().replace(b"Mother", b"Father"))
    os.utime(copy, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    copy.replace(path)
    diagnostic = store.table("example", file["id"], diagnostic=True)
    assert diagnostic["file"]["diagnostic"] and diagnostic["rows"][0]["sample"] == "Father"
    for query in ("", "Father"):
        with pytest.raises(DesktopMessageError) as changed:
            read(query=query)
        assert changed.value.code == "table_changed"
    # Even a new inventory must not switch the previous window's version.
    validation(run, "contamination", {"sites": artifact(run, relative)})
    with pytest.raises(DesktopMessageError) as changed:
        read()
    assert changed.value.code == "table_changed"
    assert store.table("example", file["id"])["rows"][0]["sample"] == "Father"


def test_unsigned_table_version_covers_replacement_and_removal(tmp_path):
    from newpat.errors import DesktopMessageError

    run = make_run(tmp_path)
    path = run / "output/legacy.tsv"
    table(path, ["GT"], [["0/0"]])
    store = ResultsStore(tmp_path)
    file = file_named(store, path.name)
    params = {"expected_version": file["table_version"]}
    assert store.table("example", file["id"], **params)["rows"] == [{"GT": "0/0"}]
    table(path, ["GT"], [["0/1"], ["1/1"]])
    for removed in (False, True):
        if removed:
            path.unlink()
        with pytest.raises(DesktopMessageError) as changed:
            store.table("example", file["id"], **params)
        assert changed.value.code == "table_changed"


@pytest.mark.parametrize("signed", [False, True])
def test_summary_seeds_unfiltered_pages_without_skipping_first_verification(tmp_path, rows_read, monkeypatch, signed):
    from test_gui_results import artifact, validation

    run = make_run(tmp_path, "snp-call", marker="SNP")
    local = "output/SNPcall_output.txt"
    path = run / local
    notes = [f"voce {n} ß\t\"test\"\n続き" for n in range(4100)]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\r\n")
        writer.writerow(["GT", "total_count", "note"])
        for n, note in enumerate(notes):
            if n % 17 == 0:
                writer.writerow([])
            writer.writerow(["0/1", "1.2e2" if n % 2 else "120", note])
    if signed:
        validation(run, "snp-call", {"sites": artifact(run, local)})
    monkeypatch.setattr(result_tables, "_MAX_CHECKPOINTS", 8)
    store = ResultsStore(tmp_path)
    view = store.open_view("example")
    entry = view["overview"]["modules"][0]["entries"][0]
    assert entry["read_observations"] == 4100 * 120 and rows_read == [4100]
    file = next(f for f in view["files"] if f["name"] == path.name)
    version = file.get("recorded_sha256") or file["table_version"]
    assert ("table_version" in file) is not signed
    assert "table_version" not in view["overview"]["modules"][0]["files"][0]

    calls = []
    real = result_tables.hashlib.file_digest

    def counted(stream, *args, **kwargs):
        if stream.name == str(path):
            calls.append(stream.name)
        return real(stream, *args, **kwargs)

    monkeypatch.setattr(result_tables.hashlib, "file_digest", counted)
    for offset in (0, 2047, 4048, 4099):
        page = store.table("example", file["id"], offset=offset, limit=9, expected_version=version)
        assert [r["note"] for r in page["rows"]] == notes[offset:offset+9]
        assert page["total"] == page["matched"] == 4100
        assert page["row_numbers"] == list(range(offset, min(offset+9, 4100)))
        assert rows_read[-1] <= 1033
    assert len(calls) == int(signed)
    filtered = store.table("example", file["id"], query="4099 SS", expected_version=version)
    assert rows_read[-1] == 4100 and filtered["row_numbers"] == [4099]


def test_short_or_invalid_scans_never_publish_an_index(tmp_path, rows_read):
    from test_gui_results import artifact

    run = make_run(tmp_path)
    path = run / "output/cells.tsv"
    table(path, ["number"], [[n] for n in range(500)])
    digest = artifact(run, "output/cells.tsv")["sha256"]
    indexes = result_tables.PageIndexCache()
    with result_tables.open_table(path, digest=digest, mismatch="changed", indexes=indexes) as (_, rows):
        assert next(rows) == ["0"]
    assert not indexes._indexes
    with pytest.raises(ValueError, match="changed"):
        with result_tables.open_table(path, digest="1"*64, mismatch="changed", indexes=indexes) as (_, rows):
            assert len(list(rows)) == 500
    assert not indexes._indexes
    with path.open("a", encoding="utf-8") as f:
        f.write("incomplete\trow\n")
    with pytest.raises(ValueError, match="501|502"):
        with result_tables.open_table(path, digest=None, mismatch="changed", indexes=indexes) as (_, rows):
            list(rows)
    assert not indexes._indexes


def test_replacement_after_summary_never_uses_an_old_table(tmp_path):
    from newpat.errors import DesktopMessageError
    from test_gui_results import artifact, validation

    run = make_run(tmp_path, "snp-call", marker="SNP")
    relative = "output/SNPcall_output.txt"
    path = run / relative
    table(path, ["GT", "total_count"], [["0/1", "1"]] * 900)
    validation(run, "snp-call", {"sites": artifact(run, relative)})
    store = ResultsStore(tmp_path)
    view = store.open_view("example")
    descriptor = next(f for f in view["files"] if f["name"] == path.name)
    mtime = path.stat().st_mtime_ns
    path.write_bytes(path.read_bytes().replace(b"0/1", b"1/1"))
    os.utime(path, ns=(mtime, mtime))
    with pytest.raises(DesktopMessageError) as changed:
        store.table("example", descriptor["id"], expected_version=descriptor["recorded_sha256"])
    assert changed.value.code == "table_changed"
