"""Technical comparisons must preserve identities, missing values and exact decimals."""
import hashlib
import json

import pytest

from scripts.compare_validation_tables import main


def files(root, reference, observed):
    a, b = root / "expected", root / "observed"
    a.write_bytes(reference.encode())
    b.write_bytes(observed.encode())
    return [str(a), str(b)]


def test_aligns_both_dnp_positions_and_hashes_the_exact_input_bytes(tmp_path, capsys):
    expected = "\ufeffchr\tpos1\tpos2\tN_REF\tGT\r\n01\t2\t3\t40\t0/1\r\n1\t2\t3\t0\tNA\r\n"
    actual = "GT\tN_REF\tchr\tpos1\tpos2\tadditional\nNA\t0.0\t1\t2\t3\tx\n0/1\t4e1\t01\t2\t3\ty\n"
    args = files(tmp_path, expected, actual)
    assert main(args + ["--key", "chr", "--key", "pos1", "pos2", "--numeric", "N_REF", "--text", "GT"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["comparison"] == "equal"
    assert result["keys"] == ["chr", "pos1", "pos2"]
    assert result["matched_rows"] == 2
    assert result["reference_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    assert result["observed_sha256"] == hashlib.sha256(actual.encode()).hexdigest()
    assert result["columns"]["N_REF"]["equal"] == 2
    assert result["columns"]["GT"] == {"equal": 1, "both_na": 1, "different": 0}


def test_distinguishes_precision_missing_values_and_changes_in_membership(tmp_path, capsys):
    header = "Pair,Log10_CPI_medianFF,Min_coverage\n"
    expected = header + '"private,identifier",4.0000000000000001,NA\nsecond,4,0\n'
    observed = header + 'third,4,0\n"private,identifier",4,0\n'
    args = files(tmp_path, expected, observed)
    assert main(args + ["--format", "csv", "--key", "Pair", "--numeric", "Log10_CPI_medianFF",
                        "Min_coverage"]) == 1
    output = capsys.readouterr().out
    assert "private" not in output and "4.0000000000000001" not in output
    result = json.loads(output)
    assert result["comparison"] == "differences"
    assert result["missing_rows"] == result["extra_rows"] == result["matched_rows"] == 1
    assert result["first_missing_reference_line"] == 3
    assert result["first_extra_observed_line"] == 2
    for column in result["columns"].values():
        assert column["different"] == 1
        assert column["first_difference"] == {"reference_line": 2, "observed_line": 3}


def test_unclassified_and_undetermined_remain_distinct(tmp_path, capsys):
    header = "Sample\tFetal_sex\n"
    args = files(tmp_path, header + "cfDNA\tNot classified\n", header + "cfDNA\tUndetermined\n")
    assert main(args + ["--key", "Sample", "--text", "Fetal_sex"]) == 1
    assert json.loads(capsys.readouterr().out)["columns"]["Fetal_sex"]["different"] == 1


@pytest.mark.parametrize("data", ["", "sample\tNA\n"])
def test_no_equal_result_without_comparable_observations(tmp_path, capsys, data):
    table = "id\tvalue\n" + data
    assert main(files(tmp_path, table, table) + ["--key", "id", "--numeric", "value"]) == 3
    assert json.loads(capsys.readouterr().out)["comparison"] == "no_comparable_values"


@pytest.mark.parametrize("invalid", [
    "id\tvalue\nprivate\t7\nprivate\t8\n", "id\tvalue\tvalue\nprivate\t1\t1\n",
    "id\tvalue\n\t4\n", "id\tvalue\nNA\t4\n", "id\twrong\nprivate\t0\n",
    "id\tvalue\nprivate\t\n", "id\tvalue\nprivate\tNaN\n", "id\tvalue\nprivate\tInf\n",
    "id\tvalue\nprivate\t1_000\n", "id\tvalue\nprivate\n", 'id\tvalue\n"private\t0',
])
def test_malformed_data_on_either_side_fails_without_exposing_values(tmp_path, capsys, invalid):
    paths = files(tmp_path, "id\tvalue\nprivate\t0\n", invalid)
    for args in (paths, paths[::-1]):
        with pytest.raises(SystemExit) as exc:
            main(args + ["--key", "id", "--numeric", "value"])
        assert exc.value.code == 2
        output = capsys.readouterr()
        assert not output.out and "private" not in output.err


def test_rejects_self_comparison_and_ambiguous_column_selection(tmp_path):
    paths = files(tmp_path, "id\tn\na\t1\n", "id\tn\na\t1\n")
    for args in ([paths[0], paths[0], "--key", "id", "--numeric", "n"],
                 paths + ["--key", "id"], paths + ["--key", "id", "--numeric", "n", "--text", "n"],
                 paths + ["--key", "id", "--text", "id"]):
        with pytest.raises(SystemExit) as exc:
            main(args)
        assert exc.value.code == 2
