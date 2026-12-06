"""Editable forms for automatic scientific plans, without executing analyses."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
from typing import Any

from newpat.adapters.panels import read_position_panel, read_snp_positions
from newpat.errors import ValidationError
from newpat.validation.files import FileIdentities, require_file, require_snp_pileup
from newpat.wizard_forms import (
    Back, Field, WorkflowForm, check_bamlist, check_popfreq, check_reference,
    navigation, unquote,
)


class DnpContaminationForm(WorkflowForm):
    """Review one automatic chain without duplicating scientific orchestration."""

    @property
    def title(self) -> str:
        return "Workflow automatico / DNPcall -> Contamination"

    def fields(self) -> list[Field]:
        fields = super().fields()
        panel_fields = [Field(
            "contamination_panel_mode", "Pannello per Contamination", "choice", "1",
            options=(("1", "Stesso pannello DNP", "Usa le coordinate del pannello gia' selezionato"),
                     ("2", "Pannello diverso", "Seleziona un altro insieme di coordinate DNP")),
        )]
        if self.values.get("contamination_panel_mode") == "2":
            panel_fields.append(Field(
                "contamination_panel", "Pannello di coordinate per Contamination", "file",
                check=read_position_panel,
            ))
        return fields[:-1] + panel_fields + self._snp_fields() + fields[-1:]

    def _snp_fields(self) -> list[Field]:
        fields = [Field(
            "include_snp", "Aggiungere SNPcall sugli allineamenti selezionati?", "choice", "1",
            options=(("1", "No", "Esegue solo le analisi DNP selezionate"),
                     ("2", "Si", "Analisi SNP indipendente per ciascun allineamento distinto")),
        )]
        if self.values.get("include_snp") == "2":
            fields.append(Field(
                "snp_panel", "Lista SNP (chr, pos, ref, alt)", "file",
                check=lambda path: read_snp_positions(path, for_bed=True),
            ))
        return fields

    def _describe_snp(self) -> None:
        if self.values.get("include_snp") == "2":
            self.ui.message(
                "SNPcall verra' eseguito anche su ciascun BAM distinto, con lo stesso FASTA "
                "e la lista SNP indicata. Produce risultati separati; questo preset "
                "usa i conteggi DNP nelle analisi successive. Per collegare i conteggi SNP scegliere il workflow completo W -> 5.", kind="muted",
            )

    def _guide(self, field: Field, default: str = "") -> None:
        if field.key == "snp_panel":
            snp = WorkflowForm("2", self.ui, self.layout, self.err_const)
            snp._guide(replace(field, key="panel"), default)
            self.ui.message(
                "Selezionare esplicitamente una lista SNP per la stessa assembly dei BAM. "
                "Il pannello DNP non viene riutilizzato come lista SNP.", kind="muted",
            )
            return
        if field.key == "include_snp":
            self.ui.message(
                "SNPcall puo' analizzare gli stessi BAM come attivita' indipendente. "
                "In questo preset le analisi successive usano DNP; W -> 5 permette anche le analisi sui conteggi SNP. "
                "Se si sceglie Si, occorre una lista SNP specifica; il FASTA resta quello gia' selezionato.",
                kind="muted",
            )
            self.ui.message("Invio conferma la selezione proposta. Le analisi aggiunte saranno comprese nello stesso riepilogo e nella stessa conferma.", kind="muted")
            self.ui.message(":indietro torna al campo precedente; :annulla torna al menu.", kind="muted")
            return
        if field.key not in {"contamination_panel_mode", "contamination_panel"}:
            super()._guide(field, default)
            return
        if field.key == "contamination_panel_mode":
            self.ui.message(
                "Contamination riceve automaticamente tutte le tabelle prodotte da DNPcall. "
                "Scegliere quali coordinate usare per questa seconda fase; non occorre selezionare i file intermedi.",
                kind="muted",
            )
            self.ui.message("Invio conferma il pannello proposto; scegliere 2 per indicarne uno diverso.", kind="muted")
        else:
            self.ui.message(
                "Scegliere le coordinate DNP per la stima della contaminazione: colonne chr, pos1, pos2, "
                "con o senza intestazione. E' accettato anche un pannello DNP a cinque colonne. "
                "Il pannello deve riferirsi alla stessa assembly e ai siti analizzati da DNPcall.",
                kind="muted",
            )
            self.ui.message(
                "Incollare un percorso completo o relativo alla cartella corrente, anche tra virgolette.",
                kind="muted",
            )
            self.ui.message(
                "Invio mantiene il valore proposto." if default else
                "Inserire il percorso richiesto e premere Invio; il campo non puo' essere lasciato vuoto.",
                kind="muted",
            )
        self.ui.message(":indietro torna al campo precedente; :annulla torna al menu.", kind="muted")

    def _selected(self, field: Field, answer: str) -> None:
        if field.key == "include_snp":
            self.ui.message(
                "Selezione: SNPcall non incluso."
                if answer == "1" else
                "Selezione: SNPcall incluso. Indicare ora la lista SNP da usare per tutti i BAM distinti.",
                kind="muted",
            )
            return
        if field.key != "contamination_panel_mode":
            super()._selected(field, answer)
            return
        self.ui.message(
            "Selezione: stesso pannello DNP. Contamination usera' le coordinate del pannello selezionato per DNPcall."
            if answer == "1" else
            "Selezione: pannello diverso. Indicare ora il file di coordinate per Contamination.",
            kind="muted",
        )

    def review(self, *, dry_run: bool = False, performance_diagnostics: bool = False) -> bool:
        self.ui.message(
            "Sequenza: 1. DNPcall su tutti i BAM selezionati; 2. Contamination sulle tabelle prodotte. "
            "Le due fasi sono automatiche e conservano risultati e stato separati.", kind="muted",
        )
        self.ui.message(
            "In caso di errore il workflow si arresta. Contamination parte solo dopo il completamento "
            "di DNPcall e la verifica delle sue tabelle; non sono richieste altre conferme fra le fasi.",
            kind="muted",
        )
        self._describe_snp()
        return super().review(dry_run=dry_run, performance_diagnostics=performance_diagnostics)

    def arguments(self) -> dict:
        return {
            **super().arguments(),
            "contamination_panel": self.values["contamination_panel"]
            if self.values["contamination_panel_mode"] == "2" else None,
            "snp_panel": self.values["snp_panel"] if self.values.get("include_snp") == "2" else None,
        }


class _PairSelection:
    """Check role consistency and duplicate pairs without comparing every BAM twice."""

    def __init__(self, pairs=()):
        self.ids = set()
        self._files = FileIdentities()
        self._roles = {}
        self._pairs = set()
        for pair in pairs:
            self.add(pair)

    def add(self, pair):
        identifier, mother, father = pair
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", identifier) is None:
            raise ValidationError("ID coppia: iniziare con una lettera e usare al massimo 64 lettere ASCII, numeri, '_' o '-'.")
        if identifier.casefold() in self.ids:
            raise ValidationError(f"ID coppia duplicato: {identifier}.")
        maternal = self._files.key(require_file(mother, "BAM cfDNA materno"))
        paternal = self._files.key(require_file(father, "BAM campione paterno"))
        if maternal == paternal or self._roles.get(maternal) == "father" or self._roles.get(paternal) == "mother":
            raise ValidationError(
                "Lo stesso BAM non puo' rappresentare sia cfDNA materno sia campione paterno. "
                "Usare :indietro per correggere il ruolo o il file."
            )
        if (maternal, paternal) in self._pairs:
            raise ValidationError("La stessa coppia di BAM e' gia' presente nell'elenco.")
        self.ids.add(identifier.casefold())
        self._roles[maternal] = "mother"
        self._roles[paternal] = "father"
        self._pairs.add((maternal, paternal))


class DnpCpiForm(DnpContaminationForm):
    """Collect explicit biological roles and retain them while editing a plan."""

    def __init__(self, ui, layout, err_const: float, *, include_contamination: bool,
                 defaults: dict | None = None, cpi_defaults: dict | None = None):
        super().__init__("1", ui, layout, err_const, defaults=defaults)
        self.include_contamination = include_contamination
        for key, value in (cpi_defaults or {}).items():
            if key in {"popfreq", "cutoff_mode", "cutoffs", "cutoff_map", "err_const"}:
                self.values[key] = value
            elif key == "panel":
                self.values["cpi_panel"] = value

    @property
    def title(self) -> str:
        return "Workflow automatico / " + (
            "DNPcall -> Contamination e CPI" if self.include_contamination else "DNPcall -> CPI"
        )

    def fields(self) -> list[Field]:
        # Selection is represented by explicit pairs, rather than a filename
        # convention or a second independent list of BAM files.
        dnp_fields = {field.key: field for field in WorkflowForm.fields(self)}
        result = [Field("pairs", "Coppie cfDNA materno / campione paterno", "pairs")]
        result += [dnp_fields[key] for key in ("reference", "panel")]
        if self.include_contamination:
            result.extend(field for field in super().fields()
                          if field.key in {"contamination_panel_mode", "contamination_panel"})
        result += [Field("popfreq", "Frequenze di popolazione", "file", check=check_popfreq),
                   Field("cutoff_mode", "Selezione dei siti CPI", "choice", "0", options=(
                       ("0", "Tutti i siti", "Modalita' ALL"),
                       ("1", "Pannello singolo", "Coordinate DNP"),
                       ("2", "Etichette e file", "Uno o piu' cutoff"),
                       ("3", "Mappa nativa", "etichetta=file,etichetta2=file2")))]
        mode = self.values.get("cutoff_mode", "0")
        if mode == "1":
            result.append(Field("cpi_panel", "Pannello di coordinate CPI", "file", check=read_position_panel))
        elif mode == "2":
            result.append(Field("cutoffs", "Cutoff con etichetta", "cutoffs"))
        elif mode == "3":
            result.append(Field("cutoff_map", "Mappa cutoff (etichetta=file,etichetta2=file2)"))
        result += [Field("err_const", "Costante di errore (vuoto = parametri scientifici)", "number", required=False)]
        result += self._snp_fields() + [dnp_fields["run_name"]]
        return result

    def _cpi_form(self) -> WorkflowForm:
        form = WorkflowForm("4", self.ui, self.layout, self.err_const)
        form.values = self.values
        return form

    def _guide(self, field: Field, default: str = "") -> None:
        if field.key in {"popfreq", "cutoff_mode", "cpi_panel", "cutoffs", "cutoff_file", "cutoff_map", "err_const"}:
            self._cpi_form()._guide(replace(field, key="panel") if field.key == "cpi_panel" else field, default)
        else:
            super()._guide(field, default)

    def _selected(self, field: Field, answer: str) -> None:
        if field.key == "cutoff_mode":
            self._cpi_form()._selected(field, answer)
        else:
            super()._selected(field, answer)

    @staticmethod
    def format_value(value: Any) -> str:
        if isinstance(value, list) and value and isinstance(value[0], tuple) and len(value[0]) == 3:
            return "\n".join(DnpCpiForm.format_value(pair) for pair in value)
        if isinstance(value, tuple) and len(value) == 3:
            return f"Coppia {value[0]}\n  cfDNA materno: {value[1]}\n  Campione paterno: {value[2]}"
        return WorkflowForm.format_value(value)

    def _pair_entry(self, other_ids: set, validate, existing: tuple | None = None) -> tuple | None:
        values = list(existing or ("", None, None))
        index = 0
        while index < 3:
            label = ("ID coppia", "BAM cfDNA materno", "BAM campione paterno")[index]
            if index == 0:
                self.ui.message(
                    "ID coppia e' un'etichetta scelta dall'utente, per esempio Coppia01, per riconoscere nei risultati l'associazione fra cfDNA materno e campione paterno. "
                    "Non e' un parametro scientifico o un barcode e non deve coincidere con i nomi dei file.",
                    kind="muted",
                )
                self.ui.message(
                    "Usare un ID distinto per ogni coppia: iniziare con una lettera; sono ammessi lettere ASCII, numeri, '_' e '-' (massimo 64 caratteri).",
                    kind="muted",
                )
                if other_ids and existing is None:
                    self.ui.message("Invio senza ID conclude l'elenco delle coppie.", kind="muted")
            else:
                self.ui.message(
                    "Selezionare il BAM del cfDNA materno (campione di plasma). Il ruolo non viene dedotto dal nome del file."
                    if index == 1 else
                    "Selezionare il BAM del campione paterno per questa coppia. Il ruolo non viene dedotto dal nome del file.",
                    kind="muted",
                )
                self.ui.message("Incollare il percorso completo o relativo, anche tra virgolette. Lo stesso BAM puo' essere riutilizzato in piu' coppie nello stesso ruolo.", kind="muted")
                self._path_guide()
            self.ui.message(":indietro torna al campo precedente della coppia; :annulla torna al menu.", kind="muted")
            default = str(values[index]) if values[index] is not None else ""
            try:
                answer = navigation(self.ui.prompt(label, default=default, path=index > 0))
                if not answer:
                    answer = default
                if not answer:
                    if index == 0 and other_ids and existing is None:
                        return None
                    self.ui.message("Inserire il valore richiesto oppure usare :indietro o :annulla.", kind="muted")
                    continue
                if index == 0:
                    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", answer) is None:
                        raise ValidationError("ID coppia non valido: iniziare con una lettera e usare al massimo 64 lettere ASCII, numeri, '_' o '-'.")
                    if answer.casefold() in other_ids:
                        raise ValidationError(f"ID coppia duplicato: {answer}.")
                    values[index] = answer
                else:
                    candidate = require_file(Path(unquote(answer)), label)
                    if index == 2:
                        validate((values[0], values[1], candidate))
                    values[index] = candidate
                index += 1
            except Back:
                if index == 0:
                    raise
                index -= 1
            except (ValidationError, OSError, ValueError) as exc:
                self.ui.message(str(exc), kind="error")
        return tuple(values)

    def _pairs(self) -> list:
        current = list(self.values.get("pairs", []))
        self.ui.message(
            "Per ogni coppia indicare esplicitamente ID, BAM cfDNA materno e BAM del campione paterno. "
            "I BAM condivisi vengono elaborati una sola volta; le associazioni rimangono distinte.", kind="muted",
        )
        self.ui.message(
            "Sono necessari due campioni con ruolo noto: cfDNA materno (plasma) e campione paterno. "
            "Un solo BAM non basta per questo workflow e non puo' essere assegnato a entrambi i ruoli.", kind="muted",
        )
        self.ui.message("Nomi e prefissi dei file CPI sono preparati automaticamente da NewPat; non occorre rinominare i BAM.", kind="muted")
        # Rebuild after edits and before accepting the list. An input may be
        # replaced while this interactive form is open.
        selection = None

        def validate_append(pair):
            nonlocal selection
            if selection is not None:
                try:
                    selection.add(pair)
                    return
                except (ValidationError, OSError):
                    # An apparent conflict may refer to a file that has since changed.
                    selection = None
            selection = _PairSelection([*current, pair])

        manage = bool(current)
        while True:
            if manage:
                self.ui.message(self.format_value(current))
                action = navigation(self.ui.menu("Coppie inserite", [
                    ("1", "Mantieni e continua", "Conserva ID, file e ruoli"),
                    ("2", "Modifica una coppia", "ID, cfDNA materno e campione paterno"),
                    ("3", "Aggiungi coppie", "Riutilizzo dei campioni nello stesso ruolo consentito"),
                    ("4", "Rimuovi una coppia", "Richiesta almeno una coppia"),
                    ("0", "Indietro", "Torna al campo precedente"),
                ], default="1"))
                if action == "0":
                    raise Back
                if action == "1":
                    try:
                        _PairSelection(current)
                        return current
                    except (ValidationError, OSError, ValueError) as exc:
                        self.ui.message(str(exc), kind="error")
                        continue
                if action in {"2", "4"}:
                    selected = navigation(self.ui.menu("Selezionare una coppia", [
                        (str(number), pair[0], "cfDNA materno / campione paterno")
                        for number, pair in enumerate(current, 1)
                    ] + [("0", "Torna all'elenco", "")], default="0"))
                    if selected == "0":
                        continue
                    numbers = {str(number): number - 1 for number in range(1, len(current) + 1)}
                    if selected not in numbers:
                        self.ui.message("Selezionare una coppia dell'elenco.", kind="muted")
                        continue
                    index = numbers[selected]
                    selection = None
                    if action == "4":
                        if len(current) == 1:
                            self.ui.message("Mantenere almeno una coppia; modificarla oppure annullare il workflow.", kind="muted")
                            continue
                        current.pop(index)
                    else:
                        try:
                            others = current[:index] + current[index + 1:]
                            current[index] = self._pair_entry(
                                {pair[0].casefold() for pair in others},
                                lambda pair: _PairSelection([*others, pair]), current[index],
                            )
                        except Back:
                            self.ui.message("Modifica annullata: la coppia conserva i file e i ruoli precedenti.", kind="muted")
                    self.values["pairs"] = list(current)
                    continue
                if action != "3":
                    self.ui.message("Scegliere una delle opzioni indicate.", kind="muted")
                    continue
            try:
                ids = selection.ids if selection is not None else {pair[0].casefold() for pair in current}
                pair = self._pair_entry(ids, validate_append)
            except Back:
                if not current:
                    raise
                self.ui.message("Coppia non aggiunta: le coppie gia' inserite sono conservate.", kind="muted")
                manage = True
                continue
            if pair is None:
                try:
                    _PairSelection(current)
                except (ValidationError, OSError, ValueError) as exc:
                    self.ui.message(str(exc), kind="error")
                    selection = None
                    manage = True
                    continue
                return current
            current.append(pair)
            self.values["pairs"] = list(current)
            self.ui.message(f"Aggiunta: {self.format_value(pair)}", kind="success")
            manage = False

    def _read(self, field: Field) -> Any:
        return self._pairs() if field.kind == "pairs" else super()._read(field)

    def review(self, *, dry_run: bool = False, performance_diagnostics: bool = False) -> bool:
        self.ui.message(
            "Sequenza: DNPcall sui BAM distinti, poi Contamination e CPI sulle rispettive tabelle DNPcall."
            if self.include_contamination else
            "Sequenza: DNPcall sui BAM distinti, poi CPI sulle tabelle cfDNA materno e paterno associate a ciascuna coppia.",
            kind="muted",
        )
        if self.include_contamination:
            self.ui.message("Contamination non filtra o modifica gli input CPI. Le fasi vengono eseguite in sequenza; un errore arresta il workflow.", kind="muted")
        self.ui.message("Controllare esplicitamente ID, file e ruoli di tutte le coppie. Una sola conferma avvia l'intero workflow; risultati e stato di ogni fase rimangono separati.", kind="muted")
        self.ui.message("NewPat assegna automaticamente i nomi e i prefissi dei file CPI mantenendo le associazioni mostrate.", kind="muted")
        self._describe_snp()
        return WorkflowForm.review(self, dry_run=dry_run, performance_diagnostics=performance_diagnostics)

    def arguments(self) -> dict:
        values = self.values
        mode = values["cutoff_mode"]
        return {
            "pairs": list(values["pairs"]), "reference": values["reference"], "panel": values["panel"],
            "parallel": False, "popfreq": values["popfreq"],
            "err_const": values["err_const"], "cpi_panel": values["cpi_panel"] if mode == "1" else None,
            "cutoffs": values["cutoffs"] if mode == "2" else None,
            "cutoff_map": values["cutoff_map"] if mode == "3" else None,
            "include_contamination": self.include_contamination,
            "snp_panel": values["snp_panel"] if values.get("include_snp") == "2" else None,
            "contamination_panel": values["contamination_panel"]
            if self.include_contamination and values["contamination_panel_mode"] == "2" else None,
            "run_name": values["run_name"],
        }


class SnpBatchForm(WorkflowForm):
    """Review independent per-sample SNP analyses as a single execution plan."""

    def __init__(self, ui, layout, err_const: float, *, defaults: dict | None = None):
        super().__init__("2", ui, layout, err_const, defaults=defaults)

    @property
    def title(self) -> str:
        return "Workflow automatico / SNPcall su piu' campioni"

    def fields(self) -> list[Field]:
        mode = self.values.get("mode", "1")
        fields = [Field("mode", "Input SNPcall", "choice", "1", options=(
            ("1", "Uno o piu' file BAM o CRAM", "Un percorso per riga; preparazione automatica dei pileup"),
            ("2", "Uno o piu' pileup esistenti", "Con QNAME nella settima colonna; senza FASTA"),
            ("3", "File bamlist", "Percorsi relativi alla cartella della lista"),
        ))]
        if mode == "2":
            fields.append(Field("pileups", "Pileup SNP", "files", check=require_snp_pileup))
        else:
            fields.append(Field("bamlist", "File bamlist", "file", check=check_bamlist)
                          if mode == "3" else Field("bams", "BAM o CRAM", "files"))
            fields.append(Field("reference", "File FASTA di riferimento",
                                "file", check=check_reference))
        fields += [Field("panel", "Lista SNP (chr, pos, ref, alt)", "file",
                         check=lambda path: read_snp_positions(path, for_bed=mode != "2")),
                   Field("run_name", "Nome nuova esecuzione (vuoto = automatico)", "run", required=False)]
        return fields

    def _guide(self, field: Field, default: str = "") -> None:
        if field.key == "pileups":
            super()._guide(replace(field, key="pileup"), default)
            self.ui.message("Inserire un pileup per campione, un percorso alla volta. Dopo almeno un file, Invio conclude l'elenco.", kind="muted")
            return
        if field.key == "mode":
            self.ui.message(
                "Scegliere piu' BAM con un FASTA comune, una bamlist oppure pileup gia' disponibili. "
                "Ogni campione viene analizzato separatamente con la stessa lista SNP; "
                "non vengono uniti conteggi di campioni diversi.", kind="muted",
            )
            self.ui.message("Invio conferma la selezione proposta. :indietro torna al campo precedente; :annulla torna al menu.", kind="muted")
            return
        super()._guide(field, default)

    def _selected(self, field: Field, answer: str) -> None:
        if field.key != "mode":
            super()._selected(field, answer)
            return
        previous = self.values.get("mode", "1")
        if (previous == "2") != (answer == "2") and self.values.get("panel"):
            try:
                read_snp_positions(self.values["panel"], for_bed=answer != "2")
            except (ValidationError, OSError, ValueError):
                self.values.pop("panel")
                self.ui.message("La lista SNP precedente non e' compatibile con la nuova modalita': selezionarla nuovamente.", kind="muted")
        message = {
            "1": "Inserire i BAM uno alla volta; saranno richiesti FASTA indicizzato e lista SNP.",
            "2": "Inserire i pileup con QNAME uno alla volta. Il FASTA e i BAM delle altre modalita' non vengono usati.",
            "3": "Scegliere la bamlist; saranno richiesti FASTA indicizzato e lista SNP.",
        }[answer]
        self.ui.message(f"Selezione: {message}", kind="muted")

    def review(self, *, dry_run: bool = False, performance_diagnostics: bool = False) -> bool:
        self.ui.message(
            "Il workflow esegue SNPcall 2.0 per ciascun campione, rispettando la modalita' seriale o il limite di parallelismo scelto. "
            "I risultati individuali sono affiancati da una tabella dei genotipi e grafici di confronto. Input, risultati e log restano identificati per campione. "
            "Un errore o un'interruzione arresta anche le analisi non ancora avviate.", kind="muted",
        )
        return super().review(dry_run=dry_run, performance_diagnostics=performance_diagnostics)

    def arguments(self) -> dict:
        values = self.values
        mode = values["mode"]
        return {
            "bams": values["bams"] if mode == "1" else None,
            "bamlist": values["bamlist"] if mode == "3" else None,
            "pileups": values["pileups"] if mode == "2" else None,
            "reference": values["reference"] if mode != "2" else None,
            "panel": values["panel"], "run_name": values["run_name"],
        }


