# Il primo esperimento con NewPat

La demo guidata di NewPat esegue DNP e SNP su tre campioni simulati. Puoi provare l’intero percorso, dall’avvio alla lettura dei risultati, usando solo i file inclusi.

Se devi ancora installare NewPat, scegli il file per il tuo sistema nella [tabella dei download](../README.md#installers-by-platform). Su Mac, apri **menu Apple → Informazioni su questo Mac** e scegli il pacchetto Apple Silicon se vedi un chip della serie M, oppure il pacchetto Intel se vedi un processore Intel.

## Apri la demo

1. Avvia NewPat. Su Windows, se hai installato lo ZIP completo, apri il collegamento `NewPat.lnk` nella cartella `NewPat` creata dall’installazione. Con il setup EXE usa **NewPat** nel menu Start. Su macOS apri **NewPat** da Applicazioni, su Ubuntu dal menu delle applicazioni. Puoi scegliere l’italiano dalla bandiera nella barra superiore.
2. Apri **Ambiente e guida → Dati di esempio → Apri demo**. Se avevi già modificato una bozza, NewPat ti chiede conferma prima di sostituirla. Nel **Riepilogo** trovi `mother`, `father` e `child`, il riferimento sintetico e i pannelli DNP e SNP già selezionati. Puoi espandere **Risultati attesi della demo** prima di iniziare.
3. Premi **Avvia esperimento** e segui l’esecuzione in **Attività**. Quando compare **Completato**, apri **Esperimenti e risultati → Demo DNP e SNP → Risultati**.

### Verifica i conteggi

Apri la scheda **DNP**, scegli il campione e controlla le tre righe della tabella. Ripeti nella scheda **SNP**. I valori attesi valgono per **ciascun sito** di ciascuna scheda.

| Campione | Righe per scheda | Letture REF | Letture ALT | Altre letture | Totale per sito |
| --- | ---: | ---: | ---: | ---: | ---: |
| `mother` | 3 | 96 | 4 | 0 | 100 |
| `father` | 3 | 50 | 50 | 0 | 100 |
| `child` | 3 | 50 | 50 | 0 | 100 |

DNP e SNP assegnano un genotipo ai siti di ogni campione. Le stime di parentela provengono dalle analisi CPI, che selezioni separatamente. Nel glossario **Risultato non disponibile (`NA`)** indica che il programma non ha potuto determinare il valore. Uno zero nella colonna delle altre letture è invece un conteggio misurato.

## Quale cartella scegliere

| Cosa vuoi fare | Cosa selezionare |
| --- | --- |
| Eseguire la demo | Basta **Apri demo**. NewPat ha già il riferimento e gli altri file necessari. |
| Salvare i dati di prova per riutilizzarli | Scegli **Ambiente e guida → Salva dati di esempio**, poi una cartella scrivibile, per esempio Documenti. NewPat vi crea `synthetic-trio`. Se esiste già, scegli un’altra cartella. |
| Analizzare dati tuoi | In **Nuovo esperimento**, aggiungi i BAM o CRAM e scegli il FASTA usato per l’allineamento e il pannello per ciascun tipo di marcatore. Per i CRAM serve il riferimento locale usato nella codifica. NewPat crea indici privati per gli allineamenti. |
| Indicare l’installazione Windows ZIP a uno strumento di collaudo | Se viene richiesta la cartella con `current.json`, scegli la cartella `NewPat` che contiene quel file e `NewPat.lnk`. Per la distinta richiesta dei dati indica la cartella in cui hai conservato i campioni. |
| Ritrovare i risultati sul disco | Apri l’esperimento e scegli **Apri cartella esperimento**. Con lo ZIP Windows, per impostazione predefinita i risultati sono in `NewPat\runs`. |

Nella cartella `synthetic-trio`, il `README.md` spiega come provare anche **Contaminazione**, **CPI prenatale** e **CPI postnatale** e confrontare i risultati con quelli attesi. Per confrontare i tempi fra due computer usa i file della sottocartella `timing` e le ripetizioni indicate nel README. Gli stessi dati sono disponibili anche nello [ZIP di esempio](../examples/newpat-synthetic-trio.zip).

## Per gli esperimenti successivi

Queste indicazioni seguono la versione 1.0 in sviluppo. I pacchetti stabili nella tabella dei download sono quelli della 0.9.100. In **Nuovo esperimento** trovi **Indietro** e **Continua** in alto, accanto ai passaggi.

### Sesso fetale

Usa un solo campione di cfDNA materno e scegli separatamente SNP o DNP per gli autosomi (1–22), per X e per Y. La demo del trio contiene soltanto siti autosomici.

- **Da BAM o CRAM.** Seleziona **File BAM, CRAM o pileup**, aggiungi l’allineamento e il riferimento. In **Analisi → Sesso fetale** scegli il campione materno. Se hai attivato entrambi i tipi di marcatori, indica quale usare per gli autosomi. Per X e Y scegli due pannelli distinti con marcatori già verificati per la loro specificità.
- **Da conteggi esistenti.** Scegli **Tabelle di calling**, aggiungi ogni file una volta e usa lo stesso ID per le tabelle dello stesso campione. In **Analisi → Sesso fetale** scegli **Tre tabelle regionali SNP o DNP** e assegna ogni tabella alla sua regione. Puoi anche usare una tabella DNP che comprenda autosomi e X insieme alla tabella SNP di Y.

Controlla le tre scelte nel **Riepilogo**. Con DNP sugli autosomi e su X e SNP su Y, le soglie preliminari consentono gli esiti femminile, maschile o **Indeterminato**. Per le altre sette combinazioni vedrai **Non classificato**. Restano disponibili i conteggi, i rapporti calcolabili e le tre tabelle dei siti. I filtri dei siti rimangono modificabili, mentre le soglie di classificazione sono disattivate.

### Riutilizzare le tabelle ed escludere siti

1. Apri l’esperimento completato e scegli **Nuova analisi dalle tabelle di calling**. Seleziona l’analisi e assegna i campioni ai rispettivi ruoli.
2. In **Riepilogo → Scegli tabella e analisi**, seleziona i loci da escludere. Per un CPI verifica prima le famiglie coinvolte. **Applica a tutte le tabelle di questo CPI** esclude i siti da ogni tabella partecipante che li contiene, compreso il cfDNA materno per la frazione fetale.
3. Per Contaminazione e Sesso fetale usa **Applica selezione**. L’esclusione vale per la tabella e il calcolo scelti. Per il sesso fetale mantieni almeno un sito per ogni regione.
4. Controlla il riepilogo prima di avviare l’esperimento. Gli originali rimangono intatti. Puoi ricontrollare le esclusioni in **Parametri utilizzati**. Con **Ripeti** le tabelle ripartono da tutti i loci.

### Esportare e ripetere un esperimento

Per esportare i risultati, apri l’esperimento e scegli **Esporta report PDF**. Spunta le analisi da includere e controlla campione o famiglia, marcatori e pannello. Con **Report sintetico** ogni risultato ha una pagina propria. Con **Report dettagliato** ogni risultato inizia su una nuova pagina, con lo spazio necessario per grafici e tabelle. **Sintesi e dettagli** inserisce ogni sintesi subito prima dei relativi dettagli. Premi **Salva PDF** una volta. Con **Report sintetico** e un risultato per ciascuna delle tre analisi DNP, Contaminazione e CPI prenatale ottieni un unico PDF di tre pagine.

- **Riferimento.** Per BAM o CRAM allineati a un genoma umano puoi registrare il FASTA locale con **Aggiungi FASTA locale**. Il download facoltativo da UCSC richiede Internet al primo utilizzo e fornisce hg19 o hg38. Controlla che sequenze e nomi dei cromosomi corrispondano al riferimento dei tuoi allineamenti. Per visualizzare i CRAM ordinati per coordinate in IGV, NewPat prepara un proprio indice CRAI. [Scelta del riferimento](GUI.md#choose-a-reference-genome)
- **Stessi parametri su nuovi campioni.** In **Parametri → Salva come profilo**, assegna un nome alle impostazioni. In **Preferenze** puoi sceglierle come valori predefiniti per i nuovi esperimenti. Per riutilizzare anche i file di un esperimento usa **Ripeti**.
- **Più esperimenti.** Puoi avviare altri esperimenti mentre il primo è in corso. In **Attività** ogni esperimento ha il proprio stato. Uno può rimanere **In attesa** finché si liberano CPU e memoria. Più esperimenti contemporanei possono impiegare più tempo sullo stesso computer.
- **Esperimento interrotto.** Attendi che lo stato diventi **Interrotto**, poi scegli **Rimuovi dalla lista**. I file restano sul disco. Puoi riaprire la cartella con **Esperimenti e risultati → Apri risultati esistenti**.

[Guida completa al desktop](GUI.md) · [Installazione Windows](WINDOWS_INSTALLER.md) · [Installazione macOS](MACOS_INSTALLER.md) · [Installazione Ubuntu](LINUX_INSTALLER.md)
