"""Editable, side-effect-free input forms for the guided CLI."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from newpat.adapters.panels import read_dnp_list, read_snp_positions
from newpat.errors import Cancelled, ValidationError
from newpat.scientific_options import edit_scientific_settings
from newpat_scientific.files import require_population_frequencies
from newpat_scientific.panels import read_position_panel as read_typed_panel
from newpat.experiments.options import ExecutionOptions
from newpat.paths import ProjectLayout, _SAFE_RUN_NAME
from newpat.validation.files import (
    require_contamination_input, require_directory, require_file,
    require_sidecar, require_snp_pileup,
)


class Back(Exception):
    """Return to the preceding field, retaining the collected values."""


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"
    default: str = ""
    required: bool = True
    options: tuple[tuple[str, str, str], ...] = ()
    check: Callable[[Any], Any] | None = None


def unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def navigation(value: str) -> str:
    value = value.strip()
    if value.casefold() == ":annulla":
        raise Cancelled
    if value.casefold() == ":indietro":
        raise Back
    return value


def parallel_summary(options: ExecutionOptions) -> str:
    mode = "Seriale (un processo di calcolo)" if options.execution_mode == "serial" else "Automatico"
    limit = str(options.max_workers) if options.max_workers is not None else "automatico"
    return (f"Calcolo: {mode}; massimo processi di calcolo: {limit}; "
            f"blocchi DNP: {options.dnp_block_mib} MiB / {options.dnp_block_loci} loci.")


def edit_parallel_options(ui: Any, options: ExecutionOptions) -> ExecutionOptions:
    """Edit a reviewed copy; cancelling leaves the caller's options untouched."""
    candidate = options
    while True:
        ui.message("Il massimo di processi di calcolo vale per la preparazione del pileup DNP/SNP e per il successivo calcolo R dei cinque moduli. "
                   "Campioni e blocchi condividono il limite; la scelta automatica considera CPU, memoria e lavoro disponibile.", kind="muted")
        ui.message("I processi di coordinamento possono aggiungersi ai processi di calcolo. "
                   "Questo massimo e' distinto dal limite dei processi del container, che include tutti i processi.", kind="muted")
        ui.message("I MiB dei blocchi misurano l'input grezzo, non la RAM occupata da R. "
                   "I gruppi indivisibili possono superare gli obiettivi di dimensione e loci.", kind="muted")
        ui.message("La modalita' seriale usa un solo processo di calcolo alla volta anche se e' salvato un massimo maggiore.", kind="muted")
        action = ui.menu("Parallelismo e blocchi", [
            ("1", "Modalita' di esecuzione", "Automatica" if candidate.execution_mode == "auto" else "Seriale"),
            ("2", "Massimo processi di calcolo", str(candidate.max_workers) if candidate.max_workers is not None else "Automatico"),
            ("3", "Dimensione obiettivo blocchi DNP (MiB)", str(candidate.dnp_block_mib)),
            ("4", "Massimo obiettivo loci per blocco DNP", str(candidate.dnp_block_loci)),
            ("9", "Applica questi valori", "Torna al riepilogo precedente"),
            ("0", "Annulla modifiche", "Conserva i valori precedenti"),
        ], default="0").strip().casefold()
        if action == ":annulla":
            raise Cancelled
        if action in {"0", ":indietro"}:
            return options
        if action == "9":
            return candidate
        if action == "1":
            selected = ui.menu("Modalita' di esecuzione", [
                ("1", "Automatica", "Parallelismo entro CPU, RAM e massimo processi di calcolo"),
                ("2", "Seriale", "Un solo processo di calcolo alla volta"),
                ("0", "Indietro", "Mantiene la scelta"),
            ], default="1" if candidate.execution_mode == "auto" else "2").strip().casefold()
            if selected == ":annulla":
                raise Cancelled
            if selected in {"1", "2"}:
                candidate = replace(candidate, execution_mode="auto" if selected == "1" else "serial")
            continue
        fields = {"2": ("max_workers", "Massimo processi di calcolo"),
                  "3": ("dnp_block_mib", "Dimensione blocchi DNP (MiB)"),
                  "4": ("dnp_block_loci", "Massimo loci per blocco DNP")}
        if action not in fields:
            ui.message("Scegliere una delle opzioni indicate.", kind="error")
            continue
        key, label = fields[action]
        if key == "max_workers":
            ui.message(":vuoto ripristina la scelta automatica del massimo di processi di calcolo.", kind="muted")
        current = getattr(candidate, key)
        try:
            answer = navigation(ui.prompt(label, default=str(current) if current is not None else ""))
            if answer == ":vuoto" and key == "max_workers":
                value = None
            elif not answer:
                continue
            else:
                value = int(answer)
            candidate = replace(candidate, **{key: value})
        except Back:
            continue
        except (ValueError, ValidationError) as exc:
            ui.message(f"Valore non valido: {exc}", kind="error")


def check_reference(path: Path) -> None:
    if path.suffix.lower() in {".fai", ".gzi"}:
        candidate = path.with_suffix("")
        raise ValidationError(
            f"E' stato selezionato un indice {path.suffix}, non il file FASTA delle sequenze. "
            f"Verificare e inserire il riferimento corrispondente: {candidate}. "
            "Il percorso non viene sostituito automaticamente."
        )
    require_sidecar(path, ".fai", "Indice FASTA")
    if path.suffix.lower() in {".gz", ".bgz", ".bgzf"}:
        require_sidecar(path, ".gzi", "Indice FASTA BGZF")


def check_bamlist(path: Path) -> None:
    selected = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        entry = Path(unquote(line.strip())).expanduser()
        selected.append(require_file(entry if entry.is_absolute() else path.parent / entry, "BAM"))
    if not selected:
        raise ValidationError("La lista BAM e' vuota.")
    if len(set(selected)) != len(selected):
        raise ValidationError("Lo stesso BAM compare piu' volte nella lista.")


def check_name(value: str) -> None:
    if any(c in value for c in "/\\") or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValidationError("Usare un identificativo senza separatori di cartella o caratteri di controllo.")


def check_pairs(value: str) -> None:
    pairs = []
    for pair in value.split(","):
        ids = [part.strip() for part in pair.split(":")]
        if len(ids) != 2 or not all(ids):
            raise ValidationError("Coppie: usare madre:padre, per esempio A1:A1,A2:A2.")
        for identifier in ids:
            check_name(identifier)
        pairs.append(":".join(ids))
    if len(set(pairs)) != len(pairs):
        raise ValidationError("Coppia CPI duplicata.")


def check_popfreq(path: Path) -> None:
    require_population_frequencies(path)


def check_count_panel(path: Path) -> None:
    """Accept either coordinate schema; consumers validate the selected type."""
    try:
        read_typed_panel(path, "DNP")
    except ValidationError:
        read_typed_panel(path, "SNP")


class WorkflowForm:
    """Retain values in memory; no run is created until the caller executes it."""

    TITLES = {"1": "DNPcall", "2": "SNPcall", "3": "Contamination", "4": "CPI", "f": "Sesso fetale"}

    def __init__(self, choice: str, ui: Any, layout: ProjectLayout, err_const: float,
                 *, defaults: dict[str, Any] | None = None):
        self.choice, self.ui, self.layout, self.err_const = choice, ui, layout, err_const
        # Saved defaults are proposed and validated again when each field is read.
        self.values: dict[str, Any] = dict(defaults or {})
        self.execution_options = ExecutionOptions()
        self.scientific_settings = {}

    @property
    def title(self) -> str:
        return self.TITLES[self.choice]

    def fields(self) -> list[Field]:
        values = self.values
        if self.choice == "1":
            result = [Field("mode", "Input DNPcall", "choice", "1", options=(
                ("1", "Uno o piu' file BAM o CRAM", "Un percorso per riga"),
                ("2", "File bamlist", "Percorsi relativi alla cartella della lista"),
            ))]
            result += ([Field("bamlist", "File bamlist", "file", check=check_bamlist)]
                       if values.get("mode") == "2" else [Field("bams", "BAM o CRAM", "files")])
            result += [Field("reference", "File FASTA di riferimento", "file", check=check_reference),
                       Field("panel", "Pannello DNP", "file", check=read_dnp_list)]
        elif self.choice == "f":
            result = [Field("sex_table_layout", "Tabelle del cfDNA materno", "choice", "2", options=(
                ("2", "Due tabelle", "DNP autosomi + X insieme e SNP Y"),
                ("3", "Tre tabelle", "DNP autosomi, DNP X e SNP Y separati"),
            ))]
            if values.get("sex_table_layout", "2") == "2":
                result.append(Field("dnp", "Tabella DNP con autosomi e cromosoma X", "file"))
            else:
                result += [Field("autosomes", "Tabella DNP autosomica del cfDNA materno", "file"),
                           Field("x", "Tabella DNP del cromosoma X dello stesso campione", "file")]
            result.append(Field("y", "Tabella SNP del cromosoma Y dello stesso campione", "file"))
        elif self.choice == "2":
            result = [Field("mode", "Input SNPcall", "choice", "1", options=(
                ("1", "BAM o CRAM e riferimento", "Preparazione automatica del pileup"),
                ("2", "Pileup esistente", "Con QNAME nella settima colonna"),
            ))]
            if values.get("mode") == "2":
                result += [Field("pileup", "Pileup SNP", "file", check=require_snp_pileup)]
            else:
                result += [Field("bam", "BAM o CRAM", "file"),
                           Field("reference", "File FASTA di riferimento", "file", check=check_reference)]
            result += [Field("panel", "Lista SNP (chr, pos, ref, alt)", "file",
                             check=lambda path: read_snp_positions(path, for_bed=values.get("mode") != "2"))]
        elif self.choice == "3":
            result = [Field("mode", "Input Contamination", "choice", "1", options=(
                ("1", "Tabelle singole", "Selezione esplicita dei file"),
                ("2", "Cartella", "TXT/TSV anche nelle sottocartelle"),
            ))]
            result += ([Field("input_dir", "Cartella di input", "directory")]
                       if values.get("mode") == "2" else
                       [Field("inputs", "Tabella campione", "files", check=require_contamination_input)])
            result += [Field("panel", "Pannello SNP o DNP", "file", check=check_count_panel)]
        else:
            result = [Field("input_dir", "Cartella cfDNA materno e presunto padre", "directory"),
                      Field("pairs", "Coppie (esempio A1:A1,A2:A2)", check=check_pairs),
                      Field("mother_prefix", "Prefisso file cfDNA materno", default="Mother", required=False, check=check_name),
                      Field("father_prefix", "Prefisso file presunto padre", default="Father", required=False, check=check_name),
                      Field("popfreq", "Frequenze di popolazione", "file", check=check_popfreq),
                      Field("cutoff_mode", "Selezione dei siti CPI", "choice", "0", options=(
                          ("0", "Tutti i siti", "Modalita' ALL"),
                          ("1", "Pannello singolo", "Coordinate SNP o DNP"),
                          ("2", "Etichette e file", "Uno o piu' cutoff"),
                          ("3", "Mappa nativa", "etichetta=file,etichetta2=file2")))]
            cutoff_mode = values.get("cutoff_mode", "0")
            if cutoff_mode == "1":
                result.append(Field("panel", "Pannello di coordinate SNP o DNP", "file", check=check_count_panel))
            elif cutoff_mode == "2":
                result.append(Field("cutoffs", "Cutoff con etichetta", "cutoffs"))
            elif cutoff_mode == "3":
                result.append(Field("cutoff_map", "Mappa cutoff (etichetta=file,etichetta2=file2)"))
            result.append(Field("err_const", "Costante di errore (vuoto = valore scientifico SNP/DNP)", "number", required=False))
        return result + [Field("run_name", "Nome nuova esecuzione (vuoto = automatico)", "run", required=False)]

    def _guide(self, field: Field, default: str = "") -> None:
        """Keep instructions beside the input they describe, including retries."""
        guides = {
            "sex_table_layout": "Scegliere come sono organizzati i conteggi DNP. In entrambi i casi serve anche la tabella SNP del cromosoma Y dello stesso campione.",
            "dnp": "Selezionare una tabella DNP del campione materno con autosomi e marcatori X già validati per specificità.",
            "autosomes": "Selezionare i conteggi DNP autosomici di un campione di cfDNA materno.",
            "x": "Selezionare i conteggi DNP dei marcatori X validati per specificità.",
            "y": "Selezionare i conteggi SNP dei marcatori Y validati per specificità.",
            "bams": "Selezionare uno o piu' file BAM o CRAM: incollare un percorso per volta e premere Invio.",
            "bam": "Incollare il percorso di un singolo file BAM o CRAM. NewPat preparera' il pileup per SNPcall.",
            "bamlist": "Scegliere un file di testo con un percorso BAM o CRAM per riga, senza intestazione. I percorsi nella lista sono relativi alla cartella della lista stessa, oppure completi.",
            "reference": "Selezionare il file FASTA delle sequenze, per esempio genome.fa, non il suo indice .fai o .gzi. Usare la stessa assembly degli allineamenti e del pannello. L'indice .fai deve trovarsi accanto al FASTA; per FASTA compresso BGZF serve anche .gzi.",
            "pileup": "Scegliere un pileup separato da tabulazioni, senza intestazione, con i nomi delle letture (QNAME) nella settima colonna; e' il formato samtools --output-QNAME.",
            "inputs": "Scegliere le tabelle dei campioni, una per volta. Ogni tabella deve contenere chr, pos (SNP) oppure pos1 e pos2 (DNP), REF, ALT, N_REF, N_ALT e N_Other, separati da tabulazioni. La colonna ratio_REF_ALT è facoltativa.",
            "pairs": "Indicare gli identificativi madre:padre, separando le coppie con una virgola. Esempio: A1:A1,A2:A2. Con i prefissi predefiniti, A1:A1 usa MotherA1.txt e FatherA1.txt.",
            "mother_prefix": "Il nome del file e' prefisso + identificativo materno + .txt. Esempio: Mother + A1 diventa MotherA1.txt. :vuoto elimina il prefisso.",
            "father_prefix": "Il nome del file e' prefisso + identificativo paterno + .txt. Esempio: Father + A1 diventa FatherA1.txt. :vuoto elimina il prefisso.",
            "popfreq": "Scegliere la tabella delle frequenze di popolazione, separata da tabulazioni, con coordinate chr/pos (SNP) oppure chr/pos1/pos2 (DNP), Ref_f.pop e Alt_f.pop.",
            "cutoffs": "Per ciascun gruppo di siti inserire prima un'etichetta, poi il percorso del file di coordinate. Esempio di etichetta: pannello_A. Non usare virgole o '=' nell'etichetta.",
            "cutoff_file": "Scegliere il file di coordinate per l'etichetta appena inserita: chr, pos per SNP oppure chr, pos1, pos2 per DNP. Il pannello può anche includere REF e ALT.",
            "cutoff_map": "Inserire etichetta=percorso, separando i gruppi con una virgola. Esempio: pannello_A=panels/a.txt,pannello_B=panels/b.txt. I file devono contenere le coordinate dello stesso tipo SNP/DNP delle tabelle.",
            "err_const": "Lasciare vuoto per usare la costante SNP o DNP dei parametri scientifici. Un valore esplicito sovrascrive la costante del tipo di marcatori selezionato per questa analisi.",
            "run_name": "Il nome identifica una nuova cartella di esecuzione. Le cartelle gia' esistenti non vengono sovrascritte.",
            "cutoff_mode": "Scegliere se usare tutti i siti disponibili o limitare l'analisi a uno o piu' gruppi di coordinate. Ogni modalita' richiedera' solo i propri input.",
        }
        if field.key == "mode":
            text = {
                "1": "Scegliere come fornire i file BAM o CRAM: inserire i percorsi uno per volta oppure usare un file che li elenca. In seguito saranno richiesti FASTA e pannello DNP.",
                "2": "Scegliere BAM o CRAM e riferimento per preparare il pileup, oppure un pileup gia' disponibile. In entrambe le modalita' serve una lista SNP.",
                "3": "Scegliere singole tabelle dei campioni oppure una cartella da esaminare. In seguito sarà richiesto il pannello SNP o DNP corrispondente alle tabelle.",
            }[self.choice]
        elif field.key == "input_dir":
            text = ("Scegliere la cartella delle tabelle dei campioni. NewPat cerca file TXT e TSV anche nelle sottocartelle. Ogni tabella deve contenere chr, pos (SNP) oppure pos1 e pos2 (DNP), REF, ALT, N_REF, N_ALT e N_Other. La colonna ratio_REF_ALT è facoltativa."
                    if self.choice == "3" else
                    "Scegliere la cartella delle tabelle cfDNA materno e presunto padre. I file devono chiamarsi prefisso + identificativo + .txt, per esempio MotherA1.txt e FatherA1.txt. Coppie e prefissi saranno richiesti nei passaggi successivi.")
        elif field.key == "panel":
            text = ("Il pannello DNP indica le posizioni e gli alleli da analizzare. Scegliere un file senza intestazione: cinque colonne chr, pos1, pos2, REF, ALT. Le due posizioni devono essere adiacenti e gli alleli di due basi. DNP_list.txt e' un nome di esempio: il file puo' avere un altro nome."
                    if self.choice == "1" else
                    "Scegliere una tabella separata da tabulazioni con intestazione chr, pos, ref, alt. Esempio di riga: chr1, 1770788, C, G. E' accettato anche il formato precedente pos, ref, alt con coordinate chr1:1770788. Le posizioni devono essere comprese tra 2 e 2147483646."
                    if self.choice == "2" else
                    "Scegliere le coordinate SNP (chr, pos) oppure DNP (chr, pos1, pos2) da includere. Il tipo deve corrispondere alle tabelle. Sono accettati anche pannelli con REF e ALT.")
        else:
            text = guides[field.key]
        self.ui.message(text, kind="muted")
        if field.kind in {"file", "files", "directory"}:
            self.ui.message("Incollare un percorso completo o relativo alla cartella corrente, anche tra virgolette. In Esplora file si puo' usare 'Copia come percorso'.", kind="muted")
        if field.kind == "choice":
            self.ui.message("Selezionare una voce del menu; Invio conferma la selezione proposta.", kind="muted")
        elif field.kind not in {"files", "cutoffs"}:
            if default:
                self.ui.message("Invio mantiene il valore tra parentesi quadre; per cambiarlo, scrivere il nuovo valore.", kind="muted")
            elif not field.required:
                self.ui.message("Invio senza testo assegna un nome automatico." if field.kind == "run" else "Invio lascia il campo vuoto.", kind="muted")
            else:
                self.ui.message("Inserire il valore richiesto e premere Invio. Il campo non puo' essere lasciato vuoto.", kind="muted")
        self.ui.message(":indietro torna al campo precedente; :annulla torna al menu. Nei campi di testo, 0 non annulla.", kind="muted")

    def _selected(self, field: Field, answer: str) -> None:
        label = next(label for key, label, _ in field.options if key == answer)
        if field.key == "mode":
            detail = {
                ("1", "1"): "La lista richiede almeno un allineamento; dopo averlo aggiunto si puo' continuare con Invio o aggiungerne altri.",
                ("1", "2"): "L'input e' il percorso del file bamlist che elenca gli allineamenti da analizzare.",
                ("2", "1"): "Sono richiesti BAM o CRAM, FASTA indicizzato e lista SNP.",
                ("2", "2"): "Sono richiesti pileup con QNAME e lista SNP. Il FASTA non viene richiesto.",
                ("3", "1"): "La lista richiede almeno una tabella; dopo averla aggiunta si puo' continuare con Invio o aggiungerne altre.",
                ("3", "2"): "L'input e' il percorso della cartella che contiene le tabelle dei campioni.",
            }[(self.choice, answer)]
        elif field.key == "cutoff_mode":
            detail = {
                "0": "Non occorre fornire un file di coordinate aggiuntivo.",
                "1": "È richiesto il pannello di coordinate corrispondente ai marcatori analizzati.",
                "2": "Ogni etichetta identifica un file di coordinate.",
                "3": "Le associazioni etichetta=percorso sono separate da virgole.",
            }[answer]
        else:
            detail = "La modalita' scelta sara' riportata nel riepilogo prima dell'avvio."
        self.ui.message(f"Selezione: {label}. {detail}", kind="muted")

    def _path_guide(self) -> None:
        """Expose the actual resolution base without changing path semantics."""
        self.ui.message(f"Base dei percorsi relativi: {Path.cwd()}", kind="muted")
        self.ui.message("L'impostazione Dati non cambia questa base. Un percorso completo evita ambiguita'.", kind="muted")

    def _text(self, field: Field, default: str) -> str:
        while True:
            if field.kind in {"file", "directory"} or field.key == "cutoff_map":
                self._path_guide()
            answer = navigation(self.ui.prompt(field.label, default=default,
                                               path=field.kind in {"file", "directory"}))
            if answer.casefold() == ":vuoto":
                answer = ""
            elif not answer:
                answer = default
            if answer or not field.required:
                return answer
            self.ui.message("Nessun valore inserito. Compilare questo campo per proseguire, oppure usare :indietro o :annulla.", kind="muted")

    def _file(self, field: Field, value: str) -> Path:
        path = require_file(Path(unquote(value)), field.label)
        if field.check:
            field.check(path)
        return path

    def _collection(self, field: Field) -> list:
        current = list(self.values.get(field.key, []))
        self._guide(field)
        if current:
            self.ui.message(self.format_value(current))
            while True:
                action = navigation(self.ui.menu("Elenco gia' inserito", [
                    ("1", "Mantieni", ""), ("2", "Sostituisci", ""),
                    ("3", "Aggiungi", ""),
                ] + ([("4", "Rimuovi il valore predefinito", "")] if not field.required else [])
                  + [("0", "Indietro", "")], default="1"))
                if action == "0":
                    raise Back
                if action == "1":
                    try:
                        for item in current:
                            if field.kind == "cutoffs":
                                self._file(Field("cutoff_file", "File cutoff", "file",
                                                 check=check_count_panel), str(item[1]))
                            else:
                                self._file(field, str(item))
                    except (ValidationError, OSError, ValueError, csv.Error) as exc:
                        self.ui.message(str(exc), kind="error")
                        self.ui.message("Sostituire l'elenco per correggere i percorsi non disponibili.", kind="muted")
                        continue
                    return current
                if action == "4" and not field.required:
                    return []
                if action in {"2", "3"}:
                    current = [] if action == "2" else current
                    break
                self.ui.message("Scegliere una delle opzioni indicate.", kind="error")
        while True:
            try:
                if current:
                    self.ui.message(f"Elementi inseriti: {len(current)}. Aggiungerne un altro oppure premere Invio senza testo per continuare.", kind="muted")
                else:
                    self.ui.message("Inserire il primo elemento per iniziare la lista. Invio senza testo mantiene aperto questo passaggio."
                                    if field.required else "Inserire il primo elemento oppure premere Invio per non salvare un elenco predefinito.", kind="muted")
                if field.kind == "cutoffs":
                    label = navigation(self.ui.prompt("Altra etichetta cutoff (Invio per continuare)" if current else "Prima etichetta cutoff"))
                    if label.casefold() == ":vuoto" and not field.required:
                        return []
                    if not label:
                        if current or not field.required:
                            return current
                        continue
                    if any(c in label for c in ",=") or any(ord(c) < 32 for c in label):
                        raise ValidationError("Etichetta cutoff non valida: evitare virgole e '='.")
                    if label in {item[0] for item in current}:
                        raise ValidationError("Etichetta cutoff duplicata.")
                    source = self._read(Field("cutoff_file", "File cutoff", "file", check=check_count_panel))
                    item = (label, source)
                else:
                    prompt = ("Altro file (Invio per continuare)" if current else
                              "Percorso del primo BAM o CRAM" if field.key == "bams" else
                              "Percorso del primo pileup SNP" if field.key == "pileups" else "Percorso della prima tabella")
                    self._path_guide()
                    raw = navigation(self.ui.prompt(prompt, path=True))
                    if not raw:
                        if current:
                            return current
                        continue
                    item = self._file(field, raw)
                    if item in current:
                        raise ValidationError("Il file e' gia' presente nella lista.")
                current.append(item)
                self.values[field.key] = list(current)
                self.ui.message(f"Aggiunto ({len(current)}): {self.format_value(item)}", kind="success")
            except (ValidationError, OSError, ValueError, csv.Error) as exc:
                self.ui.message(str(exc), kind="error")
                self._guide(field)

    def _read(self, field: Field) -> Any:
        if field.kind in {"files", "cutoffs"}:
            return self._collection(field)
        existing = self.values.get(field.key, field.default)
        default = "" if existing is None else str(existing)
        while True:
            self._guide(field, default)
            try:
                if field.kind == "choice":
                    answer = navigation(self.ui.menu(field.label, list(field.options), default=default))
                    if answer not in {item[0] for item in field.options}:
                        raise ValidationError("Scegliere una delle opzioni indicate.")
                    self._selected(field, answer)
                    return answer
                answer = self._text(field, default)
                if field.kind == "file":
                    return self._file(field, answer) if answer or field.required else None
                if field.kind == "directory":
                    return require_directory(Path(unquote(answer)), field.label)
                if field.kind == "number":
                    if not answer and not field.required:
                        return None
                    try:
                        number = float(answer)
                    except ValueError:
                        number = float("nan")
                    if not math.isfinite(number) or number < 0:
                        raise ValidationError("Inserire un numero finito maggiore o uguale a zero, usando il punto decimale.")
                    if field.key == "err_const" and not 0 < number <= 1:
                        raise ValidationError("La costante di errore deve essere maggiore di zero e non superiore a uno.")
                    return number
                if field.kind == "run":
                    if not answer:
                        return None
                    name = _SAFE_RUN_NAME.sub("-", answer.strip()).strip("-.")
                    if not name:
                        raise ValidationError("Il nome dell'esecuzione non contiene caratteri validi.")
                    if (self.layout.runs_dir / name).exists():
                        raise ValidationError(f"Esecuzione gia' presente: {name}. Scegliere un nuovo nome.")
                    if name != answer:
                        self.ui.message(f"Nome normalizzato: {name}")
                    return name
                if field.check:
                    field.check(answer)
                return answer
            except (ValidationError, OSError, ValueError, csv.Error) as exc:
                self.ui.message(str(exc), kind="error")

    def collect(self, start: int = 0, *, single: bool = False) -> None:
        index = start
        while True:
            fields = self.fields()
            if index >= len(fields):
                return
            field = fields[index]
            self.ui.heading(f"{self.title} / {index + 1} di {len(fields)} / {field.label}")
            try:
                self.values[field.key] = self._read(field)
            except Back:
                if index == 0:
                    raise Cancelled
                index -= 1
                continue
            if single:
                # One newly revealed choice can itself reveal more inputs.
                active = self.fields()
                index = next((i for i, item in enumerate(active) if item.key not in self.values), len(active))
            else:
                index += 1

    @staticmethod
    def format_value(value: Any) -> str:
        if value is None or value == "":
            return "(automatico o vuoto)"
        if isinstance(value, list):
            return "\n".join(WorkflowForm.format_value(item) for item in value)
        if isinstance(value, tuple):
            return f"{value[0]} = {value[1]}"
        return str(value)

    def review(self, *, dry_run: bool = False, performance_diagnostics: bool = False) -> bool:
        # This is an execution choice, never a scientific parameter or a saved default.
        self.performance_diagnostics = False
        while True:
            self.ui.heading(f"{self.title} / Riepilogo prima dell'avvio")
            fields = self.fields()
            for field in fields:
                value = self.values[field.key]
                if field.options:
                    rendered = next(label for key, label, _ in field.options if key == value)
                elif value is None and field.key == "run_name":
                    rendered = "Automatico"
                elif value == "":
                    rendered = "(vuoto)"
                else:
                    rendered = self.format_value(value)
                self.ui.message(f"{field.label}: {rendered}")
            self._show_sample_names()
            destination = self.layout.runs_dir / (self.values.get("run_name") or "<nome automatico>")
            self.ui.message(f"Destinazione: {destination}")
            self.ui.message(parallel_summary(self.execution_options))
            if self.scientific_settings:
                self.ui.message("Parametri scientifici personalizzati:")
                for module, overrides in self.scientific_settings.items():
                    for key, value in overrides.items():
                        self.ui.message(f"  {module}.{key} = {value}")
            self.ui.message("Parametri predefiniti, limiti e costanti sono consultabili e modificabili dalla voce 5.", kind="muted")
            self.ui.message("Controllare gli input. 'Modifica un campo' permette di correggerli conservando gli altri valori.", kind="muted")
            self.ui.message("La conferma preparera' file e comandi, senza eseguire il calcolo scientifico." if dry_run else
                            "Il calcolo scientifico iniziera' solo confermando 'Avvia analisi'.", kind="muted")
            self.ui.message(
                "La diagnostica delle prestazioni raccoglie CPU, memoria e tempi nella cartella del run. "
                "Puo' aumentare il tempo di esecuzione; non modifica i parametri scientifici e non invia dati.",
                kind="muted",
            )
            if performance_diagnostics:
                self.ui.message("Diagnostica richiesta da riga di comando per la prossima analisi. La scelta vale solo per questa esecuzione.", kind="muted")
            start_label = "Prepara dry-run" if dry_run else "Avvia analisi"
            choice = self.ui.menu("Come procedere?", [
                ("1", start_label + (" con diagnostica prestazioni" if performance_diagnostics else ""),
                 "Con i valori mostrati"),
                ("2", "Modifica un campo", "Gli altri valori vengono conservati"),
                ("3", start_label + (" senza diagnostica" if performance_diagnostics else " con diagnostica prestazioni"),
                 "Solo per questa esecuzione"),
                ("4", "Parallelismo e blocchi", "Modifica solo questa analisi; le preferenze salvate restano invariate"),
                ("5", "Parametri scientifici e costanti", "Leggi tutti i valori e modifica i parametri per questa analisi"),
                ("0", "Annulla", "Torna al menu senza avviare"),
            ], default="0")
            if choice in {"0", ":annulla", ":indietro"}:
                return False
            if choice in {"1", "3"}:
                try:
                    self._validate_review()
                except ValidationError as exc:
                    self.ui.message(str(exc), kind="error")
                    continue
                self.performance_diagnostics = performance_diagnostics if choice == "1" else not performance_diagnostics
                return True
            if choice == "5":
                self.scientific_settings = edit_scientific_settings(self.ui, self.scientific_settings)
                continue
            if choice == "4":
                self.execution_options = edit_parallel_options(self.ui, self.execution_options)
                continue
            if choice != "2":
                self.ui.message("Scegliere una delle opzioni indicate.", kind="error")
                continue
            selected = self.ui.menu("Campo da modificare", [
                (str(index + 1), field.label, "") for index, field in enumerate(fields)
            ] + [("0", "Torna al riepilogo", "")])
            if selected in {"0", ":indietro"}:
                continue
            if selected == ":annulla":
                return False
            field_numbers = {str(index + 1): index for index in range(len(fields))}
            if selected not in field_numbers:
                self.ui.message("Campo non valido.", kind="error")
                continue
            self.collect(field_numbers[selected], single=True)

    def _validate_review(self) -> None:
        """Validate relationships between the reviewed fields before launch."""

    def _show_sample_names(self) -> None:
        """Explain the presentation identity without creating files or running R."""
        from newpat.experiments.workflow_inputs import select_bams
        from newpat_scientific.cpi import normalize_pairs

        arguments = self.arguments()
        paths = []
        pairs = arguments.get("pairs")
        if isinstance(pairs, list):
            for _, mother, father in pairs:
                for path in (mother, father):
                    path = Path(path).resolve()
                    if not any(path == other or path.samefile(other) for other in paths):
                        paths.append(path)
        elif any(arguments.get(key) is not None for key in ("bam", "bams", "bamlist")):
            paths, _ = select_bams(bam=arguments.get("bam"), bams=arguments.get("bams"),
                                    bamlist=arguments.get("bamlist"))
        elif arguments.get("pileups"):
            paths = arguments["pileups"]
        elif arguments.get("pileup"):
            paths = [arguments["pileup"]]
        elif arguments.get("inputs"):
            paths = arguments["inputs"]
        elif isinstance(pairs, str) and arguments.get("input_dir"):
            _, names = normalize_pairs(pairs, arguments["mother_prefix"], arguments["father_prefix"])
            paths = [Path(arguments["input_dir"]) / name for name in names]
        elif arguments.get("input_dir"):
            panel = Path(arguments["panel"]).resolve()
            paths = sorted((path for path in Path(arguments["input_dir"]).rglob("*")
                            if path.is_file() and path.suffix.lower() in {".txt", ".tsv"}
                            and path.resolve() != panel), key=lambda path: str(path).casefold())
        if not paths:
            return
        self.ui.message(f"Campioni nei risultati: {len(paths)}")
        native_ids = self.choice in {"3", "4"} and not isinstance(pairs, list)
        for number, path in enumerate(paths[:12], 1):
            identifier = Path(path).stem if native_ids else f"sample_{number:04d}"
            self.ui.message(f"  {Path(path).name}  [{identifier}]")
        if len(paths) > 12:
            self.ui.message(f"Altri {len(paths) - 12} campioni saranno elencati nel resoconto dell'esecuzione.")
        self.ui.message("Tabelle e grafici di presentazione conservano i nomi originali. Gli identificativi tecnici collegano le fasi e non rinominano i file di input; gli omonimi sono distinti con il loro identificativo.", kind="muted")

    def arguments(self) -> dict[str, Any]:
        v = self.values
        common = {"run_name": v["run_name"]}
        if self.choice == "f":
            if v["sex_table_layout"] == "2":
                return {**common, "dnp": v["dnp"], "y": v["y"]}
            return {**common, "autosomes": v["autosomes"], "x": v["x"], "y": v["y"]}
        if self.choice == "1":
            return {**common, "bams": v["bams"] if v["mode"] == "1" else None,
                    "bamlist": v["bamlist"] if v["mode"] == "2" else None,
                    "reference": v["reference"], "panel": v["panel"], "parallel": False}
        if self.choice == "2":
            bam_mode = v["mode"] == "1"
            return {**common, "bam": v["bam"] if bam_mode else None,
                    "pileup": None if bam_mode else v["pileup"],
                    "reference": v["reference"] if bam_mode else None, "panel": v["panel"]}
        if self.choice == "3":
            return {**common, "inputs": v["inputs"] if v["mode"] == "1" else None,
                    "input_dir": v["input_dir"] if v["mode"] == "2" else None, "panel": v["panel"]}
        return {**common, **{key: v[key] for key in (
            "input_dir", "pairs", "mother_prefix", "father_prefix", "popfreq", "err_const")},
            "panel": v["panel"] if v["cutoff_mode"] == "1" else None,
            "cutoffs": v["cutoffs"] if v["cutoff_mode"] == "2" else None,
            "cutoff_map": v["cutoff_map"] if v["cutoff_mode"] == "3" else None}
