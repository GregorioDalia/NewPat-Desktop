# Il primo esperimento con NewPat

La demo guidata di NewPat esegue DNP e SNP su tre campioni simulati. Puoi provare l’intero percorso, dall’avvio alla lettura dei risultati, usando solo i file inclusi.

Se devi ancora installare NewPat, scegli il file per il tuo sistema nella [tabella dei download](../README.md#installers-by-platform). Su Mac, apri **menu Apple → Informazioni su questo Mac** e scegli il pacchetto Apple Silicon se vedi un chip della serie M, oppure il pacchetto Intel se vedi un processore Intel.

La demo e i conteggi qui sotto valgono sia per la [0.9.100 pubblicata](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/QUICKSTART_IT.md) sia per la [candidata 1.0.0](RELEASE_1.0.0.md). Per le prove successive usa i file salvati dalla versione con cui stai lavorando. Due build di sviluppo possono mostrare lo stesso numero di versione. Per distinguerle puoi [verificare il commit installato](DISTRIBUTION.md#identify-an-installed-build).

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
| Analizzare dati tuoi | In **Nuovo esperimento**, aggiungi i BAM e scegli il FASTA usato per l’allineamento e il pannello per ciascun tipo di marcatore. Con la 0.9.100 conserva anche gli indici dei BAM. Per i CRAM e gli indici nella 1.0 vedi la sezione successiva. |
| Indicare l’installazione Windows ZIP a uno strumento di collaudo | Se viene richiesta la cartella con `current.json`, scegli la cartella `NewPat` che contiene quel file e `NewPat.lnk`. Per la distinta richiesta dei dati indica la cartella in cui hai conservato i campioni. |
| Ritrovare i risultati sul disco | Apri l’esperimento e scegli **Apri cartella esperimento**. Con lo ZIP Windows, per impostazione predefinita i risultati sono in `NewPat\runs`. |

Nella cartella `synthetic-trio`, il `README.md` spiega come provare anche **Contaminazione**, **CPI prenatale** e **CPI postnatale** e confrontare i risultati con quelli attesi. Per confrontare i tempi fra due computer usa i file della sottocartella `timing` e le ripetizioni indicate nel README.

La 0.9.100 include `synthetic-trio-v1`. Nello [ZIP di esempio della 1.0](../examples/newpat-synthetic-trio.zip) trovi `synthetic-trio-v2`. I tre siti della nuova demo si trovano sul cromosoma sintetico `chr1`, così rientrano nell’analisi autosomica del CPI. Estrai i due esempi in cartelle distinte. Per ogni prova usa insieme riferimento, allineamenti, pannelli, frequenze e tabelle della stessa cartella.

## Provare Contaminazione e CPI

Per questa prova usa le tabelle di `synthetic-trio-v2` nella **candidata 1.0.0**. Puoi controllare i risultati delle tre analisi senza ripetere il calling. Parti dai DNP.

1. In **Nuovo esperimento → File di input → Tabelle di calling**, scegli **Tabella DNP**. Carica i tre file in `counts/dnp` e verifica che gli identificativi siano `mother`, `father` e `child`.
2. In **Analisi**, attiva **Contaminazione**, **CPI prenatale** e **CPI postnatale**. Per la coppia `pair1` assegna `mother` al cfDNA materno e `father` al padre. Per il trio `trio1` assegna `mother`, `father` e `child` rispettivamente a madre, padre e figlio.
3. Usa `frequencies/dnp.tsv` per le frequenze di popolazione. In **Pannelli aggiuntivi e selezione dei siti**, scegli `panels/dnp-full.tsv` per la contaminazione. Per il CPI prenatale aggiungi due selezioni, `Full` con `panels/dnp-full.tsv` e `First` con `panels/dnp-first.tsv`. Lascia vuoto il pannello postnatale facoltativo.
4. Verifica di usare i parametri iniziali, senza esclusioni manuali. Avvia l’esperimento e confronta i risultati con la tabella.

| Analisi | Risultato atteso |
| --- | --- |
| Contaminazione | Per `mother`, 3 siti informativi e media del 4%. Per `father` e `child`, nessun sito informativo e media non disponibile. |
| CPI prenatale | Frazione fetale mediana dell’8% per entrambe le selezioni. Il log₁₀(CPI) arrotondato è 0,903 per `Full` (3 siti) e 0,301 per `First` (1 sito). |
| CPI postnatale | I 3 siti contribuiscono con un indice di 2 ciascuno. Il CPI è 8 e il log₁₀(CPI) è circa 0,903090. |

Con le soglie iniziali, i tre valori di log₁₀(CPI) ricadono nell’intervallo inconclusivo. Il sito di `First` è già compreso in `Full`. Confronta le selezioni separatamente. Per ripetere la prova con gli SNP, scegli **Tabella SNP** e sostituisci `dnp` con `snp` nei percorsi. I valori attesi restano gli stessi.

## Per gli esperimenti successivi

Le indicazioni da qui in avanti riguardano la **candidata 1.0.0**. In **Nuovo esperimento** trovi **Indietro** e **Continua** in alto, accanto ai passaggi.

### Scegliere allineamenti e riferimento

Per tornare a un esperimento che hai già modificato, scegli **Panoramica → Riprendi bozza** nella stessa finestra. Ritrovi il passaggio in cui ti eri fermato. Se chiudi la finestra, perdi la bozza.

Se cambiando la sorgente in **File di input** rischi di perdere campioni o impostazioni, NewPat chiede conferma. Scegli **Annulla** per conservare la bozza. Per usare insieme allineamenti e tabelle scegli la modalità mista. Se selezioni il tipo di file pileup, il piano cambia solo quando aggiungi effettivamente un nuovo file.

Puoi combinare BAM e CRAM nello stesso esperimento. Per i CRAM scegli il FASTA locale usato per la codifica. Nel desktop puoi scegliere anche un FASTA compresso con gzip o uno ZIP con un solo FASTA. Per i dati della demo usa sempre il riferimento incluso.

Nella candidata 1.0, in **Campioni → Indici dei BAM** scegli come gestire ogni BAM. Il FAI riguarda il FASTA. Anche l’indice interno del pileup è separato.

- **Crea un nuovo indice (consigliato)** è la scelta iniziale. NewPat indicizza il BAM originale per questo esperimento. DNPcall e SNPcall condividono l’indice. Puoi procedere senza BAI e lasciare intatti gli eventuali indici già presenti.
- **Salva una copia dell’indice generato** è facoltativo. Scegli una cartella scrivibile fuori dall’archivio, anche quella del BAM se il nome è libero. Per esempio, da `campione.bam` otterrai una sola copia `campione.bam.bai` oppure `campione.bam.csi`. Controlla nei risultati il percorso o l’eventuale errore di salvataggio. La copia resta disponibile dopo la pulizia. Ricrea l’indice se il BAM cambia. Negli esperimenti successivi il salvataggio va richiesto di nuovo.
- **Usa il mio .bai (avanzato)** richiede di selezionare un BAI per quel BAM e confermare l’associazione a ogni avvio, anche se ripeti un esperimento. Un vecchio indice può nascondere parte o tutte le letture di una regione. NewPat controlla l’intero BAM senza ricostruire l’indice. Il controllo richiede tempo, può rifiutare varianti del formato e non certifica la provenienza del file. Se fallisce, scegli un altro BAI o torna alla creazione di un nuovo indice.

In **IGV** la scelta è indipendente. Per usare un BAI attiva l’opzione avanzata sulla traccia BAM e indica il file. NewPat lo verifica prima di mostrare le letture, anche fuori dal pannello di analisi.

Le liste DNP e SNP in GRCh37 (hg19) richiedono un FASTA GRCh37, quelle in GRCh38 (hg38) un FASTA GRCh38. Per entrambi puoi registrare il file locale o scegliere **Scarica da UCSC**. Per BAM o CRAM verifica anche che sia la stessa versione usata per l’allineamento.

Se carichi liste tue, imposta **Assembly dichiarato per le liste personalizzate**. NewPat segnala eventuali conflitti con il FASTA, le indicazioni univoche nel nome del file o le coordinate di un’intera lista predefinita. Con **Altro o non specificato** verifica l’assembly alla fonte. I singoli siti non bastano per riconoscerlo. Per analizzare solo tabelle di conteggi puoi proseguire senza FASTA. Il campo vale anche per le frequenze personalizzate. Se riusi conteggi con un assembly già stabilito dal calling, scegli file compatibili con quel riferimento.

Per un nuovo CPI da BAM o CRAM scegli un pannello con soli autosomi da 1 a 22. Per il sesso fetale i pannelli X e Y si indicano separatamente.

Se passi dalle tabelle agli input misti e torni alle tabelle, i pannelli compatibili del CPI prenatale conservano nomi e ordine. Prima di avviare l’analisi, controlla nel **Riepilogo** i file indicati per ciascuna famiglia e marcatore.

### Scegliere i pannelli predefiniti

In **Pannelli predefiniti** puoi usare senza connessione i file per GRCh37 e GRCh38. Se hai scelto un riferimento per nome, NewPat ne usa l’assembly. Con un FASTA personalizzato, un pileup o tabelle importate, indica l’assembly dei dati. Scegli separatamente per DNP e SNP il **Cutoff autosomico**. I valori 0.3, 0.5 e 0.8 selezionano rispettivamente 798, 759 e 602 loci. I pannelli X e Y restano invariati al cambio di cutoff.

Per entrambi i CPI, nella tabella delle frequenze puoi omettere le due colonne alleliche oppure fornire una sola colonna `REF` e una `ALT`. Sono ammesse maiuscole e minuscole nelle due intestazioni e nelle basi. Agli stessi loci, gli alleli devono concordare nello stesso ordine con i conteggi e con i pannelli che riportano le basi. In caso di discordanza verifica la fonte. NewPat non scambia automaticamente i pesi. Se la tabella riporta solo le coordinate e i valori `Ref_f.pop` e `Alt_f.pop`, controlla tu l'ordine degli alleli alla fonte prima dell'analisi.

Per il CPI, NewPat associa le frequenze al pannello selezionato. In **Analisi** o **Riepilogo** scegli **Verifica le frequenze DNP**. Il controllo funziona anche con le tue tabelle. Le righe rosse mostrano ogni somma diversa da 1, il motivo e lo scarto con segno (`REF + ALT − 1`). Usa **Somma superiore a 1** per verificare prima le eccedenze.

Per i cutoff 0,3, 0,5 e 0,8 di ciascun assembly trovi rispettivamente 58, 54 e 46 somme diverse da 1, comprese le differenze minime dovute alla precisione decimale. Le somme superiori a 1 sono 14, 14 e 8. Il filtro **Scarto assoluto > 0,000001** restringe l’elenco rispettivamente a 45, 41 e 38 siti. In **Analisi** scegli una tabella alternativa o conferma di voler usare i valori originali senza correzioni. Ripeti la conferma se cambi tabella predefinita o apri una nuova bozza.

Il conteggio iniziale riguarda l’intera tabella. Per ogni nuovo CPI DNP, il PDF sintetico segnala quanti siti con somma diversa da 1 hanno contribuito al calcolo. Nel PDF dettagliato trovi anche le coordinate e lo scarto con segno. Nel prenatale distingui i siti che contribuiscono alla mediana da quelli che entrano solo in altri punti della curva. Un sito escluso può avere effetto su un’altra famiglia che lo ha mantenuto. Gli esperimenti precedenti senza questo dettaglio conservano le informazioni originali.

Il filtro sulle letture Other è indipendente dalla verifica delle frequenze. Nei due CPI, con le impostazioni iniziali, il 10% esatto è ammesso. Puoi cambiare il limite nei parametri.

Puoi sostituire i singoli file. Se cambi il pannello di calling con uno tuo, scegli anche le frequenze corrispondenti. I file personalizzati restano selezionati quando cambi assembly o cutoff. Verificane la compatibilità oppure scegli **Usa il file predefinito** per ripristinare il singolo file. Nelle tabelle delle frequenze separa le colonne con tabulazioni. Puoi racchiudere i campi tra virgolette doppie. Ad esempio, `"chr2"` e `chr2` indicano lo stesso cromosoma.

Se riusi conteggi importati, verifica in **Riepilogo** quale pannello verrà applicato al CPI. Se la lista precedente suggerisce un assembly diverso, controlla il riferimento con cui sono stati prodotti i conteggi. Il nome della lista da solo non basta per determinarlo.

### Contaminazione da tabelle e interpretazione del CPI

Per **Contaminazione**, scegli il pannello dei siti e controlla che ogni tabella riporti le coordinate, gli alleli `REF` e `ALT` e i conteggi `N_REF`, `N_ALT` e `N_Other`. Se manca una colonna, NewPat indica il file e la colonna da recuperare. Usa la tabella completa prodotta dal programma di calling. Il pannello serve a selezionare i siti. Nel **Riepilogo**, verifica il piano e controlla i campioni indicati sotto ciascun passaggio di Contaminazione. Da sola, l’analisi considera tutti i campioni selezionati per quel marcatore. Con il CPI prenatale considera i presunti padri, con il postnatale i membri dei trii. Un campione condiviso viene considerato una sola volta per marcatore.

Per il **CPI prenatale** e il **CPI postnatale**, l’intervallo inconclusivo del log₁₀(CPI) comprende per impostazione predefinita entrambi gli estremi, −4 e +4. In **Parametri** puoi attivare separatamente **Esclusione sul limite inferiore** e **Attribuzione sul limite superiore**. La prima opzione vale se il valore coincide con un limite inferiore negativo, la seconda se coincide con un limite superiore positivo. Con la sola prima opzione e i limiti predefiniti, −4 dà esclusione e +4 resta inconclusivo. Il CPI calcolato rimane invariato. NewPat confronta il valore e i limiti prima dell’arrotondamento per la visualizzazione. Due numeri che sullo schermo sembrano uguali possono quindi trovarsi da parti diverse del limite. Nel piano verificato trovi anche la soglia superiore del log₁₀(CPI) per il passaggio prenatale.

Nei nuovi calcoli postnatali, se il prodotto dei contributi è esattamente 10.000, si applica la regola per +4 anche se la somma dei logaritmi in R cade appena sopra o sotto +4. Lo stesso vale per 0,0001 e −4. Il programma verifica i contributi dei siti ammessi usando le frequenze decimali originali. Un numero vicino alla soglia conserva il proprio lato del limite anche quando appare uguale alla soglia sullo schermo. Per applicare la verifica a un risultato storico occorre ripetere il calcolo.

### Esplorare e condividere il grafico del CPI prenatale

La tabella **HOM** mostra i siti in cui si presume che il feto sia omozigote. Può essere vuota anche quando il grafico usa siti **HET**. Scegli **Apri siti HET** per consultarli nella coppia e nel pannello selezionati. Se NewPat non identifica un unico file corrispondente, consulta **Grafici e file originali**.

Nei risultati del **CPI prenatale**, scegli la coppia e il pannello. Quando sono disponibili entrambi i conteggi, NewPat apre la **Vista combinata** con tre curve sovrapposte. Il nero indica il log₁₀(CPI), il verde i siti concordanti e l’arancione quelli discordanti. La verticale rossa tratteggiata indica la mediana arrotondata delle letture fetali nei siti HET idonei. È un conteggio distinto dalla percentuale di frazione fetale. La linea compare se la soglia è registrata e corrisponde a una riga della curva verificata. Per raggiungerla nei grafici con più pagine, usa **Vai alla mediana**.

Con **Esporta grafico HTML** salva fuori dall’archivio un file interattivo con tutte le pagine della curva. Aprilo anche senza connessione in un browser con JavaScript attivo. Condividilo solo con persone autorizzate a consultare i risultati.

Il grafico interattivo e l’esportazione HTML sono riservati al CPI prenatale. Il **CPI postnatale** produce un unico indice per trio. Le eventuali tabelle delle soglie degli esperimenti postnatali storici restano accessibili in **File originali**.

Per il CPI postnatale, il PDF sintetico riporta il log₁₀(CPI) finale e l’esito per trio. Nel PDF dettagliato trovi anche il contributo di ciascun locus. Se superi 20.000 righe o 16 MiB di tabelle postnatali in un’esportazione, scegli meno trii oppure consulta direttamente le tabelle originali.

### Sesso fetale

Usa un solo campione di cfDNA materno. Per autosomi (1–22), X e Y sono disponibili due combinazioni, DNP/DNP/SNP e SNP/SNP/SNP. X segue il tipo di marcatore autosomico e Y richiede SNP. La demo del trio contiene soltanto siti autosomici.

- **Da BAM o CRAM.** Seleziona **File BAM, CRAM o pileup**, aggiungi l’allineamento e il riferimento. In **Analisi → Sesso fetale** scegli il campione materno. Se hai attivato entrambi i tipi di marcatori, indica quale usare per gli autosomi. Per X e Y scegli due pannelli distinti con marcatori già verificati per la loro specificità.
- **Da conteggi esistenti.** Scegli **Tabelle di calling**, aggiungi ogni file una volta e usa lo stesso ID per le tabelle dello stesso campione. In **Analisi → Sesso fetale** scegli **Tre tabelle regionali** e assegna prima gli autosomi, poi X e Y. Puoi anche usare una tabella DNP che comprenda autosomi e X insieme alla tabella SNP di Y.

In **Parametri** puoi modificare i minimi di siti dopo i filtri e le esclusioni manuali. I valori iniziali sono 30 siti informativi sugli autosomi, 10 informativi su X e 10 inclusi su Y. Su Y contano anche i siti a copertura zero se sono stati mantenuti. Le due combinazioni usano le stesse cinque soglie dei rapporti.

La frazione fetale autosomica minima è **0,5% per DNP** e **2% per SNP**. Puoi cambiare le due soglie separatamente. Per ogni sito autosomico informativo rimasto, NewPat calcola `200 × letture non materne / (N_REF + N_ALT)` e confronta la mediana delle percentuali con la soglia del marcatore. Un valore uguale alla soglia soddisfa il requisito. La media delle letture non materne per sito (`MFF_A`) rimane il denominatore dei rapporti A e B.

Se la percentuale non è calcolabile o un minimo non è raggiunto, nel riepilogo e nel PDF trovi **Non valutabile** con le motivazioni. Se tutti i requisiti sono soddisfatti, l’esito dipende dai rapporti A, B e C. Con rapporti mancanti o discordanti l’esito è **Indeterminato**. Le soglie della stima del sesso non modificano il CPI prenatale.

Per confrontare i rapporti con le soglie, NewPat usa i totali delle letture e il numero di siti del riepilogo verificato. Per esempio, un rapporto esattamente pari a 1/10 soddisfa il limite massimo di 0,1. Il simbolo ≈ indica un valore approssimato. Se l’arrotondamento può cambiare il confronto con una soglia, nel riepilogo e nel PDF trovi la frazione esatta e il confronto. Se, superati i minimi, la stima differisce dalla classificazione DNP dello script R, il riepilogo e i due referti indicano anche l’esito originale. I file prodotti da R restano invariati.

**Come leggere i due esempi materni.** Nei [file di riferimento](../tests/fixtures/fetal_sex/README.md), il motore R riporta `F` per `Female_fetus` e `M` per `Male_fetus`. Avviando nuove analisi nella 1.0 con i parametri iniziali, il desktop e il PDF riportano **Non valutabile** per entrambi. La frazione fetale autosomica del 4% supera il minimo DNP, ma restano solo 16 siti informativi sugli autosomi e rispettivamente 6 e 4 su X. I minimi richiesti sono 30 e 10. I file originali conservano i risultati del motore.

### Riutilizzare le tabelle ed escludere siti

Se stai impostando un esperimento con calling e analisi successive, in **Riepilogo** puoi attivare **Rivedi i loci dopo il calling**. NewPat verifica l’intero piano e salva i conteggi. Puoi chiudere il programma e riaprirlo in seguito. Senza questa opzione le analisi proseguono automaticamente.

1. Per riprendere dall’archivio scegli **Rivedi i loci e prosegui**. Ritrovi le famiglie e le impostazioni del primo esperimento. Per riusare i risultati di un altro esperimento scegli **Nuova analisi dalle tabelle di calling**. Seleziona l’analisi e assegna i campioni ai rispettivi ruoli. NewPat riusa le tabelle registrate per ogni passaggio e campione. Eventuali copie aggiunte alla cartella dei risultati restano escluse. Se hai tre tabelle materne separate, puoi condividere quella degli autosomi con un’altra analisi mantenendo separate X e Y.
2. In **Riepilogo → Scegli tabella e analisi**, seleziona i loci da escludere. Per un CPI verifica la coppia o il trio. **Applica a questa famiglia** esclude i siti da ogni tabella partecipante che li contiene, compreso il cfDNA materno per la frazione fetale.
3. Per Contaminazione e Sesso fetale usa **Applica selezione**. L’esclusione vale per la tabella e il calcolo scelti. Se manca una regione o escludi tutti i suoi loci, correggi la selezione oppure scegli **Prosegui con le altre analisi senza il sesso fetale** quando ci sono altre analisi.
4. Puoi aggiungere una motivazione per ogni esclusione. Se un campione partecipa ad altri calcoli, **Riutilizza le esclusioni dello stesso campione** permette di copiare una selezione nella stessa bozza a parità di marcatore e contenuto della tabella. Verifica e conferma i siti per il nuovo calcolo.
5. Controlla il riepilogo prima di avviare l’esperimento. Il PDF sintetico conta ogni locus escluso una volta per risultato. Il PDF dettagliato elenca le coordinate, il marcatore, il campione o la famiglia, l’analisi e le eventuali motivazioni. Gli originali rimangono intatti. Puoi ricontrollare le esclusioni in **Parametri utilizzati**. Con **Ripeti** le tabelle ripartono da tutti i loci.

### Esportare e ripetere un esperimento

Per esportare i risultati, apri l’esperimento e scegli **Esporta report PDF**. Spunta le analisi da includere e controlla campione o famiglia, marcatori e pannello. Con **Report sintetico** ogni risultato ha una pagina propria. Con **Report dettagliato** ogni risultato inizia su una nuova pagina, con lo spazio necessario per grafici e tabelle. **Sintesi e dettagli** inserisce ogni sintesi subito prima dei relativi dettagli. Premi **Salva PDF** una volta. Con **Report sintetico** e un risultato per ciascuna delle tre analisi DNP, Contaminazione e CPI prenatale ottieni un unico PDF di tre pagine.

Scegli nomi distinti per i pannelli del CPI prenatale. Evita virgole, segni di uguale, virgolette doppie e caratteri di controllo. `001` e `1` sono nomi diversi. Nel PDF il numero di riga rimanda alla tabella dei risultati quando un nome è abbreviato o mascherato. Alcuni caratteri sono indicati con il loro codice Unicode.

Nel grafico del CPI prenatale del PDF dettagliato, un cerchio indica la soglia mediana verificata. Oltre 120 soglie, il grafico mostra punti separati e indica quante soglie rappresenta. Conserva gli estremi, il minimo e il massimo, la soglia mediana quando disponibile e i valori ai due lati dei passaggi per lo zero e per i limiti verificati. Se questi punti superano il limite, il PDF spiega perché il grafico è stato omesso. Apri la curva interattiva per esaminare tutte le soglie.

Se il salvataggio fallisce, mantieni aperta la finestra del report. I risultati selezionati e il formato rimangono impostati. Controlla il messaggio, scegli una destinazione scrivibile e riprova con **Salva PDF**. Se invece compare un avviso di integrità, segui le indicazioni qui sotto.

- **Riferimento.** Per BAM o CRAM allineati a un genoma umano puoi registrare il FASTA locale con **Aggiungi FASTA locale**. Il download facoltativo da UCSC richiede Internet al primo utilizzo e fornisce hg19 o hg38. Controlla che sequenze e nomi dei cromosomi corrispondano al riferimento dei tuoi allineamenti. Per visualizzare i CRAM ordinati per coordinate in IGV, NewPat prepara un proprio indice CRAI. [Scelta del riferimento](GUI.md#choose-a-reference-genome)
- **Stessi parametri su nuovi campioni.** In **Parametri → Salva come profilo**, assegna un nome alle impostazioni. In **Preferenze** puoi sceglierle come valori predefiniti per i nuovi esperimenti. Per riutilizzare anche i file di un esperimento usa **Ripeti**.
- **Più esperimenti.** Puoi avviare altri esperimenti mentre il primo è in corso. In **Attività** ogni esperimento ha il proprio stato. Uno può rimanere **In attesa** finché si liberano CPU e memoria. Più esperimenti contemporanei possono impiegare più tempo sullo stesso computer.

### Conservare e recuperare un esperimento

In **Esperimenti e risultati** puoi cercare un nome, un campione, la data e l’ora locali mostrate nella lista, la sola ora (`11:00`) oppure la data ISO registrata (`2026-11-15`). Nelle tabelle dei siti ogni nuova ricerca riparte dalla prima pagina. Attendi che compaiano i risultati prima di cambiare pagina.

Se apri **Visualizzatore IGV**, i comandi per modificare le sorgenti restano disabilitati durante il caricamento. Puoi cambiare schermata anche mentre il visualizzatore si prepara.

Dopo la verifica del piano controlla in **Riepilogo** la cartella dei risultati. Se la cartella dei dati o dei risultati cambia, anche da un’altra finestra, ripeti la verifica prima di avviare l’esperimento.

Per un backup conserva la cartella completa dell’esperimento, la cartella dati dell’installazione e i file originali. Per le nuove analisi la cartella dati contiene la ricevuta di integrità, separata dai risultati. Lo ZIP esportato da solo non consente di ripristinare questa verifica. [Dettagli sul backup](RUNS.md#back-up-and-reopen-an-experiment) Per un esperimento completato con ricevuta, se la verifica dei risultati fallisce NewPat conserva lo ZIP precedente. Puoi salvare i singoli file ancora leggibili. Salva la diagnostica fuori dalle cartelle degli esperimenti, compresi quelli importati.

| Cosa vedi | Come procedere |
| --- | --- |
| Esperimento **Da verificare** dopo una chiusura imprevista | In **Ambiente e guida** scegli **Verifica ambiente**. Controlla se l’analisi è ancora attiva prima di rilanciarla. |
| Esperimento **Interrotto** | Controlla i passaggi completati. **Rimuovi dalla lista** conserva i file sul disco. Per riaprire la cartella scegli **Esperimenti e risultati → Apri risultati esistenti** e indica la cartella che contiene `run.json`. |
| Cartella sostituita durante la revisione dei loci | Riapri l’esperimento desiderato in **Esperimenti e risultati** e scegli di nuovo **Rivedi i loci e prosegui**. Se rimuovi la vecchia scheda da **Attività**, il nuovo esperimento resta visibile. |
| Risultato già nascosto che ricompare dopo un aggiornamento | Una versione precedente potrebbe aver registrato solo il percorso della cartella. Usa di nuovo **Rimuovi dalla lista** per nascondere quello specifico esperimento. |
| Configurazione dell’interfaccia ignorata | Controlla nome, ruoli e soglie ricostruiti dai parametri dell’esperimento prima di ripeterlo. Per riprendere la revisione dopo il calling, ripristina il file `gui.json` originale dalla copia di sicurezza. |
| Risultati importati non accessibili | Controlla il disco, la cartella e i permessi di lettura. Riapri l’archivio quando i file sono di nuovo disponibili. |
| Verifica di integrità fallita | Controlla il file indicato e la cartella dati attiva. Le azioni per riutilizzare i conteggi e generare il PDF possono mancare. Riapri la copia originale verificata oppure ripeti l’analisi dagli ingressi originali. |
| Interruzione non riuscita alla chiusura | Controlla **Attività** e riprova a interrompere l’analisi prima di chiudere. |
| Calcolo terminato con esito non verificabile | Controlla che il disco dei risultati sia disponibile e di avere accesso ai file dell’esperimento prima di ripetere il calcolo. |
| Aggiornamenti e analisi | Puoi cercare nuove versioni in qualsiasi momento. Per scaricare o installare un aggiornamento attendi la fine di tutte le analisi, comprese quelle in coda. Durante il download, la verifica e l’installazione non puoi avviare altre analisi. |
| Installazione guidata indisponibile su Ubuntu | Copia il comando dal riquadro di aggiornamento. Prima di eseguirlo, attendi la fine di tutte le analisi e chiudi tutte le finestre di NewPat. |
| Un’altra finestra ha modificato o eliminato il profilo | Per mantenere separati i tuoi valori, salvali con un nome diverso. Per verificare quelli correnti, riapri le preferenze. |
| Aggiornamento bloccato dopo una chiusura imprevista | In **Ambiente e guida** scegli **Verifica ambiente**. Riprova quando il motore è disponibile e l’analisi è terminata. NewPat esegue due controlli prima di liberare le risorse prenotate dall’esperimento. |
| Installazione di un aggiornamento | Puoi annullare prima della conferma. Dopo la conferma attendi la verifica del pacchetto. Se NewPat ti chiede di chiudere la finestra, chiudila per consentire l’aggiornamento. |
| Pacchetto di aggiornamento mancante o modificato | Scarica di nuovo il pacchetto. Se il canale è cambiato in un’altra sessione, verifica la scelta in **Preferenze** e ripeti la ricerca. |
| Controllo degli aggiornamenti incompleto | Apri **Dettagli tecnici**. NewPat esamina tutte le pagine delle release e ricontrolla l’ultima voce della pagina precedente. Se il controllo scade, le pagine si sovrappongono, la voce cambia posizione o GitHub limita le richieste, riprova più tardi con **Controlla aggiornamenti**. |

[Guida completa al desktop](GUI.md) · [Installazione Windows](WINDOWS_INSTALLER.md) · [Installazione macOS](MACOS_INSTALLER.md) · [Installazione Ubuntu](LINUX_INSTALLER.md)
