"""Avvio interattivo del collaudo con il Python incluso in NewPat."""

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path


KIT = Path(__file__).resolve().parent
VERSION = "0.9.100"
DIALOG_MAC = """on run argv
    set origin to POSIX file (item 2 of argv) as alias
    set selected to choose file with prompt (item 1 of argv) default location origin
    return POSIX path of selected
end run"""
DIALOG_WINDOWS = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Windows.Forms
$box = New-Object System.Windows.Forms.OpenFileDialog
try {
    $box.Title = $env:NEWPAT_KIT_DIALOG_TITLE
    $box.InitialDirectory = $env:NEWPAT_KIT_DIALOG_DIRECTORY
    $box.Filter = $env:NEWPAT_KIT_DIALOG_FILTER
    if ($box.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 2 }
    [Console]::WriteLine($box.FileName)
} finally { $box.Dispose() }
"""


def select_file(title, directory, filter_spec):
    print(title, flush=True)
    if not directory.is_dir():
        directory = Path.home()
    env = os.environ.copy()
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e", DIALOG_MAC, title, str(directory)]
    else:
        env.update(NEWPAT_KIT_DIALOG_TITLE=title, NEWPAT_KIT_DIALOG_DIRECTORY=str(directory),
                   NEWPAT_KIT_DIALOG_FILTER=filter_spec)
        command = [str(Path(env["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                   "-NoProfile", "-STA", "-Command", DIALOG_WINDOWS]
    result = subprocess.run(command, env=env, stdout=subprocess.PIPE, encoding="utf-8")
    if result.returncode or not result.stdout.strip():
        raise ValueError(f"Selezione annullata o non disponibile. {title}")
    return Path(result.stdout.rstrip("\r\n")).resolve(strict=True)


def required_input(supplied, directory, default_name, title, filter_spec):
    if supplied:
        return supplied.expanduser().resolve(strict=True)
    candidate = directory / default_name
    if candidate.is_file():
        return candidate
    return select_file(title, directory, filter_spec)


def read_identity(app):
    name = "macos-manifest.json" if sys.platform == "darwin" else "installer-manifest.json"
    manifest = json.loads((app / ".distribution" / name).read_text(encoding="utf-8-sig"))
    commit = manifest.get("source_commit", "")
    if manifest.get("version") != VERSION or not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError(f"Installa prima la candidata NewPat {VERSION}.")
    if sys.platform == "darwin" and (platform.machine() != "arm64" or manifest.get("architecture") != "arm64"):
        raise ValueError("Su Mac questo kit richiede la versione nativa Apple Silicon.")
    stamp = KIT / "source-commit.txt"
    if stamp.is_file() and stamp.read_text(encoding="ascii").strip() != commit:
        raise ValueError("Il commit di NewPat installato differisce dalla build associata al kit.")
    return commit


def profile_from_terminal():
    print("1. Rapido: ID16, DNP + contaminazione, seriale e automatico.")
    print("2. Standard: aggiunge ID22, il calling DNP/SNP e due campioni sintetici.")
    print("3. Esteso: aggiunge il limite di due worker e due esperimenti simultanei.")
    choices = {"1": "quick", "2": "standard", "3": "extended", "": "standard"}
    while True:
        answer = input("Profilo [1/2/3, Invio per standard]: ").strip()
        if answer in choices:
            return choices[answer]


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--profile", choices=("quick", "standard", "extended"))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--worker-caps", type=int, nargs="+", help="Limiti da provare nel profilo esteso, ad esempio 2 4.")
    parser.add_argument("--id16", type=Path)
    parser.add_argument("--id22", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--dnp-panel", type=Path)
    snp = parser.add_mutually_exclusive_group()
    snp.add_argument("--snp-panel", type=Path)
    snp.add_argument("--snp-tecnico", action="store_true", help="Deriva il pannello SNP per il carico di prova.")
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def run(options):
    if sys.platform not in {"win32", "darwin"}:
        raise ValueError("Questo kit utilizza NewPat installato su Windows 11 o macOS Apple Silicon.")
    app = options.app.expanduser().resolve(strict=True)
    commit = read_identity(app)
    print(f"NewPat {VERSION} | {commit}\nInstallazione: {app}", flush=True)
    profile = options.profile or profile_from_terminal()
    if not 1 <= options.repeats <= 20:
        raise ValueError("Scegli da 1 a 20 ripetizioni.")
    if options.worker_caps and (profile != "extended" or any(n < 2 or n > 32 for n in options.worker_caps)
                                or len(set(options.worker_caps)) != len(options.worker_caps)):
        raise ValueError("--worker-caps richiede il profilo esteso e valori distinti tra 2 e 32.")
    base = Path.home() / "Downloads" / "FileSapienzaTest"
    bam_filter = "BAM (*.bam)|*.bam"
    panel_filter = "Pannelli|*.txt;*.tsv;*.tab;*.bed|Tutti i file|*.*"
    id16 = required_input(options.id16, base, "ID16_11.bam", "Seleziona il BAM di ID16", bam_filter)
    base = id16.parent
    paths = {"--id16": id16}
    if profile != "quick":
        paths["--id22"] = required_input(options.id22, base, "ID22_11.bam", "Seleziona il BAM di ID22", bam_filter)
    paths["--reference"] = required_input(options.reference, base, "Homo_sapiens.GRCh37.dna.primary_assembly.fa",
                                           "Seleziona il riferimento FASTA associato ai BAM", "FASTA|*.fa;*.fasta;*.fna;*.gz;*.bgz;*.bgzf|Tutti i file|*.*")
    paths["--dnp-panel"] = required_input(options.dnp_panel, base, "DNPs_list_newpat_.txt",
                                           "Seleziona il pannello DNP usato per questi BAM", panel_filter)
    if profile != "quick":
        if options.snp_panel:
            paths["--snp-panel"] = options.snp_panel.expanduser().resolve(strict=True)
        elif not options.snp_tecnico:
            while True:
                answer = input("Pannello SNP: Invio per derivarlo dal DNP, P per scegliere il file originale: ").strip().upper()
                if answer in {"", "P"}:
                    break
            if answer:
                paths["--snp-panel"] = select_file("Seleziona il pannello SNP originale", base, panel_filter)
    if options.output:
        output = options.output.expanduser().resolve()
    elif sys.platform == "win32":
        output = Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop" / "collaudi"
    else:
        output = Path.home() / "Downloads" / "Collaudi-NewPat"
    paths["--output"] = output
    print(f"\nProfilo: {profile} | Ripetizioni: {options.repeats}")
    for key, path in paths.items():
        print(f"{key[2:]}: {path}")
    if profile != "quick" and "--snp-panel" not in paths:
        print("Pannello SNP di prova generato dal DNP.")
    driver = KIT / "field_benchmark" / "field_benchmark.py"
    if not driver.is_file():
        raise ValueError("Estrai l'intero kit prima di avviare il collaudo.")
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", str(driver), "--app", str(app),
               "--profile", profile, "--repeats", str(options.repeats)]
    if options.worker_caps:
        command += ["--worker-caps", *map(str, options.worker_caps)]
    for option, path in paths.items():
        command.extend([option, str(path)])
    return subprocess.run(command).returncode


if __name__ == "__main__":
    try:
        sys.exit(run(arguments()))
    except (OSError, ValueError, KeyError, EOFError) as exc:
        print(f"Avvio interrotto. {exc}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
