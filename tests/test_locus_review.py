import hashlib

import pytest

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
    selection = {"source_sha256": page["source_sha256"], "loci": [search["rows"][0]["locus"]]}
    audit = filter_counts(source, "DNP", selection, destination=dest)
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
