"""Both CPI adapters must identify an allele mismatch before requesting any native output."""
from pathlib import Path
import os

import pytest

from newpat.desktop.plan import prepare_analysis
from newpat_scientific.cpi import prepare_cpi
from newpat_scientific.cpin import prepare_cpin
from newpat_scientific.errors import LocalizedValidationError
from newpat_scientific.executor import _preflight
from newpat_scientific.files import require_population_frequencies
from test_gui_service import GuiFixture
from test_workflow_five_modules import plan_for


@pytest.mark.parametrize("names,bases", [
    ("REF", "A"), ("alt", "G"), ("REF\tref\tALT", "A\tA\tG"),
    ("REF\t Alt \tALT", "A\tG\tG"), ("ref\tALT", "T\tt"),
    ("REF\tALT", "N\tA"), ("REF\tALT", "AA\tC"), ("Ref\tAlt", "A\t"),
])
def test_frequency_metadata_is_optional_as_an_unambiguous_pair(tmp_path, names, bases):
    population = tmp_path / "population.tsv"
    population.write_text(f"chr\tpos\t{names}\tRef_f.pop\tAlt_f.pop\n1\t10\t{bases}\t0.8\t0.2\n")
    with pytest.raises(LocalizedValidationError, match="REF and .*ALT") as exc:
        require_population_frequencies(population, "SNP", language="en")
    assert "REF" in exc.value.translations["it"] and population.name in str(exc.value)


@pytest.mark.parametrize("workflow", ["cpi", "cpin"])
@pytest.mark.parametrize("marker", ["SNP", "DNP"])
def test_adapters_validate_orientation_and_only_normalize_the_working_copy(tmp_path, workflow, marker):
    snp = marker == "SNP"
    cols, panel_key, count_key, frequency_key = (
        ("chr\tpos", "1\t100000", "chr1\t100000.0", "1\t1e5") if snp else
        ("chr\tpos1\tpos2", "1\t100000\t100001", "chr1\t100000.0\t100001", "1\t1e5\t100001.0"))
    ref, alt = ("A", "T") if snp else ("AA", "TC")
    population = tmp_path / "pop.tsv"
    panel = tmp_path / "panel.tsv"
    panel.write_text(f"{cols}\tREF\tALT\n{panel_key}\t{ref}\t{alt}\n")
    samples = []
    for name in (["MotherM", "FatherF"] if workflow == "cpi" else ["MotherM", "FatherF", "ChildC"]):
        source = tmp_path / f"{name}.txt"
        source.write_text(f"{cols}\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                          f"{count_key}\t{ref}\t{alt}\t50\t50\t0\t100\n")
        samples.append({"name": source.name, "path": str(source)})
    options = (dict(pairs="M:F", cutoff_mode="all", cutoffs=[]) if workflow == "cpi" else
               dict(trios="M:F:C", child_prefix="Child", markers=None))
    run = tmp_path / "run"
    request = dict(schema_version=1, workflow=workflow, marker_type=marker, samples=samples,
                   mother_prefix="Mother", father_prefix="Father", popfreq=str(population),
                   work_dir=str(run / "work"), out_dir=str(run / "output"), **options)
    prepare = prepare_cpi if workflow == "cpi" else prepare_cpin
    header = f'{cols}\t"Alt"\tref\tRef_f.pop\tAlt_f.pop\n'
    population.write_text(header + f"{frequency_key}\t{ref}\t{alt}\t0,25\t0,75\n")
    with pytest.raises(LocalizedValidationError, match="pop.tsv.*100000"):
        prepare(request)
    assert not run.exists()
    # The panel and counts must each be checked, even before a count exists for this site.
    if workflow == "cpi":
        request.update(cutoff_mode="panel", cutoffs=[dict(label="", path=str(panel))])
    else:
        request["markers"] = str(panel)
    saved = [Path(s["path"]).read_text() for s in samples]
    for s, text in zip(samples, saved):
        Path(s["path"]).write_text(text.splitlines()[0] + "\n")
    with pytest.raises(LocalizedValidationError, match="panel.tsv.*100000"):
        prepare(request)
    assert not run.exists()
    for s, text in zip(samples, saved):
        Path(s["path"]).write_text(text)
    population.write_text(header + f"{frequency_key}\t{alt.lower()}\t{ref}\t0,75\t0,25\n")
    original = population.read_bytes()
    argv = prepare(request)
    staged = Path(argv[argv.index("--popfreq") + 1])
    assert staged != population and population.read_bytes() == original
    assert staged.read_text() == (f"{cols}\tALT\tREF\tRef_f.pop\tAlt_f.pop\n"
                                  f"chr{frequency_key}\t{alt.lower()}\t{ref}\t0,75\t0,25\n")


@pytest.mark.skipif(os.name == "nt", reason="Engine plans require absolute Linux paths")
def test_preflight_cannot_reuse_a_shared_samples_check_for_a_different_population(tmp_path):
    plan = plan_for(called=False)
    for sample in plan["samples"]:
        path = tmp_path / (sample["id"] + ".tsv")
        path.write_text("chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n1\t100\tA\tT\t50\t50\t0\t100\n")
        sample["path"] = str(path)
    plan["steps"] = plan["steps"][1:]
    for step, pair in zip(plan["steps"], ["A\tT", "T\tA"]):
        freq = tmp_path / (step["id"] + ".tsv")
        freq.write_text(f"chr\tpos\tref\tALT\tRef_f.pop\tAlt_f.pop\nchr1\t1e2\t{pair}\t0.5\t0.5\n")
        step["inputs"]["popfreq"] = str(freq)
    with pytest.raises(LocalizedValidationError, match="mother.tsv.*postnatal.tsv"):
        _preflight(plan, tmp_path / "run", {"cpi": Path(__file__), "cpin": Path(__file__)})
    assert not (tmp_path / "run").exists()


class TestFrequencyPreview(GuiFixture):
    def test_preview_checks_selected_calls_or_imports_in_both_languages(self):
        for workflow in ("cpi", "cpin"):
            for marker, freq, columns, key, wrong in (
                ("snp", self.snp_freq, "pos", "2", "A\tC"),
                ("dnp", self.dnp_freq, "pos1\tpos2", "2\t3", "AT\tCG"),
            ):
                freq.write_text(f"chr\t{columns}\tref\tALT\tRef_f.pop\tAlt_f.pop\n1\t{key}\t{wrong}\t0.4\t0.6\n")
                for caller in ("tables", marker):
                    draft = self.draft(caller, **{marker: [workflow]})
                    for language, text in (("en", "alleles differ"), ("it", "alleli REF/ALT discordanti")):
                        with self.subTest(workflow=workflow, caller=caller, language=language):
                            with self.assertRaisesRegex(LocalizedValidationError, text) as exc:
                                prepare_analysis(draft, self.layout, language=language)
                            self.assertIn(freq.name, str(exc.exception))
        self.assertFalse(self.layout.runs_dir.exists())
