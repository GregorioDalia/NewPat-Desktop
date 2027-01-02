from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import sys
from pathlib import Path

from newpat import __version__
from newpat.branding import PRODUCT_NAME, CLI_NAME
from newpat.activity import activity_session
from newpat.errors import NewPatError, ValidationError
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.recovery import cleanup_confirmed
from newpat.desktop.admission import CoordinatedComposeRunner as DockerComposeRunner
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout
from newpat.preferences import PreferencesStore
from newpat.i18n import translate
from newpat.recovery_ui import recovery_lines
from newpat.validation.self_test import SELF_TEST_OPTIONS, run_self_tests
from newpat.wizard import run_wizard
from newpat_scientific.settings import defaults
from newpat.scientific_options import (WORKFLOWS, load_scientific_config, effective_config, settings_lines)


DEFAULT_ERR_CONST = defaults("cpi")["err_const_dnp"]


def _path(value: str) -> Path:
    return Path(value)


def _cutoff_paths(entries: list[list[str]] | None) -> list[tuple[str, Path]] | None:
    """Keep the CLI labels as text and convert only their associated filenames."""
    return [(label, _path(path)) for label, path in entries] if entries is not None else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=CLI_NAME,
        description=f"{PRODUCT_NAME}: analisi scientifiche locali.",
    )
    parser.add_argument("--version", action="version", version=f"{PRODUCT_NAME} {__version__}")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="valida gli input e mostra i comandi senza eseguire Docker",
    )
    parser.add_argument(
        "--data-dir", type=_path,
        help="cartella dati predefinita (in alternativa: NEWPAT_DATA_DIR)",
    )
    parser.add_argument(
        "--runs-dir", type=_path,
        help="cartella dei risultati (in alternativa: NEWPAT_RUNS_DIR)",
    )
    parser.add_argument("--input-hashes", choices=("auto", "full"),
                        help="provenienza: auto calcola SHA-256 fino a 16 MiB; full su tutti gli input")
    parser.add_argument("--cpus", type=float,
                        help="quota CPU del container, rispettata anche dal parallelismo automatico")
    parser.add_argument("--memory-mb", type=int, help="limite memoria del container in MiB")
    parser.add_argument("--pids-limit", type=int, help="limite dei processi nel container")
    parser.add_argument("--execution-mode", choices=("auto", "serial"),
                        help="auto distribuisce preparazione pileup DNP/SNP e calcolo R entro le risorse disponibili; serial usa un processo di calcolo alla volta")
    parser.add_argument("--max-workers", type=int,
                        help="massimo di processi di calcolo condiviso dalle fasi di preparazione DNP/SNP e calcolo R, esclusi i coordinatori; rispetta anche CPU, RAM e lavoro disponibile")
    parser.add_argument("--dnp-pileup-workers", type=int,
                        help="massimo per la sola acquisizione pileup DNP, entro il budget del run")
    parser.add_argument("--dnp-r-workers", type=int,
                        help="massimo per il solo calcolo dei blocchi DNP in R, entro il budget del run")
    parser.add_argument("--dnp-block-mib", type=int,
                        help="dimensione obiettivo dei blocchi DNP in MiB di input grezzo (default 32), non un limite RAM")
    parser.add_argument("--dnp-block-loci", type=int,
                        help="numero obiettivo massimo di loci per blocco DNP (default 64)")
    parser.add_argument(
        "--performance-diagnostics", action="store_true", default=None,
        help="raccoglie misure locali delle prestazioni per questa analisi; nel wizard solo per la prossima analisi",
    )
    parser.add_argument("--scientific-config", type=_path,
                        help="JSON dei parametri scientifici, organizzati per modulo")
    parser.add_argument("--set", dest="scientific_overrides", action="append", default=[],
                        metavar="MODULO.PARAMETRO=VALORE", help="sovrascrive un parametro scientifico; ripetibile")
    subparsers = parser.add_subparsers(dest="command", required=True)
    settings = subparsers.add_parser("settings", help="mostra parametri effettivi, predefiniti e costanti dei moduli")
    settings.add_argument("workflow", nargs="?", choices=WORKFLOWS)
    settings.add_argument("--json", action="store_true", help="schema dei parametri e valori effettivi")
    settings.add_argument("--export", type=_path, help="salva un JSON riutilizzabile con --scientific-config")

    doctor = subparsers.add_parser("doctor", help="controlla ambiente e runtime")
    doctor.add_argument(
        "--runtime",
        action="store_true",
        help="verifica R, samtools e i workflow nell'immagine scientifica",
    )

    subparsers.add_parser("build-runtime", help="costruisce l'immagine R/samtools")
    subparsers.add_parser("wizard", help="avvia la CLI guidata per i workflow")
    gui = subparsers.add_parser("gui", help="avvia l’applicazione desktop con visualizzatore IGV")
    gui.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    gui.add_argument("--smoke-report", type=_path, help=argparse.SUPPRESS)
    gui.add_argument("--smoke-screenshot", type=_path, help=argparse.SUPPRESS)
    gui.add_argument("--smoke-timeout", type=int, default=60, help=argparse.SUPPRESS)
    subparsers.add_parser("self-test", help="esegue le verifiche numeriche distribuite")

    resources = subparsers.add_parser("resources", help="mostra o configura RAM e CPU dell'ambiente di calcolo")
    resource_commands = resources.add_subparsers(dest="resource_operation", required=True)
    resource_inspect = resource_commands.add_parser("inspect", help="mostra computer, ambiente e limiti senza avviare il runtime")
    resource_configure = resource_commands.add_parser("configure", help="mostra l'anteprima; applica soltanto con --apply --yes")
    resource_configure.add_argument("--memory-mib", type=int, required=True, help="RAM dell'ambiente in MiB (8192 = 8 GiB)")
    resource_configure.add_argument("--vm-cpus", type=int, required=True, help="CPU dell'ambiente WSL2 o Lima")
    resource_configure.add_argument("--apply", action="store_true", help="richiede di salvare la configurazione con backup")
    resource_configure.add_argument("--yes", action="store_true", help="conferma la modifica esplicita")
    resource_configure.add_argument("--restart", action="store_true", help="conferma separatamente il riavvio: su Windows interessa tutto WSL2")
    for resource_command in (resource_inspect, resource_configure):
        resource_command.add_argument("--json", action="store_true", help="risultato strutturato")

    runs = subparsers.add_parser("runs", help="controlla le esecuzioni incomplete senza riprenderle")
    run_commands = runs.add_subparsers(dest="run_operation", required=True)
    inspect = run_commands.add_parser("inspect", help="confronta i record con lo stato dei container")
    inspect.add_argument("--run", type=_path, help="singola cartella di esecuzione")
    stop = run_commands.add_parser("stop", help="arresta solo i container identificati e verificati")
    stop.add_argument("--run", type=_path, required=True)
    stop.add_argument("--yes", action="store_true", help="conferma esplicitamente l'arresto")
    for command in (inspect, stop):
        command.add_argument("--json", action="store_true", help="report strutturato con chiavi stabili")
        command.add_argument("--lang", choices=("it", "en"), default="it",
                             help="lingua dei messaggi di questa operazione")

    installation = subparsers.add_parser("installation", help="consulta e gestisce i componenti installati")
    installation_commands = installation.add_subparsers(dest="installation_operation", required=True)
    inventory = installation_commands.add_parser("inspect", help="mostra ambienti, cache e preparazione")
    inventory.add_argument("--json", action="store_true", help="inventario strutturato")
    for operation, help_text in (("cleanup", "rimuove un componente precedente verificato"),
                                 ("recover", "riprende la preparazione della versione installata")):
        command = installation_commands.add_parser(operation, help=help_text)
        command.add_argument("--target", required=True, help="ID ottenuto da installation inspect")
        command.add_argument("--yes", action="store_true", help="conferma e chiude NewPat per la manutenzione")

    parameters = subparsers.add_parser(
        "parameters", help="consulta opzioni R, regole interne e preparazione degli input",
    )
    parameters.add_argument("workflow", nargs="?", choices=WORKFLOWS)
    parameters.add_argument("--lang", choices=("it", "en"), default="it")
    parameters.add_argument("--section", choices=("all", "parameters", "rules", "preparation"), default="all")
    parameters.add_argument("--json", action="store_true", help="catalogo strutturato bilingue")

    workflow = subparsers.add_parser(
        "workflow", help="esegue automaticamente analisi scientifiche collegate",
    )
    workflow_presets = workflow.add_subparsers(dest="preset", required=True)
    analyze = workflow_presets.add_parser("analyze", help="Conteggi DNP/SNP, contaminazione, CPI prenatale, CPI postnatale e sesso fetale")
    analyze.add_argument("--caller", choices=("dnp", "snp", "both", "tables"), required=True)
    analyze.add_argument("--analyses", default="", help="moduli separati da virgole: contamination,cpi,cpin; vuoto per solo calling")
    for option, description in (("sample", "campione BAM o CRAM"), ("pileup", "pileup SNP"),
                                ("dnp-table", "tabella DNP esistente"), ("snp-table", "tabella SNP esistente")):
        analyze.add_argument("--" + option, nargs=2, action="append", metavar=("ID", "PATH"), help=description + "; ripetibile")
    analyze.add_argument("--use-bai", nargs=2, action="append", metavar=("ID", "BAI"),
                         help="BAI esterno per questo BAM. Un indice obsoleto può nascondere letture. "
                              "La verifica legge tutto il BAM. Richiede --confirm-external-bai.")
    analyze.add_argument("--confirm-external-bai", action="store_true", help="Conferma per questa analisi.")
    analyze.add_argument("--save-index", nargs=2, action="append", metavar=("ID", "DIR"),
                         help="Salva l'indice generato per questo BAM in una cartella esistente, senza sostituire file.")
    analyze.add_argument("--pair", nargs=3, action="append", metavar=("ID", "CFDNA_ID", "FATHER_ID"),
                         help="CPI prenatale: riferimenti agli ID campione; ripetibile")
    analyze.add_argument("--trio", nargs=4, action="append", metavar=("ID", "MOTHER_ID", "FATHER_ID", "CHILD_ID"),
                         help="CPI postnatale: riferimenti agli ID campione; ripetibile")
    analyze.add_argument("--reference", type=_path, help="FASTA indicizzato per input BAM o CRAM")
    for marker in ("dnp", "snp"):
        analyze.add_argument(f"--{marker}-analyses", help="sovrascrive --analyses solo per questo ramo; stringa vuota per solo calling")
        analyze.add_argument(f"--{marker}-panel", type=_path, help=f"pannello di calling {marker.upper()}")
        analyze.add_argument(f"--{marker}-popfreq", type=_path, help=f"frequenze {marker.upper()} per CPI prenatale e CPI postnatale")
        analyze.add_argument(f"--{marker}-contamination-panel", type=_path,
                             help="coordinate da analizzare; se omesso usa il pannello di calling")
        analyze.add_argument(f"--{marker}-cpi-cutoff", nargs=2, action="append", metavar=("LABEL", "PATH"),
                             help="cutoff CPI etichettato; ripetibile; se omesso usa ALL")
        analyze.add_argument(f"--{marker}-cpin-panel", type=_path, help="pannello CPI postnatale con coordinate e alleli REF/ALT; se omesso usa tutti i siti")
    analyze.add_argument("--fetal-sex", nargs="+", metavar="ARG",
                         help="ID del BAM o CRAM cfDNA materno, oppure ID seguito da DNP Y (autosomi e X insieme) "
                              "oppure AUTOSOMES X Y (tre tabelle)")
    analyze.add_argument("--fetal-autosomes", choices=("DNP", "SNP"), help="ramo del pannello autosomico per Fetal Sex")
    for chromosome in ("x", "y"):
        analyze.add_argument("--fetal-" + chromosome, nargs=2, metavar=("TIPO", "PANNELLO"),
                             help="tipo SNP o DNP e lista del cromosoma " + chromosome.upper())
    analyze.add_argument("--run-name")
    dnp_contamination = workflow_presets.add_parser(
        "dnp-contamination",
        help="esegue DNPcall e passa le tabelle individuali a Contamination",
    )
    workflow_input = dnp_contamination.add_mutually_exclusive_group(required=True)
    workflow_input.add_argument("--bam", type=_path, action="append", help="ripetibile per piu' file BAM o CRAM")
    workflow_input.add_argument("--bamlist", type=_path, help="file con un percorso BAM o CRAM per riga")
    dnp_contamination.add_argument("--reference", type=_path, required=True)
    dnp_contamination.add_argument("--panel", type=_path, required=True, help="pannello DNPcall")
    dnp_contamination.add_argument(
        "--contamination-panel", type=_path,
        help="pannello Contamination; se omesso usa il pannello DNPcall",
    )
    dnp_contamination.add_argument(
        "--parallel", action="store_true",
        help="opzione DNP storica, mantenuta per compatibilita'; usare --execution-mode e --max-workers",
    )
    dnp_contamination.add_argument("--run-name")
    dnp_contamination.add_argument("--snp-panel", type=_path,
                                    help="aggiunge SNPcall indipendente su ogni BAM, con questo pannello SNP")

    for preset in ("dnp-cpi", "dnp-contamination-cpi"):
        composed_cpi = workflow_presets.add_parser(
            preset, help=("DNPcall e CPI con coppie esplicite" if preset == "dnp-cpi" else
                          "DNPcall, Contamination e CPI con coppie esplicite"),
        )
        composed_cpi.add_argument(
            "--pair", nargs=3, action="append", required=True,
            metavar=("ID", "MATERNAL_BAM", "PATERNAL_BAM"),
            help="ID della coppia e allineamenti BAM o CRAM del cfDNA materno e del padre; ripetibile",
        )
        composed_cpi.add_argument("--reference", type=_path, required=True)
        composed_cpi.add_argument("--panel", type=_path, required=True, help="pannello DNPcall")
        composed_cpi.add_argument("--popfreq", type=_path, required=True)
        composed_cpi.add_argument("--err-const", type=float, default=None, help="sovrascrive la costante di errore del tipo SNP/DNP; se omessa usa i parametri scientifici")
        cutoff = composed_cpi.add_mutually_exclusive_group()
        cutoff.add_argument("--cpi-panel", type=_path, help="singolo pannello cutoff CPI")
        cutoff.add_argument("--cutoff", nargs=2, action="append", metavar=("LABEL", "PATH"),
                            help="pannello cutoff CPI etichettato; ripetibile")
        cutoff.add_argument("--cutoff-map", "--cutoff_map", dest="cutoff_map",
                            help="mappa nativa cutoff CPI; se omessa usa ALL")
        if preset == "dnp-contamination-cpi":
            composed_cpi.add_argument("--contamination-panel", type=_path,
                                      help="pannello Contamination; se omesso usa il pannello DNPcall")
        composed_cpi.add_argument("--parallel", action="store_true",
                                  help="opzione DNP storica; la modalita' globale di esecuzione ha precedenza")
        composed_cpi.add_argument("--run-name")
        composed_cpi.add_argument("--snp-panel", type=_path,
                                  help="aggiunge SNPcall indipendente su ogni BAM, con questo pannello SNP")

    snp_batch = workflow_presets.add_parser(
        "snp-batch", help="esegue SNPcall 2.0 su piu' BAM o pileup, con risultati individuali e genotipi aggregati",
    )
    snp_batch_input = snp_batch.add_mutually_exclusive_group(required=True)
    snp_batch_input.add_argument("--bam", type=_path, action="append", help="ripetibile per piu' file BAM o CRAM")
    snp_batch_input.add_argument("--bamlist", type=_path, help="file con un percorso BAM o CRAM per riga")
    snp_batch_input.add_argument("--pileup", type=_path, action="append", help="ripetibile per piu' pileup SNP")
    snp_batch.add_argument("--reference", type=_path, help="FASTA obbligatorio soltanto per input BAM")
    snp_batch.add_argument("--panel", type=_path, required=True, help="pannello SNP comune: chr, pos, ref, alt (accetta anche pos=chr:coordinata)")
    snp_batch.add_argument("--run-name")

    dnp = subparsers.add_parser("dnp-call", help="esegue DNPcall da BAM")
    dnp_input = dnp.add_mutually_exclusive_group(required=True)
    dnp_input.add_argument("--bam", type=_path, action="append", help="ripetibile per piu' file BAM o CRAM")
    dnp_input.add_argument("--bamlist", type=_path, help="file con un percorso BAM o CRAM per riga")
    dnp.add_argument("--reference", type=_path, required=True)
    dnp.add_argument("--panel", type=_path, required=True)
    dnp.add_argument("--parallel", action="store_true",
                     help="opzione storica; il parallelismo automatico e' gia' predefinito, --execution-mode serial ha precedenza")
    dnp.add_argument("--run-name")

    snp = subparsers.add_parser("snp-call", help="esegue SNPcall da BAM o pileup esistente")
    snp_input = snp.add_mutually_exclusive_group(required=True)
    snp_input.add_argument("--bam", type=_path, help="allineamento BAM o CRAM")
    snp_input.add_argument("--pileup", type=_path)
    snp.add_argument("--reference", type=_path, help="FASTA obbligatorio con --bam")
    snp.add_argument("--panel", type=_path, required=True)
    snp.add_argument("--run-name")

    contamination = subparsers.add_parser(
        "contamination", help="stima la contaminazione da tabelle SNP o DNP",
        description="Ogni tabella di conteggi deve riportare le coordinate, REF, ALT, N_REF, N_ALT e N_Other. "
                    "Il pannello seleziona i siti da analizzare.",
    )
    contamination_input = contamination.add_mutually_exclusive_group(required=True)
    contamination_input.add_argument("--input", type=_path, action="append")
    contamination_input.add_argument(
        "--input-dir", type=_path, help="cartella da cercare ricorsivamente per tabelle TXT/TSV",
    )
    contamination.add_argument("--panel", type=_path, required=True)
    contamination.add_argument("--run-name")

    cpi = subparsers.add_parser("cpi", help="calcola fetal fraction e CPI")
    cpi.add_argument("--input-dir", type=_path, required=True)
    cpi.add_argument("--pairs", required=True, help='esempio: "A1:A1,A2:A2"')
    cpi.add_argument("--mother-prefix", default="Mother")
    cpi.add_argument("--father-prefix", default="Father")
    cpi.add_argument("--popfreq", type=_path, required=True)
    cpi_cutoff = cpi.add_mutually_exclusive_group()
    cpi_cutoff.add_argument("--panel", type=_path, help="singolo pannello di coordinate SNP o DNP")
    cpi_cutoff.add_argument(
        "--cutoff", nargs=2, action="append", metavar=("LABEL", "PATH"),
        help="associazione etichetta/file di cutoff; opzione ripetibile",
    )
    cpi_cutoff.add_argument(
        "--cutoff-map", "--cutoff_map", dest="cutoff_map",
        help="mappa nativa CPI separata da virgole, es. label=percorso,label2=percorso2",
    )
    cpi.add_argument("--err-const", type=float, default=None, help="sovrascrive la costante di errore del tipo SNP/DNP; se omessa usa i parametri scientifici")
    cpi.add_argument("--run-name")
    cpin = subparsers.add_parser("cpin", help="CPI postnatale da madre, padre e figlio (SNP o DNP)")
    cpin.add_argument("--input-dir", type=_path, required=True)
    cpin.add_argument("--trios", required=True, help="ID madre:padre:figlio, per esempio M1:F1:C1,M2:F2:C2")
    cpin.add_argument("--mother-prefix", default="Mother")
    cpin.add_argument("--father-prefix", default="Father")
    cpin.add_argument("--child-prefix", default="Child")
    cpin.add_argument("--popfreq", type=_path, required=True)
    cpin.add_argument("--panel", type=_path, help="pannello con coordinate SNP/DNP e REF/ALT; se omesso usa tutti i siti")
    cpin.add_argument("--run-name")
    sex = subparsers.add_parser("fetal-sex", help="stima del sesso fetale da due o tre tabelle dello stesso cfDNA materno")
    dnp_layout = sex.add_mutually_exclusive_group(required=True)
    dnp_layout.add_argument("--dnp", type=_path, help="unica tabella DNP con autosomi e cromosoma X")
    dnp_layout.add_argument("--autosomes", type=_path, help="conteggi autosomici SNP o DNP, da usare con --x")
    sex.add_argument("--x", "--X", type=_path, help="conteggi SNP o DNP del cromosoma X, da usare con --autosomes")
    sex.add_argument("--y", "--Y", type=_path, required=True, help="conteggi SNP o DNP del cromosoma Y (SNP con --dnp)")
    sex.add_argument("--run-name")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.dry_run and args.command == "self-test":
        parser.error("self-test richiede l'esecuzione reale; rimuovere --dry-run")
    if args.dry_run and args.command == "runs":
        parser.error("runs interroga il runtime: rimuovere --dry-run; inspect non arresta container")
    if args.dry_run and args.command == "installation":
        parser.error("installation richiede un controllo reale: rimuovere --dry-run; inspect non modifica componenti")
    if args.command == "resources" and args.resource_operation == "configure":
        if args.apply and (not args.yes or args.dry_run):
            parser.error("La modifica delle risorse richiede --apply --yes e non ammette --dry-run")
        if (args.yes or args.restart) and not args.apply:
            parser.error("--yes e --restart richiedono --apply; senza --apply viene mostrata solo l'anteprima")
    execution_overrides = {
        name: getattr(args, name) for name in (
            "input_hashes", "cpus", "memory_mb", "pids_limit", "performance_diagnostics",
            "execution_mode", "max_workers", "dnp_pileup_workers", "dnp_r_workers", "dnp_block_mib", "dnp_block_loci",
        )
        if getattr(args, name) is not None
    }
    if args.command == "self-test":
        if execution_overrides.keys() - SELF_TEST_OPTIONS:
            parser.error("L’autotest accetta solo limiti generali di esecuzione e diagnostica delle prestazioni.")
    elif execution_overrides and args.command not in {
        "wizard", "workflow", "dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex",
    }:
        parser.error("Le opzioni di provenienza, risorse e prestazioni si applicano alle analisi e al wizard; "
                     "rimuoverle per diagnostica e manutenzione.")
    completion_label = "Esecuzione pianificata" if args.dry_run else "Esecuzione completata"

    activity = ExitStack()
    try:
        scientific_config = load_scientific_config(args.scientific_config, args.scientific_overrides)
        if args.command == "settings":
            from newpat_scientific.settings import describe_settings
            selected = [args.workflow] if args.workflow else WORKFLOWS
            effective = effective_config(scientific_config, selected)
            if args.export is not None:
                with args.export.open("x", encoding="utf-8", newline="\n") as handle:
                    json.dump(effective, handle, indent=2, ensure_ascii=False)
                    handle.write("\n")
            if args.json:
                print(json.dumps({"modules": {name: describe_settings(name) for name in selected},
                                  "effective": effective}, ensure_ascii=True, indent=2))
            else:
                for name in selected:
                    for line in settings_lines(name, scientific_config):
                        print(line)
                if args.export is not None:
                    print(f"Configurazione salvata: {args.export}")
            return 0
        if args.command == "parameters":
            from newpat.catalog_ui import catalog_lines
            from newpat.terminal import Terminal
            from newpat_scientific.catalog import load_catalog

            catalog = load_catalog(args.workflow)
            if args.json:
                # ASCII JSON escapes preserve the bilingual content even when
                # redirected from a Windows console with a legacy encoding.
                print(json.dumps(catalog, ensure_ascii=True, indent=2))
            else:
                with Terminal() as ui:
                    for line in catalog_lines(catalog, language=args.lang, section=args.section):
                        ui.message(line)
            return 0
        layout = ProjectLayout.discover(data_dir=args.data_dir, runs_dir=args.runs_dir)
        activity.enter_context(activity_session(project_dir=layout.project_dir))
        if args.command == "gui":
            if args.dry_run or args.scientific_config or args.scientific_overrides:
                parser.error("Configura le analisi nella GUI; le opzioni scientifiche globali restano disponibili nei comandi CLI.")
            from newpat.desktop.app import main as gui_main
            return gui_main(layout, smoke_test=args.smoke_test, smoke_report=args.smoke_report,
                            timeout=args.smoke_timeout, smoke_screenshot=args.smoke_screenshot)
        if args.command == "resources":
            from newpat.resources import ResourceManager
            from newpat.resource_ui import resource_lines

            manager = ResourceManager.from_environment(layout)
            snapshot = manager.snapshot()
            report = {"snapshot": snapshot}
            if args.resource_operation == "configure":
                change = manager.preview(memory_mib=args.memory_mib, cpus=args.vm_cpus)
                report["preview"] = change.as_dict()
                if not args.json:
                    print(json.dumps(report["preview"], ensure_ascii=True, indent=2))
                if args.apply:
                    report["result"] = manager.apply(change, confirmed=True, restart_confirmed=args.restart)
                else:
                    report["result"] = {"status": "preview-only"}
            if args.json:
                print(json.dumps(report, ensure_ascii=True, indent=2))
            else:
                for line in resource_lines(snapshot):
                    print(line)
                if "result" in report:
                    print(json.dumps(report["result"], ensure_ascii=True, indent=2))
            if args.resource_operation == "configure" and args.apply:
                # Saving for a later restart fulfils --apply alone. When a
                # restart was requested, success also requires verified limits.
                completed = {"applied"} if args.restart else {"applied", "saved-restart-required"}
                if report["result"].get("status") not in completed:
                    return 2
            return 0
        runner = DockerComposeRunner(layout, dry_run=args.dry_run,
                                     options=ExecutionOptions(**execution_overrides))
        workflows = Workflows(layout, runner, scientific_settings=scientific_config)
        if args.command == "doctor":
            runner.doctor(args.runtime)
            print(f"Ambiente {PRODUCT_NAME} disponibile.")
        elif args.command == "build-runtime":
            runner.build()
            print("Build pianificata." if args.dry_run else "Runtime scientifico costruito.")
        elif args.command == "wizard":
            return run_wizard(
                workflows, layout, err_const=DEFAULT_ERR_CONST, dry_run=args.dry_run,
                preferences_store=PreferencesStore(),
                directory_overrides={
                    key: getattr(args, key) for key in ("data_dir", "runs_dir")
                    if getattr(args, key) is not None
                },
                execution_overrides=execution_overrides,
            )
        elif args.command == "runs":
            stop_requested = args.run_operation == "stop"
            if stop_requested and not args.yes:
                from newpat.terminal import Terminal
                with Terminal() as ui:
                    ui.message(translate("recovery_help", args.lang))
                    ui.message(str(args.run))
                    answer = ui.prompt(translate("stop_confirm", args.lang)).strip().casefold()
                if answer not in {"s", "si", "sì", "y", "yes"}:
                    print(translate("stop_cancelled", args.lang))
                    return 0
            reports = ([runner.reconcile_run(args.run, stop=stop_requested)] if args.run is not None
                       else runner.incomplete_runs())
            if args.json:
                print(json.dumps(reports, ensure_ascii=True, indent=2))
            elif not reports:
                print(translate("no_incomplete_runs", args.lang))
            else:
                from newpat.terminal import Terminal
                with Terminal() as ui:
                    for report in reports:
                        for line in recovery_lines(report, language=args.lang):
                            ui.message(line)
            if stop_requested and (not reports or not all(cleanup_confirmed(report) for report in reports)):
                return 2
        elif args.command == "installation":
            from newpat.installation import (
                installation_inventory, inventory_lines, maintenance_selection, start_maintenance,
            )
            from newpat.terminal import Terminal
            from newpat.update_handoff import HANDOFF_EXIT_CODE

            inventory = installation_inventory(layout.project_dir)
            if args.installation_operation == "inspect":
                if args.json:
                    print(json.dumps(inventory, ensure_ascii=True, indent=2))
                else:
                    with Terminal() as ui:
                        for line in inventory_lines(inventory):
                            ui.message(line)
            else:
                selected = maintenance_selection(inventory, args.installation_operation, args.target)
                with Terminal() as ui:
                    ui.message(selected.get("path", selected["id"]))
                    ui.message(selected.get("reason", ""))
                    if not args.yes:
                        answer = ui.prompt("Confermare la manutenzione e chiudere NewPat? [s/N]").strip().casefold()
                        if answer not in {"s", "si", "sì", "y", "yes"}:
                            ui.message("Manutenzione annullata. Nessuna modifica richiesta.")
                            return 0
                    report = start_maintenance(layout.project_dir, args.installation_operation, args.target)
                    ui.message(f"Passaggio alla manutenzione confermato. Esito finale: {report}")
                return HANDOFF_EXIT_CODE
        elif args.command == "self-test":
            run_self_tests(layout, execution=execution_overrides)
        elif args.command == "workflow":
            if args.preset == "analyze":
                fetal_options = {}
                if args.fetal_sex:
                    fetal_options["fetal_sex"] = args.fetal_sex
                if args.fetal_autosomes or args.fetal_x or args.fetal_y:
                    panels = {"autosomes": args.fetal_autosomes}
                    for role, choice in (("x", args.fetal_x), ("y", args.fetal_y)):
                        if choice:
                            marker, path = choice
                            panels[role] = {"marker": marker.upper(), "path": path}
                    fetal_options["fetal_panels"] = panels
                indexes = {}
                if args.use_bai and not args.confirm_external_bai:
                    raise ValidationError("Un BAI obsoleto può nascondere letture. Conferma con --confirm-external-bai.")
                for mode, entries in (("external", args.use_bai), ("export", args.save_index)):
                    for sid, path in entries or ():
                        if sid in indexes:
                            raise ValidationError(f"{sid}: scegliere una sola opzione per l'indice BAM.")
                        indexes[sid] = {"mode": mode, "path": path}
                run_dir = workflows.analyze(
                    **({"bam_indexes": indexes} if indexes else {}),
                    caller=args.caller, analyses=[part.strip().lower() for part in args.analyses.split(",") if part.strip()],
                    samples=args.sample, pileups=args.pileup, dnp_tables=args.dnp_table, snp_tables=args.snp_table,
                    pairs=args.pair, trios=args.trio, reference=args.reference,
                    **fetal_options,
                    **{key: getattr(args, key) for key in (
                        "dnp_panel", "snp_panel", "dnp_popfreq", "snp_popfreq",
                        "dnp_contamination_panel", "snp_contamination_panel", "dnp_cpin_panel", "snp_cpin_panel")},
                    dnp_cpi_cutoffs=_cutoff_paths(args.dnp_cpi_cutoff),
                    snp_cpi_cutoffs=_cutoff_paths(args.snp_cpi_cutoff),
                    dnp_analyses=[x.strip().lower() for x in args.dnp_analyses.split(",") if x.strip()] if args.dnp_analyses is not None else None,
                    snp_analyses=[x.strip().lower() for x in args.snp_analyses.split(",") if x.strip()] if args.snp_analyses is not None else None,
                    run_name=args.run_name,
                )
            elif args.preset == "dnp-contamination":
                run_dir = workflows.dnp_contamination(
                    bams=args.bam, bamlist=args.bamlist, reference=args.reference,
                    panel=args.panel, contamination_panel=args.contamination_panel,
                    parallel=args.parallel, run_name=args.run_name, snp_panel=args.snp_panel,
                )
            elif args.preset == "snp-batch":
                run_dir = workflows.snp_batch(
                    bams=args.bam, bamlist=args.bamlist, pileups=args.pileup,
                    reference=args.reference, panel=args.panel, run_name=args.run_name,
                )
            else:
                run_dir = workflows.dnp_cpi(
                    pairs=[(pair_id, _path(mother), _path(father))
                           for pair_id, mother, father in args.pair],
                    reference=args.reference, panel=args.panel, popfreq=args.popfreq,
                    err_const=args.err_const, cpi_panel=args.cpi_panel,
                    cutoffs=_cutoff_paths(args.cutoff),
                    cutoff_map=args.cutoff_map, include_contamination=args.preset == "dnp-contamination-cpi",
                    contamination_panel=getattr(args, "contamination_panel", None),
                    parallel=args.parallel, run_name=args.run_name, snp_panel=args.snp_panel,
                )
            print(f"{completion_label}: {run_dir}")
        elif args.command == "dnp-call":
            run_dir = workflows.dnp_call(
                bams=args.bam,
                bamlist=args.bamlist,
                reference=args.reference,
                panel=args.panel,
                parallel=args.parallel,
                run_name=args.run_name,
            )
            print(f"{completion_label}: {run_dir}")
        elif args.command == "snp-call":
            run_dir = workflows.snp_call(
                bam=args.bam,
                pileup=args.pileup,
                reference=args.reference,
                panel=args.panel,
                run_name=args.run_name,
            )
            print(f"{completion_label}: {run_dir}")
        elif args.command == "contamination":
            run_dir = workflows.contamination(
                inputs=args.input,
                input_dir=args.input_dir,
                panel=args.panel,
                run_name=args.run_name,
            )
            print(f"{completion_label}: {run_dir}")
        elif args.command == "cpi":
            run_dir = workflows.cpi(
                input_dir=args.input_dir,
                pairs=args.pairs,
                mother_prefix=args.mother_prefix,
                father_prefix=args.father_prefix,
                popfreq=args.popfreq,
                panel=args.panel,
                cutoffs=_cutoff_paths(args.cutoff),
                cutoff_map=args.cutoff_map,
                err_const=args.err_const,
                run_name=args.run_name,
            )
            print(f"{completion_label}: {run_dir}")
        elif args.command == "fetal-sex":
            run_dir = workflows.fetal_sex(autosomes=args.autosomes, x=args.x, y=args.y,
                                          dnp=args.dnp, run_name=args.run_name)
            print(f"{completion_label}: {run_dir}")
        elif args.command == "cpin":
            run_dir = workflows.cpin(input_dir=args.input_dir, trios=args.trios,
                                     mother_prefix=args.mother_prefix, father_prefix=args.father_prefix,
                                     child_prefix=args.child_prefix, popfreq=args.popfreq,
                                     panel=args.panel, run_name=args.run_name)
            print(f"{completion_label}: {run_dir}")
        else:
            parser.error(f"Comando non gestito: {args.command}")
    except (NewPatError, OSError) as exc:
        print(f"Errore: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt as exc:
        print("\nEsecuzione interrotta.", file=sys.stderr)
        for note in getattr(exc, "__notes__", ()):
            print(f"Avviso: {note}", file=sys.stderr)
        return 130
    finally:
        activity.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
