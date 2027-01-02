# Scientific workflow plan contract

A plan identifies samples, analysis steps and their input and output relationships. The Linux image contains the `newpat_scientific` engine, which implements `schema_version: 1` independently of the host OS or interface language.

`validate-plan --plan FILE` checks the structure and dependencies and returns JSON. It works without the sample files and starts no R or samtools process. File content, reference compatibility and output checks belong to execution.

`execute-plan --plan FILE --run-dir DIR` runs plans containing DNPcall, SNPcall, contamination, prenatal CPI, postnatal CPI and fetal sex. Both callers produce typed count tables accepted by contamination and both CPI analyses. Each SNPcall step processes one BAM, CRAM or single-sample pileup. Multiple steps can share a panel. Use `execute` to run a single module.

The desktop command `workflow analyze` and menu **W → 5** build DNP branches, SNP branches, or both, starting from alignments or existing tables. Each branch can select its own subset of Contamination, prenatal and postnatal CPI. The client generates the JSON from the confirmed menu selections or CLI arguments.

Before each R invocation, the engine performs the [input content checks](INPUT_VALIDATION.md) used by single-module analyses. Each step keeps its normalized panels and `work/input-validation.json`. The engine verifies outputs before passing them to dependent steps. Numerical warnings appear in `artifacts.quality_warnings`. They preserve the original R tables and flag results that need scientific interpretation.

## Request structure

A request contains `schema_version`, `samples` and `steps`. It may also include `presentation`. Unknown fields and missing required fields cause validation errors. The caller must supply required orchestration options. Omitted scientific options take their defaults from the engine registry. The engine records the effective settings for each step.

Each entry in `samples` has three required fields and one optional field for BAM files.

| Field | Meaning |
| --- | --- |
| `id` | Sample identity within the plan, independent of the filename. |
| `kind` | `bam` for BAM and CRAM alignments, `dnp-table`, `snp-table` or `snp-pileup`. The alignment mode for SNPcall is also named `bam` for both formats. |
| `path` | Absolute POSIX path inside the container. |
| `index` | Optional for a `.bam` file only. Omit for a fresh temporary index. |

Explicit choices require the engine capability `alignment_indexes` with value `verified-bai-v1`. For each BAM, the client can send one of the following objects.

- `{"mode":"export"}` stages one copy of the generated index in `index-exports/` under the workflow root. The basename is the zero-based sample position in the normalized plan. The extension is `.bai` or `.csi`. The host verifies the input and staged digest, publishes without replacement to the requested folder and removes the staging copy. Host destinations never enter the plan.
- `{"mode":"external","path":"/workspace/inputs/selected/0.bai","sha256":"…"}` requires a read-only BAI path and the full 64-character lowercase hex digest of the selected bytes. The client must confirm the association for the current experiment. The engine verifies the snapshot against the entire original BAM before admission. A mismatch stops the plan. There is no implicit switch to a generated index.

For explicit requests, `workflow-state.json` records `alignment_indexes` by sample ID. The engine reports verification or staging, while the host records [final export outcomes](RUNS.md#private-index-records).

Sample, step, pair and trio identifiers contain 1–64 ASCII characters. The first character must be a letter. Subsequent characters may be letters, digits, `_` or `-`. Identifiers must be unique even when compared without regard to case. Each reference must match the declared spelling exactly. Two samples cannot register the same path string. The validator compares path strings without resolving symlinks, hard links or other names for the same physical file.

Use the container paths assigned by the client when it mounts inputs, such as `/workspace/inputs/sample_a.bam`. A Windows host path such as `D:\dati\sample.bam` is invalid here. Paths cannot contain `.` or `..` components, repeated slashes, backslashes or control characters. Values are literal. The contract accepts no shell commands or arbitrary programs and performs no variable, command, template or glob expansion.

Every entry in `steps` contains exactly `id`, `workflow`, `inputs` and `parameters`. The value of `workflow` selects the module.

| Workflow | Required fields in `inputs` | Orchestration parameters |
| --- | --- | --- |
| `dnp-call` | `samples` (list of BAM or CRAM alignment IDs), `reference` (FASTA), `panel` (DNP panel) | `parallel` (Boolean) |
| `snp-call` | `sample` (BAM, CRAM or pileup ID), `reference` (FASTA or `null`), `panel` (SNP panel) | `mode` (`bam` or `pileup`) |
| `contamination` | `samples` (list of table references), `panel` (coordinate panel) | No module-specific required field |
| `cpi` | `pairs` (explicit pairs), `popfreq` (population frequencies), `cutoffs` (selected panels) | `cutoff_mode` (`all`, `panel` or `named`), optional finite `err_const` in `(0, 1]` |
| `cpin` | `trios` (explicit trios), `popfreq` (population frequencies), `markers` (panel with REF/ALT alleles or `null`) | No module-specific required field |
| `fetal-sex` | Table IDs from one maternal cfDNA sample or caller output references for the same maternal alignment. Use `autosomes`, `x` and `y`; legacy plans can use `dnp` (autosomes and X) and `y` (SNP). | `region_markers` assigns `SNP` or `DNP` to each of the three regions. Omitting it selects the historical DNP/DNP/SNP configuration. |

The desktop displays `cpi` as **Prenatal CPI** and `cpin` as **Postnatal CPI**. Saved plans and run records use the workflow IDs above. The [module integration guide](ARCHITECTURE.md#adding-a-downstream-scientific-module) lists the engine and desktop changes for an additional downstream script.

All steps accept a `scientific_settings` object in `parameters` for module-specific overrides. Contamination and the two CPI steps also accept `marker_type: "SNP"` or `"DNP"`. The validator infers the type if omitted and checks it if supplied. Frequencies and panels must use the corresponding coordinates. Fetal sex requires a distinct table for each supplied role. During execution the engine checks chromosome membership and passes each region to the scientific program. A combined DNP input must contain both autosomal and X sites.

`newpat settings` lists defaults, types, bounds, cross-parameter constraints and model constants. `newpat settings --export FILE` writes reusable JSON for `--scientific-config FILE`. Command-line overrides such as `--set module.parameter=value` take precedence over that file. Validation rejects unknown keys, nonfinite values, incorrect types and invalid threshold combinations. Python and R use the same registry. The client records the settings in the steps and run metadata. The registry documents formulas and other fixed model properties separately from the editable settings.

In `bam` mode, SNPcall requires a sample of kind `bam` and a FASTA reference. In `pileup` mode it requires a sample of kind `snp-pileup` and `reference: null`. An external pileup retains the acquisition settings of its producer. NewPat cannot infer those settings from the imported file.

## Typed references and family roles

Contamination, prenatal and postnatal CPI accept the following table references.

- `{"sample": "table_a"}` selects a registered `dnp-table` or `snp-table` sample.
- `{"step": "dnp", "output": "dnp-tables", "sample": "sample_a"}` selects the individual table produced by that DNPcall step for the sample.
- `{"step": "snp_a", "output": "snp-tables", "sample": "sample_a"}` selects the table produced by that SNPcall step for the sample.

At execution, each Contamination table must supply both `REF` and `ALT` alongside the coordinates and counts. This applies to imported and caller-generated tables. The coordinate panel only selects sites. [Count table requirements](INPUT_VALIDATION.md#file-requirements)

For fetal sex from three regional panels, the autosomal call can also feed other analyses. X and Y each have their own caller step for the selected maternal alignment and the panel for that chromosome. Each output reference must match the type declared in `region_markers`, for example `{"autosomes":"SNP","x":"SNP","y":"SNP"}`. The native engine reports counts and ratios for all eight combinations. It applies the historical classification rules to autosomal DNP, X DNP and Y SNP. For the other seven combinations, the summary records `Not classified` and the marker types. Historical BAM plans with a combined autosomal and X DNP panel continue to use a DNPcall reference under `dnp` and an SNPcall reference under `y`.

For new desktop analyses the supported combinations are DNP/DNP/SNP and SNP/SNP/SNP. The desktop interprets the recorded ratios for both combinations after verifying the summary and `scientific-settings.json`. The minima `min_autosomal_sites`, `min_x_sites` and `min_y_sites` default to 30, 10 and 10. They apply to `N_A_sites`, `N_X_sites` and `N_Y_sites_used` after exclusions and filtering. The desktop also checks the median of `200 × fetal_reads / (N_REF + N_ALT)` across the retained informative autosomal sites. The inclusive minimum is configurable per marker, initially 0.5% for DNP and 2% for SNP. A failed minimum or an unavailable percentage makes the result not assessable. Missing or discordant ratios after those checks give an undetermined result. The native summary retains the original measurements. The check leaves the prenatal CPI and the mean counts used for ratios unchanged.

A reference to a producing step creates a dependency. SNPcall produces `snp-tables` and DNPcall produces `dnp-tables`. A Contamination summary, a prenatal/postnatal CPI result or a guessed path to a future output cannot serve as a count-table reference.

A downstream step can review existing count tables through `parameters.locus_reviews`. Each entry is keyed by the imported table ID and contains its `source_sha256` and a `loci` array of SNP coordinates `[chromosome, position]` or DNP coordinates `[chromosome, first, second]`. An optional `reasons` array must have one string per locus in the same order. Each string may contain up to 500 printable characters. Use an empty string for a locus without a reason.

Use a separate step for each reviewed CPI pair or trio. Pin every participating table, including the maternal table. Exclude each selected coordinate wherever it occurs in the family and use the same reason across tables. If a relative's table contains none of those loci, keep its hash and an empty `loci` array. Other families can continue using the original tables, even for shared samples. Unreviewed families can run in a batch.

Contamination and Fetal Sex selections apply only to the specified sample and step. Fetal Sex requires at least one retained locus in each assigned region. The engine stages private filtered copies for the step and records [the applied selections and hashes](RUNS.md#manual-exclusions) in `workflow-state.json`.

Each CPI pair contains `id`, `mother` and `father`. The `mother` reference identifies the **maternal cfDNA table** and `father` the **paternal sample table**. The plan declares these roles explicitly. One sample cannot occupy both roles in a CPI step, even if two different caller steps process it. Multiple pairs may share a sample in the same role. Duplicate pairs are invalid. The validator checks the declared relationships. The person preparing the plan verifies which biological material each sample contains.

Each postnatal CPI trio contains an `id` and three table references of the same marker type, `mother`, `father` and `child`. Their sample IDs must be distinct. Multiple trios may share a sample in the same role. Duplicate trios and contradictory roles are invalid. The maternal role in postnatal CPI identifies the mother's sample. Prenatal CPI specifically expects maternal cfDNA.

Single-module native requests combine local IDs with filename prefixes. For example, `A:A:A` is valid for postnatal CPI with prefixes `Mother`, `Father` and `Child` when it selects three distinct files and samples. Plans use global references and require no such naming convention.

| `cutoff_mode` | Required `cutoffs` value |
| --- | --- |
| `all` | Empty list `[]`, for all sites without a cutoff panel |
| `panel` | One object with `label: ""` and the panel `path` |
| `named` | One or more objects, each with a nonempty `label` and a `path` |

In `workflow analyze`, repeat `--dnp-cpi-cutoff LABEL PATH` or `--snp-cpi-cutoff LABEL PATH` for the relevant branch. Each option binds a coordinate panel to the named selection. The label is for reporting and does not change a read threshold. Inspect the resulting order and paths in `work/engine-plan.json` using the [example dry run](USER_GUIDE.md#plan-an-analysis-with-the-example-tables).

Cutoff labels must be unique. Commas, `=`, double quotes (`"`), control characters and leading or trailing whitespace are invalid. Optional `err_const` overrides the error constant for the selected marker type and must be in `(0, 1]`. The configurable defaults are `err_const_snp = 0.001` and `err_const_dnp = 0.00008923`. Both exclude zero.

## Example: DNPcall, Contamination and CPI

This plan calls two BAMs once. Contamination receives the alleged father’s counts. Prenatal CPI receives both sets of counts. The desktop and CLI select these inputs from the family roles for each SNP or DNP branch. With postnatal CPI they select all members of each trio, with shared samples included once. A branch running Contamination alone uses all its selected samples. The engine executes the explicit table references in the plan. `validate-plan` accepts the example without any data files. Execution requires the inputs mounted at the listed paths, the FASTA indexes and a new destination directory.

```json
{
  "schema_version": 1,
  "samples": [
    {
      "id": "cfDNA_a",
      "kind": "bam",
      "path": "/workspace/inputs/bams/sample_0001.bam"
    },
    {
      "id": "paternal_a",
      "kind": "bam",
      "path": "/workspace/inputs/bams/sample_0002.bam"
    }
  ],
  "steps": [
    {
      "id": "dnp",
      "workflow": "dnp-call",
      "inputs": {
        "samples": ["cfDNA_a", "paternal_a"],
        "reference": "/workspace/inputs/reference.fa",
        "panel": "/workspace/inputs/dnp.tsv"
      },
      "parameters": {"parallel": false}
    },
    {
      "id": "contamination",
      "workflow": "contamination",
      "inputs": {
        "samples": [
          {"step": "dnp", "output": "dnp-tables", "sample": "paternal_a"}
        ],
        "panel": "/workspace/inputs/dnp.tsv"
      },
      "parameters": {}
    },
    {
      "id": "cpi",
      "workflow": "cpi",
      "inputs": {
        "pairs": [
          {
            "id": "pair_a",
            "mother": {"step": "dnp", "output": "dnp-tables", "sample": "cfDNA_a"},
            "father": {"step": "dnp", "output": "dnp-tables", "sample": "paternal_a"}
          }
        ],
        "popfreq": "/workspace/inputs/popfreq.tsv",
        "cutoffs": []
      },
      "parameters": {"err_const": 0.00008923, "cutoff_mode": "all"}
    }
  ]
}
```

## Validation result

The Python API `newpat_scientific.plan.validate_plan(document)` returns a new object and leaves its input intact.

- `schema_version: 1` identifies the report format.
- `plan` contains the canonical request.
- `execution_order` lists step IDs in dependency order.

The canonical sample registry is sorted by ID. Among steps whose dependencies are satisfied, the validator chooses the lexicographically smallest ID first. For the example, the order is `dnp`, `contamination`, `cpi`. The order of samples within a step, pairs and panels is preserved. The executor can group independent SNP steps within the shared budget, including in mixed plans.

Validating `report["plan"]` again produces the same report. The entire report cannot serve as a request because `execution_order` is derived from the references. The validator rejects cycles and references to missing steps, samples or output types.

The execution owns the `work` and `output` directories. The plan identifies samples by ID. For prenatal and postnatal CPI, the executor translates explicit pairs and trios into native filenames and records how the declared families, role-specific inputs and native outputs correspond. Users can keep the original filenames.

## Plan execution

```sh
python3 /opt/newpat/engine/main.py execute-plan \
  --plan /workspace/run/work/engine-plan.json \
  --run-dir /workspace/run/output/workflow
```

`execute-plan` uses the same request structure as `validate-plan` and adds runtime checks. Its default output includes a summary and the state file path. With `--json`, it writes the full report to stdout and progress messages to stderr. Both forms use the same exit codes. The engine descriptor reports `plan_execution.interface: workflow-plan-execution-v2`, workflows `dnp-call`, `snp-call`, `contamination`, `cpi`, `cpin` and `fetal-sex`, default scheduling `dependency-order-with-bounded-independent-snp` and `resume: false`.

Engines advertising `experimental_caller_overlap: fixed-grant-caller-overlap-v1` support an opt-in comparison within a single experiment. In the engine process, `NEWPAT_EXPERIMENTAL_CALLER_OVERLAP=1` requests admission of one DNPcall and independent BAM-mode SNPcall steps on the same reference. Each SNP sample must occur in the DNP step and use the same SNP panel as the other SNP steps. The engine checks its fixed grant, actual capacity and estimated working sets. When it admits the group, one coordinator starts the two callers with separate CPU, worker and memory allowances. They share the experiment's private alignment indexes. The original DNP option for internal parallelism still applies.

If admission needs a coverage measurement on a coordinate-sorted input, it can prepare the experiment-owned BAI, CSI or CRAI once before querying the panel. This preparation runs under job cancellation and counts toward elapsed job time. The coverage queries share a separate, bounded time allowance. The acquisition steps reuse the same index, including when admission falls back to the ordinary schedule. The admission decision records the index action and the result of the sample probe.

For a field comparison on a development build, the paired field kit sets the variable for the experimental run and records the actual schedule. For a manual comparison, set the variable in the environment of the Desktop or CLI process before starting it. The client forwards the request to the verified engine for plans containing both callers. If the installed engine lacks the capability, the execution log records use of the ordinary schedule. Leave the variable unset for the control run and keep extended performance diagnostics off for both runs. Check `workflow-state.json` for actual admission and use whole-job wall time to compare the two runs.

The `execution_order` array remains the canonical dependency order. In an admitted run, use step start and finish times to reconstruct the actual schedule. The coordinator records grants under `caller_overlap.allocations`, waits for the caller group and registers its validated tables before starting the consumers. All steps contribute to the same workflow state, SNP summary and presentation. An error stops the sibling caller and blocks pending consumers. Serial mode, explicit worker overrides and extended performance diagnostics follow the ordinary schedule. [Performance comparisons](PERFORMANCE.md)

The parent directory must exist and the destination itself must be new, even if an existing directory is empty. Before creating it, the engine checks the whole plan, the executable workflows and the inputs already available, including required references, panels, indexes and aliases. It verifies a step's output tables when they become available and before a dependent step uses them.

A multi-input DNPcall step expects consecutive numbered aliases in `inputs.samples` order and preserves each alignment’s `.bam` or `.cram` suffix. A single-sample step can reuse its original numbered alias, even when that sample appears later in the full plan. The client creates read-only mounts. With several inputs, each DNP step runs one pileup task per alignment, producing a separate seven-column file per sample in scratch. Plan ID `cfDNA_a`, for example, can map to alias `sample_0001`. The results record that mapping.

Downstream steps wait for their tables. The scheduler groups ready independent SNPcall steps under one process budget, including in mixed plans. The coordinator estimates sample memory from the input before choosing how many samples to start. Samples with known estimates can run together if their combined cost fits. Each sample of unknown cost runs on its own. Simultaneous samples each use a single computational worker, including during pileup acquisition. When samples run one at a time, eligible chromosome and R tasks can use the shared budget. Explicit `serial` mode limits computation to one process. The shared execution policy determines actual DNP parallelism, including when the DNP `parallel` parameter is set.

Contamination receives individual SNP or DNP tables and records both the sample and the producing step. It stages tables as `table_0001.txt`, `table_0002.txt` and so on in the consumer's declared order. The state records the original sample identity separately.

### Caller coordination

The CLI and desktop client assign the resource budget at admission. In the ordinary schedule both callers use that grant in sequence. A phase can use fewer workers to fit the work and memory limits. Preparation and R inherit the same limits on library threads. Each experiment gets a fresh private index directory. Steps in that experiment can share verified indexes for unchanged inputs. A new experiment checks its inputs again.

The engine describes the shared Python interface as `caller_coordination` with value `caller-coordination-v1`. After a caller has prepared its working directory, the coordinator records the outcome in `work/caller-coordination.json` when the step ends. This applies to single requests and to each caller step in a plan. The file identifies the workflow, step, resources, thread limits, supervised commands by stage, final stage, status, exit code and error code. A DNP acquisition runs inside the supervised R command. Its subprocess details are in `work/dnp-pileup.json`. For SNP alignments see `work/snp-acquisition.json`. A stop during initial input checks can precede the creation of these files.

The first interrupt or termination signal determines the cancellation code, 130 for SIGINT and 143 for SIGTERM. A child that then exits successfully cannot restart the calculation. The engine cleans up private indexes, temporary DNP files and incomplete SNP pileups from interrupted or failed acquisition commands. It preserves imported inputs and completed SNP preparation evidence if the scientific script later fails. Use `workflow-state.json` for the overall plan outcome and `work/scientific-validation.json` for the validated artifacts of a single request.

### Read identity across steps

An affected count table carries the same read identity decisions whether passed as a typed reference or imported as a file. The preparer records them while validating inputs. Each downstream step writes `output/read_identity.tsv` when decisions exist, with logical sample IDs for plan inputs. A CPI uses the union of unavailable coordinates within each family, including before prenatal fetal fraction estimation. See [exclusion rules](INPUT_VALIDATION.md#how-unavailable-markers-affect-calculations) for the other analyses and the distinction from manual review.

### SNPcall preparation and sample identity

Each SNPcall step selects one ID from `samples`, a SNP panel and either `bam` or `pileup` mode. DNPcall and SNPcall can read the same registered BAM independently. Different SNPcall steps have separate outputs. Their tables require references of type `snp-tables`.

The preflight checks all panels and external inputs before creating the destination. BAM input requires the FASTA and its indexes. Pileup input requires the QNAME column. Execution uses the same adapter as single-module SNPcall. BAM mode writes `work/snp_regions.bed`, runs samtools to generate `work/pileup.txt` and verifies its format before starting R. If samtools fails or receives an interrupt, R does not start. Pileup mode reads the supplied file directly.

SNP panels accept four columns (`chr`, `pos`, `ref`, `alt`) or three (`pos=chr:position`, `ref`, `alt`), with or without a header. DNP calling panels accept five columns (`chr`, `pos1`, `pos2`, `ref`, `alt`) with an optional header. For chromosomes 1–22, X and Y, the panel reader matches names with or without the `chr` prefix to the reference, or to the observed contig names for an imported SNP pileup. Identical duplicate markers are kept once and reported in `work/input-validation.json`. Conflicting alleles at one locus stop preparation. As in SNPcall 2.0, the samtools default here is `-d 0`. Users can configure `max_depth` and the other acquisition parameters. R uses reference bases and quality values from the pileup and groups observations by SNP and QNAME. Changing acquisition settings leaves an imported pileup unchanged.

New alignment analyses request `--ff 3844` and retain overlap correction in both callers. Explicit saved masks are honored. Each caller evaluates [read identity](INPUT_VALIDATION.md#read-identity-in-dnpcall-and-snpcall) per sample and marker including both flanks. When a group or marker is excluded, `artifacts.read-identity` identifies the decision table and its SHA-256 digest. The per-sample warning counts distinct affected markers.

Each step writes the scientific table to `output/SNPcall_output.txt`. On completion, `artifacts.snp-tables` associates the sample ID with its relative output path and SHA-256 digest. `artifacts.preparation` lists generated files by type (`regions-bed` or `pileup`), path and SHA-256. For an imported pileup this list is empty.

The SNPcall 2.0 table includes `N_REF`, `N_ALT` and `N_Other` counts, genotype log-likelihoods `GL0`, `GL1` and `GL2`, the `GT` genotype and indel statistics. Prenatal CPI, Contamination and postnatal CPI consume the SNP coordinates and model directly.

For distinct samples that share the same panel, reference and mode, finalization creates `snp_summary/group_0001` and subsequent groups. They contain merged genotypes, per-sample resources, labels and plots of missing genotypes and sample intersections. Repeated analysis of one sample does not create an additional individual. The individual tables and checksums remain available. The UpSet plot counts a genotype as assigned when it differs from `NA`.

### CPI preparation and pair identity

CPI accepts registered `dnp-table` or `snp-table` samples and explicit DNPcall or SNPcall results. Each step uses one marker type and its matching population frequencies. The plan declares `mother` and `father` for each pair. Both roles cannot refer to the same sample.

The first occurrence of a table, in pair order and then maternal/paternal role order, receives ID `s0001`, `s0002` and so on. The engine prepares a reference shared within one role once. It calls the CPI adapter with internal file prefixes `Mother` and `Father`. The declared biological roles remain in the plan.

R keeps its native pair IDs in the CSV and PDFs. The step state maps each declared pair to its native name, such as `Mothers0001-Fathers0002_DNPs`, its summary rows and its PDF.

| Mode | Summary rows |
| --- | --- |
| `all` | One row per pair, without a `Cutoff` column |
| `panel` | One row per pair, with the normalized panel path in `Cutoff` |
| `named` | One row per pair and label using the label declared in the plan |

The script writes `Summary_FetalFraction_CPI.csv`, one PDF per pair and `All_CPIplots.pdf` in `plots`, and curves for each pair and panel in `curves`. The curves use intervals of equivalent thresholds. Each pair and panel also exports a full threshold series in `*_CPI_iterations.csv` and two site tables, `*_HET_child_sites.txt` and `*_HOM_child_sites.txt`. The executor checks coordinate validity and uniqueness in the site tables. At each iteration it compares the HET site count with the number of HET rows whose `fetal_reads` reach that threshold. For multiple panels the filenames include the one-based panel index. The executor checks the summary columns, expected pair and cutoff combinations, and presence and PDF headers of required plots. For each supported point the executor also checks that the linear CPI and its base-10 logarithm agree, even when the curve and iteration files match. It accounts for output precision and for products outside the representable range. These checks do not change the thresholds. An incomplete CSV, duplicate rows or missing plots prevent completion. These structural checks do not determine the biological plausibility of a value.

At `other_fraction_max=1`, a paternal site with only Other reads can pass coverage and overlap an informative maternal site. It remains a candidate with an unassigned genotype and contributes no PI. If R returns `NA` for `N_sites_father` in this case, the adapter counts the shared sites from the staged tables using the same panel and filters. It requires a matching maternal count and at least one such paternal site. The original CSV remains in `work/native-Summary_FetalFraction_CPI.csv`. The adapter supplies the candidate count in the output summary and leaves all estimates unchanged.

<a id="cpin-preparation-and-trio-identity"></a>

### Postnatal CPI preparation and trio identity

Postnatal CPI accepts SNP or DNP tables, matching population frequencies and explicit trios. `inputs.markers` is `null` for all sites or points to a panel with coordinates **and REF/ALT alleles**. A coordinate list alone lacks the alleles required for this input.

The four `include_*` flags in `scientific_settings` control compatible mother–child genotype combinations. At least one combination must be enabled. The optional `min_coverage` threshold applies to total reads independently in each of the three samples. The engine prepares shared tables once. `trio_mapping` links the plan ID, the three roles and the native trio identifier.

The tab-separated `Summary_Postnatal_CPI.txt` has one row per trio. It reports `N_sites`, `CPI`, `Log10_CPI`, site counts by genotype combination and the effective settings. Each `<Trio>_sites.txt` in the output directory records which sites contributed and why other sites were excluded. The executor checks coordinates and uniqueness even on excluded rows, then compares eligible counts and indices with the summary. Zero eligible sites gives `N_sites=0` and `NA` for both indices. Successful mappings appear in `artifacts.cpin-trios`.

### Evidence and states

| Path relative to `--run-dir` | Contents |
| --- | --- |
| `plan.json` | Canonical plan for the run |
| `workflow-state.json` | Overall state, step states and commands, and output-to-sample mapping |
| `steps/<id>/request.json` | Concrete request for the step adapter |
| `steps/<id>/command.log` | R process stdout and stderr |
| `steps/<id>/preparation.log` | samtools messages for SNPcall steps that start from BAM |
| `steps/<id>/work` | Panels, lists and tables prepared for R |
| `steps/<id>/work/effective-scientific-settings.json` | Effective parameters and model constants |
| `steps/<id>/work/caller-coordination.json` | DNPcall or SNPcall resource settings, execution stages and outcome |
| `steps/<id>/output` | Scientific results for the step |

The engine replaces the state file atomically. Overall states are `running`, `succeeded`, `failed` and `cancelled`. Steps can also be `pending` or `blocked`. The result collections `dnp-tables`, `snp-tables` and `contamination-tables` record the sample, internal name, path relative to the run directory and SHA-256 digest. Contamination also records each source table and a separate summary path and checksum.

For DNPcall, `artifacts.dnp-summary.genotypes` identifies the verified aggregate genotype table by path and SHA-256. The engine checks its alleles and genotypes against the individual tables for every locus and sample. Older runs may lack this field.

For SNPcall from BAM, `preparation_command`, `preparation_log` and `preparation_exit_code` record the last samtools command, its log and its exit code. Preparation reads the BAM header before producing the pileup. After verification, `preparation_artifacts` records the BED and pileup before R starts. These records remain available even if R fails.

CPI records `pair_mapping` before preparing files or starting R. This map contains the `pair` ID, the `mother` and `father` references and `native_pair`. It can identify partial outputs after failure or cancellation. After output verification, the engine adds the following fields to `artifacts`.

| Field | Contents |
| --- | --- |
| `summary` | Summary CSV path and SHA-256 |
| `cpi-pairs` | Pairs with `pair`, `mother`, `father`, `native_pair`, `plot` and `summary_rows` |
| `combined-plot` | Path and SHA-256 of `All_CPIplots.pdf` |

`pair` keeps the plan ID and `mother` and `father` keep their input references. `plot` records the pair PDF path and checksum. Each entry in `summary_rows` contains `row`, numbered from 1 excluding the CSV header, and `cutoff`, which is `null` in all-sites mode, the internal path for a single panel or the declared label for a named panel. The mapping refers to the published files. The [prenatal CPI adapter](#cpi-preparation-and-pair-identity) retains the original CSV separately when it supplies a missing paternal candidate count.

An error or interruption stops the plan and marks every unstarted step `blocked`, including independent steps. Earlier results remain available. An R process that exits zero but omits required outputs cannot complete a step. These states describe technical execution. Scientific interpretation of the sample and model is a separate task.

Cancellation reaches the scientific process group, including its children. The client allows a shutdown interval before forcibly removing the container. A shutdown or forced stop can prevent the final update. A stale `running` state establishes neither success nor a currently active process. A retry requires a new run directory.

The exit code is `0` only if every step completes. Validation errors return `2`. A scientific failure propagates the process exit code. An interruption returns `128 + signal number`. The plan state records the steps that ran. The client's `run.json` adds host inputs, image identity and application identity.

## Validation errors and limits

The Python API raises `PlanValidationError`, a subclass of `ValidationError`, with a stable `code` attribute. Interfaces can render the diagnostic message in the selected language while preserving the code.

| Code | Meaning |
| --- | --- |
| `plan.schema` | Unsupported contract version |
| `plan.fields` | Missing or unknown fields, or incorrect object structure |
| `plan.identifier` | Invalid identifier |
| `plan.path` | Invalid container path |
| `plan.list` | Missing, empty or incorrectly typed required list |
| `plan.duplicate` | Duplicate identity, sample path, reference or pair |
| `plan.sample_missing` | Sample absent from registry |
| `plan.sample_kind` | Unknown or incompatible sample type |
| `plan.workflow` | Unsupported analysis |
| `plan.step_missing` | Producer absent from the plan |
| `plan.output_kind` | Incompatible output type or producer |
| `plan.output_sample` | Specified step does not produce the requested sample |
| `plan.cycle` | Cyclic dependency, including a step referring to itself |
| `plan.parameter` | Invalid parameter or value inconsistent with the mode |
| `plan.roles` | Inconsistent prenatal or postnatal CPI role assignment |
| `plan.marker_type` | Inconsistent declared marker type or mixed table types in one consumer |
| `plan.cutoff_mode` | Inconsistent cutoff mode or number of panels |
| `plan.cutoff_label` | Invalid cutoff label |

A structurally valid plan can still refer to missing files, malformed tables, an inappropriate genome reference or unsuitable samples. File preparation and output validation check the data the engine can inspect. Numerical regression tests and domain assessment address separate questions.

## Sample presentation

`presentation` contains exactly `samples` and `pairs`. The first maps every sample ID to its original name without path components. The second maps zero or more CPI pair IDs or postnatal CPI trio IDs in the plan to readable labels. Validation rejects empty names, control characters, unknown IDs and incomplete sample mappings.

Each step writes its exports to `output/presentation`. The workflow-wide index is in `presentation` under the run root. Canonical outputs, dependencies and checksums remain distinct from presentation copies. See the [engine presentation contract](../engine/README.md#readable-labels).
