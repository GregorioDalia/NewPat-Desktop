"""Exact postnatal products, nearby values and their archived interpretations."""
from decimal import Decimal
import math
from pathlib import Path

import pytest

from newpat.desktop.analysis_report import build_report, report_cases
from newpat.desktop.results import ResultsStore
from newpat_scientific.cpin_precision import PostnatalProduct, publish_cpin_precision
from newpat_scientific.errors import ValidationError
from newpat_scientific.files import FrequencyRow
from newpat_scientific.settings import normalize_settings
from test_gui_results import artifact, make_run, table, validation, write_json


def _product(factors, *, marker="SNP", **overrides):
    settings = normalize_settings("cpin", overrides)
    frequencies = {}
    product = PostnatalProduct(marker, settings, frequencies)
    for position, (frequency, allele, transmission) in enumerate(factors, 1):
        key = ("1", position) if marker == "SNP" else ("1", position, position + 1)
        if allele is None:
            status = "no_obligatory_allele"
            entry = FrequencyRow(position, {}, Decimal(frequency), Decimal(0), [])
        else:
            status = "match" if transmission else "mismatch"
            column = "Ref_f.pop" if allele == "REF" else "Alt_f.pop"
            entry = FrequencyRow(position, {column: frequency}, Decimal(1), Decimal(0), [])
        frequencies[key] = entry
        product.add({"Required_paternal_allele": allele, "Paternity_status": status,
                     "Paternal_transmission": str(transmission)}, Path("sites"), position, key)
    return product


@pytest.mark.parametrize("direction", [-math.inf, math.inf])
@pytest.mark.parametrize("marker", ["DNP", "SNP"])
@pytest.mark.parametrize("bound", [-4, 4, -2, 2, 0])
def test_exact_product_is_proven_even_when_log_is_an_adjacent_double(marker, bound, direction):
    # 0.5 / 0.25, 1 / (REF + ALT) with a total of 1.25, then a mismatch.
    # The first two terms multiply to 1.6. A weight of 0.00001
    # divided by 0.000016 * 10^-bound gives the final exact power of ten.
    settings = {f"mismatch_probability_{marker.lower()}": 1e-5,
                "log_cpi_lower": min(-1, bound), "log_cpi_upper": max(1, bound)}
    product = _product([("0,25", "ALT", .5), ("1.25", None, None),
                        (f"1.6e{-5-bound}", "REF", 0)], marker=marker, **settings)
    native = str(math.nextafter(bound, direction))
    cpi, log = product.refinement({"Log10_CPI": native}, 3)
    assert Decimal(log) == bound and Decimal(cpi) == Decimal(10) ** bound
    published = {"CPI": cpi, "Log10_CPI": log, "Log10_CPI_native": native}
    assert product.refinement(published, 3) is None
    with pytest.raises(ValidationError):
        product.refinement({**published, "Log10_CPI": native}, 3)
    with pytest.raises(ValidationError):
        product.refinement({**published, "Log10_CPI_native": "garbage"}, 3)


@pytest.mark.parametrize("frequency,limit,side", [
    ("0.0001000000000000000000000000000000000000000001", 4, -1),
    ("0.0000999999999999999999999999999999999999999999", 4, 1),
    ("0.50000000000000000000001", math.log10(2), -1),
    ("0.4999999999999999", math.log10(2), 1),
])
def test_neighbours_never_use_the_equality_rule(frequency, limit, side):
    product = _product([(frequency, "ALT", 1)], log_cpi_upper=limit)
    _, log = product.refinement({"Log10_CPI": str(limit)}, 1)
    assert Decimal(log).compare(Decimal(str(limit))) == side


@pytest.mark.parametrize("bound,decisive", [(4, False), (4, True), (-4, False), (-4, True), (0, False)])
def test_resolved_decimals_reach_both_report_formats_and_survive_reopening(tmp_path, bound, decisive):
    run = make_run(tmp_path, "cpin", marker="SNP")
    work = run / "work"
    work.mkdir()
    summary = "output/Summary_Postnatal_CPI.txt"
    settings = "output/scientific-settings.json"
    upper, lower = (0, -4) if not bound else (4, -4)
    arguments = dict(log_cpi_lower=lower, log_cpi_upper=upper,
                     log_cpi_exclude_at_lower=decisive, log_cpi_include_at_upper=decisive)
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin", "parameters": arguments})
    rows, updates = {}, {}
    for i, factor in enumerate(("1.00000000000000000001", "1", "0.99999999999999999999")):
        name = f"trio{i}"
        estimate = str(bound if i != 1 else math.nextafter(bound, math.inf))
        row = dict(Trio=name, Marker_type="SNP", CPI=str(10 ** bound), Log10_CPI=estimate,
                   N_sites="1", Mismatch_probability="0.001")
        rows[name] = row, {"N_sites": 1}
        # HET/HET uses the decimal sum. For negative limits use a mismatch.
        if bound == -4:
            product = _product([(factor + "e-1", "ALT", 0)], mismatch_probability_snp=1e-5, **arguments)
        else:
            product = _product([(factor + f"e{-bound}", None, None)], **arguments)
        updates[name] = product.refinement(row, 1)
    table(run / summary, row, [r.values() for r, _ in rows.values()])
    original = (run / summary).read_bytes()
    publish_cpin_precision({"work_dir": work}, run / summary, rows, updates)
    assert (work / "native-Summary_Postnatal_CPI.txt").read_bytes() == original
    validation(run, "cpin", {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    expected = ["inconclusive"] * 3
    if bound == -4:
        expected[0] = "unfavorable"
        if decisive:
            expected[1] = "unfavorable"
    else:
        expected[2] = "favorable"
        if decisive:
            expected[1] = "favorable"
    for language in ("it", "en"):
        store = ResultsStore(tmp_path, language=language)
        entries = store.overview("example")["modules"][0]["entries"]
        assert [e["summary"]["conclusion"]["category"] for e in entries] == expected
        for i, case in enumerate(report_cases(store, "example")):
            log = updates[f"trio{i}"][1]
            assert entries[i]["summary"]["guide_band"]["log_value"] == log
            for detailed in (False, True):
                report = build_report(store, "example", case["id"], detailed=detailed)
                assert report["outcome_category"] == expected[i]
                displayed = report["facts"][int(detailed)]["value"]
                assert displayed == (log.replace(".", ",") if language == "it" else log)


def test_distant_results_do_not_require_long_exact_products(monkeypatch):
    product = _product([("0.34127816", "ALT", 1)] * 10_000)
    def unexpected(*args):
        raise AssertionError("Unexpected high-precision product")
    monkeypatch.setattr("newpat_scientific.cpin_precision._decision_values", unexpected)
    assert product.refinement({"Log10_CPI": str(-10_000 * math.log10(.34127816))}, 10_000) is None


def test_exact_unit_products_and_insufficient_precision_cannot_be_confused():
    product = _product([("1.00000000", None, None)] * 1000)
    assert product.refinement({"Log10_CPI": "0"}, 1000) is None
    assert not product.factors
    # A hostile decimal may require more digits than the bounded logarithm.
    # No classification or silent equality may escape the validator.
    ambiguous = _product([("1." + "0" * 1500 + "1", None, None)])
    with pytest.raises(ValidationError, match="precision"):
        ambiguous.refinement({"Log10_CPI": "0"}, 1)


def test_decimal_recheck_cannot_override_a_conflicting_native_product():
    product = _product([("0.001", "ALT", 1)])
    with pytest.raises(ValidationError, match="original frequency factors"):
        product.refinement({"Log10_CPI": "4.000000000000001"}, 1)
