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
        selected = supplied.expanduser().resolve(strict=True)
        if not selected.is_file():
            raise ValueError(f"È richiesto un file. {title}")
        return selected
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


def arguments(argv=None):
    parser = argparse.ArgumentParser(description="Collaudo compatto NewPat con ID16_11 e campioni sintetici.")
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--id16", type=Path, help="Percorso di ID16_11.bam")
    parser.add_argument("--reference", type=Path, help="FASTA indicizzato usato con ID16_11")
    parser.add_argument("--dnp-panel", type=Path, help="Pannello DNP usato con ID16_11")
    parser.add_argument("--output", type=Path, help="Cartella locale per le sessioni di collaudo")
    return parser.parse_args(argv)


def run(options):
    if sys.platform not in {"win32", "darwin"}:
        raise ValueError("Questo kit utilizza NewPat installato su Windows 11 o macOS Apple Silicon.")
    app = options.app.expanduser().resolve(strict=True)
    commit = read_identity(app)
    print(f"NewPat {VERSION} | {commit}\nInstallazione: {app}", flush=True)
    base = Path.home() / "Downloads" / "FileSapienzaTest"
    id16 = required_input(options.id16, base, "ID16_11.bam", "Seleziona ID16_11.bam", "ID16_11.bam|ID16_11.bam")
    if id16.name.casefold() != "id16_11.bam":
        raise ValueError(f"Questo collaudo richiede ID16_11.bam. Hai selezionato {id16.name}.")
    base = id16.parent
    reference = required_input(options.reference, base, "Homo_sapiens.GRCh37.dna.primary_assembly.fa",
                               "Seleziona il riferimento FASTA usato con ID16_11",
                               "FASTA|*.fa;*.fasta;*.fna;*.gz;*.bgz;*.bgzf|Tutti i file|*.*")
    dnp = required_input(options.dnp_panel, base, "DNPs_list_newpat_.txt",
                         "Seleziona il pannello DNP usato con ID16_11",
                         "Pannelli|*.txt;*.tsv;*.tab;*.bed|Tutti i file|*.*")
    if options.output:
        output = options.output.expanduser().resolve()
    elif sys.platform == "win32":
        output = Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop" / "collaudi"
    else:
        output = Path.home() / "Downloads" / "Collaudi-NewPat"
    print(f"\nBAM: {id16}\nRiferimento: {reference}\nPannello DNP: {dnp}\nRisultati: {output}", flush=True)
    print("Collaudo: un controllo di famiglia sintetico, due analisi di ID16_11 (seriale e automatica) "
          "e cinque analisi su BAM sintetici.", flush=True)
    driver = KIT / "field_benchmark" / "field_benchmark.py"
    if not driver.is_file():
        raise ValueError("Estrai l'intero kit prima di avviare il collaudo.")
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", str(driver), "--app", str(app),
               "--id16", str(id16), "--reference", str(reference), "--dnp-panel", str(dnp), "--output", str(output)]
    return subprocess.run(command).returncode


if __name__ == "__main__":
    try:
        sys.exit(run(arguments()))
    except (OSError, ValueError, KeyError, EOFError) as exc:
        print(f"Avvio interrotto. {exc}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
