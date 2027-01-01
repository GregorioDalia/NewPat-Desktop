# Mini-suite NewPat per Mac Apple Silicon

Per la 1.0 usa il kit completo della build da verificare. Lo ZIP autonomo archiviato per la 0.9.100 serve solo per quella versione.

1. Estrai lo ZIP scaricato. Se contiene **NewPat-Mac-Final-Trial.zip** o **NewPat-Apple-Silicon-Trial.zip**, estrai anche l’archivio interno. Apri la cartella che contiene **Mini-Test-NewPat.command**.
2. Controlla che nella cartella ci siano anche il pacchetto **-macos-arm64.pkg**, **mini_suite_macos.py**, **source-commit** e **SHA256SUMS**. Chiudi NewPat e installa il pacchetto del kit. Conserva insieme tutti i file.
3. Fai doppio clic su **Mini-Test-NewPat.command**. La mini-suite controlla il commit e la versione installata, prepara l’ambiente e avvia tre prove. Se segnala una build diversa, verifica di aver installato il pacchetto di questo kit.
4. Il Terminale mostra l’esito e il percorso del report. In **Download**, apri la nuova cartella **NewPat-Mini-…** e conserva **Esito-NewPat.html**, anche in caso di FAIL. Il report si apre offline. Controlla i dati presenti prima di condividerlo.
5. Dopo i tre PASS apri NewPat da Applicazioni, avvia la demo e riapri i risultati. Per una misura su BAM reali annota il commit dell’installer, i parametri, i tempi e l’esito del confronto con i risultati attesi.

| Prova | Riferimento per il PASS |
| --- | --- |
| CPI prenatale da BAM materno e paterno | Tre loci, conteggi 96/4 e 50/50, frazione fetale 8% e CPI 8 |
| Sesso fetale da tabelle materne di calling | DNP autosomi + X e SNP del cromosoma Y, risultato M e corrispondenza delle quattro tabelle pubblicate |
| DNPcall e SNPcall su un BAM sintetico | 128.000 letture su quattro cromosomi, entrambe le tabelle uguali ai riferimenti della 0.9.10 |

La suite usa il parallelismo automatico e i parametri scientifici predefiniti della candidata. Ogni caso gira una sola volta. Il report riporta i secondi del comando e delle fasi disponibili, i processi previsti e il picco simultaneo osservato. Un picco di uno può essere coerente con le risorse del Mac e con la dimensione del lavoro. Il PASS riguarda i risultati scientifici verificati.

I dati delle prove e i log si trovano nella nuova cartella in Download.
