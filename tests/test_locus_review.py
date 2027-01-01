import hashlib
import os
from unittest.mock import patch

import pytest

from newpat.desktop.result_tables import PageIndexCache
from newpat_scientific import locus_review
from newpat_scientific.errors import ValidationError
from newpat_scientific.locus_review import filter_counts, review_page, validate_review


def test_overlapping_dnp_review_keeps_bytes_original_and_cursor_independent(tmp_path):
    source, dest = tmp_path / "source.txt", tmp_path / "filtered.txt"
    header = b"\xef\xbb\xbfchr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\r\n"
    first = b"chr1\t10\t11\tAC\tGT\t5\t0\t0\r\n"
    second = b"chr1\t11\t12\tTA\tCG\t0\t5\t0"
    original = header + first + second
    source.write_bytes(original)
    page = review_page(source, "DNP", offset=1, limit=1)
    assert page["rows"][0]["locus"] == ["chr1", 11, 12]
    search = review_page(source, "DNP", query="chr1:10")
    assert search["matched"] == 1 and search["source_sha256"] == page["source_sha256"]
    for lang in ("it", "en"):
        for query in ("chr1:10–11", "chr1:10-11", "10–11"):
            assert review_page(source, "DNP", query=query, language=lang) == search
    selection = {"source_sha256": page["source_sha256"], "loci": [search["rows"][0]["locus"]],
                 "reasons": ["Verifica in IGV"]}
    audit = filter_counts(source, "DNP", selection, destination=dest)
    assert audit["loci"] == selection["loci"] and audit["reasons"] == selection["reasons"]
    assert dest.read_bytes() == header + second
    assert (audit["retained"], audit["filtered_sha256"]) == (1, hashlib.sha256(header + second).hexdigest())
    assert source.read_bytes() == original
    with pytest.raises(FileExistsError):
        filter_counts(source, "DNP", selection, destination=dest)
    assert dest.read_bytes() == header + second


def test_changed_absent_and_empty_y_never_publish_a_partial_copy(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    src.write_text("chr\tpos\tN_REF\tN_ALT\tN_Other\nchr1\t2\t4\t0\t0\nchrY\t9\t0\t0\t0\n")
    sha = review_page(src, "SNP")["source_sha256"]
    for digest, coord, message in ((sha, ["chrY", 9], "no loci remain for Y"),
                                    (sha, ["Y", 9], "absent"), ("a" * 64, ["chr1", 2], "has changed")):
        with pytest.raises(ValidationError, match=message):
            filter_counts(src, "SNP", {"source_sha256": digest, "loci": [coord]}, required_regions=("y",), destination=dest)
        assert not dest.exists()
    assert filter_counts(src, "SNP", {"source_sha256": sha, "loci": [["chr1", 2]]},
                         required_regions=("y",), destination=dest)["retained"] == 1
    assert "chrY\t9\t0\t0\t0" in dest.read_text()


def test_review_preserves_whole_quoted_tsv_records_and_rejects_malformed_text(tmp_path):
    source, dest = tmp_path / "source.tsv", tmp_path / "filtered.tsv"
    header = b"\nchr\tpos\tN_REF\tN_ALT\tN_Other\tcomment\r\n"
    keep = b'chr1\t1\t10\t0\t0\t"first\r\nline"\r\n'
    drop = b'chr1\t2\t10\t0\t0\t"second\r\nline"'
    source.write_bytes(header + keep + drop)
    page = review_page(source, "SNP")
    assert [row["locus"] for row in page["rows"]] == [["chr1", 1], ["chr1", 2]]
    filter_counts(source, "SNP", {"source_sha256": page["source_sha256"], "loci": [["chr1", 2]]}, destination=dest)
    assert dest.read_bytes() == header + keep
    source.write_bytes(header + keep + drop[:-1])
    with pytest.raises(ValidationError, match="invalid count-table text"):
        review_page(source, "SNP")


@pytest.mark.parametrize("loci", [[["1", True]], [["1", -1]], [["1", 1], ["1", 1]], [["1", 1, 2]]])
def test_invalid_selections_are_rejected(loci):
    with pytest.raises(ValidationError):
        validate_review({"source_sha256": "a" * 64, "loci": loci}, "SNP")


@pytest.mark.parametrize("reasons", [None, "text", [], ["a", "b"], [True], ["x" * 501], ["one\ntwo"]])
def test_invalid_or_misaligned_reasons_are_rejected(reasons):
    with pytest.raises(ValidationError, match="reason"):
        validate_review({"source_sha256": "a" * 64, "loci": [["1", 1]], "reasons": reasons}, "SNP")


def test_cpi_rejects_conflicting_reasons_across_chromosome_aliases():
    step = {"workflow": "cpin", "inputs": {"trios": [{"id": "one"}]}, "parameters": {"locus_reviews": {
        "mother": {"loci": [["1", 10]], "reasons": ["one"]},
        "father": {"loci": [["chr1", 10]], "reasons": ["two"]}}}}
    with pytest.raises(ValidationError, match="Conflicting"):
        locus_review.cpi_loci(step)
    step["inputs"]["trios"].append({"id": "two"})
    with pytest.raises(ValidationError, match="one CPI family"):
        locus_review.cpi_loci(step)


@pytest.mark.parametrize("whitespace", [False, True])
def test_indexed_pages_match_whole_file_scans_across_records_and_filtered_gaps(tmp_path, monkeypatch, whitespace):
    source = tmp_path / "source.txt"
    sep = " " if whitespace else "\t"
    comment = '"one line"' if whitespace else '"first\r\nsecond"'
    header = sep.join(("chr", "pos", "REF", "ALT", "N_REF", "N_ALT", "N_Other", "comment"))
    records = [sep.join(("chr1", str(i), "A", "G" if i % 17 == 0 else "T", "2", "0", "0", comment))
               for i in range(1, 2001)]
    source.write_bytes(("\ufeff\r\n" + header + "\r\n" + "\r\n\r\n".join(records)).encode())
    # Force multiple stride changes without storing a large test fixture.
    monkeypatch.setattr(locus_review, "_INITIAL_STRIDE", 8)
    monkeypatch.setattr(locus_review, "_MAX_CHECKPOINTS", 12)
    cache = PageIndexCache()
    for query in ("", "g", "CHR1:19", "missing"):
        first = review_page(source, "SNP", query=query, indexes=cache)
        assert first["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        assert first["total"] == first["retained"] == 2000
        for offset in (max(0, first["matched"] - 4), 12, 0, first["matched"] + 1):
            expected = review_page(source, "SNP", query=query, offset=offset, limit=19)
            assert review_page(source, "SNP", query=query.upper(), offset=offset, limit=19, indexes=cache) == expected


def test_seek_skips_prefix_and_apply_rechecks_the_whole_original(tmp_path):
    source = tmp_path / "source.tsv"
    source.write_bytes(b"chr\tpos\tN_REF\tN_ALT\tN_Other\n" + b"".join(
        f"1\t{i}\t2\t0\t0\n".encode() for i in range(1, 2049)))
    cache = PageIndexCache()
    initial = review_page(source, "SNP", indexes=cache)
    with patch.object(locus_review, "locus_key", wraps=locus_review.locus_key) as visited:
        page = review_page(source, "SNP", indexes=cache, offset=1792, limit=3)
        assert [row["locus"] for row in page["rows"]] == [["1", 1793], ["1", 1794], ["1", 1795]]
        if source.stat().st_ino and source.stat().st_ctime_ns:
            assert visited.call_count == 3
    before = source.stat()
    replacement = tmp_path / "other.tsv"
    replacement.write_bytes(source.read_bytes().replace(b"1\t1\t2", b"1\t1\t9", 1))
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(source)
    current = review_page(source, "SNP", indexes=cache)
    assert current["rows"][0]["N_REF"] == "9"
    assert current["source_sha256"] != initial["source_sha256"]
    with pytest.raises(ValidationError, match="has changed"):
        filter_counts(source, "SNP", {"source_sha256": page["source_sha256"], "loci": [["1", 1793]]})


def test_index_is_not_published_if_the_source_changes_during_the_read(tmp_path, monkeypatch):
    source = tmp_path / "source.tsv"
    source.write_bytes(b"chr\tpos\tN_REF\tN_ALT\tN_Other\n1\t1\t2\t0\t0\n")
    cache = PageIndexCache()
    original = locus_review.locus_key

    def append_once(*args):
        monkeypatch.setattr(locus_review, "locus_key", original)
        with source.open("ab") as stream:
            stream.write(b"1\t2\t3\t0\t0\n")
        return original(*args)

    monkeypatch.setattr(locus_review, "locus_key", append_once)
    with patch.object(cache, "put") as put, pytest.raises(ValidationError, match="cambiata"):
        review_page(source, "SNP", indexes=cache, language="it")
    put.assert_not_called()
    assert review_page(source, "SNP", indexes=cache)["total"] == 2
