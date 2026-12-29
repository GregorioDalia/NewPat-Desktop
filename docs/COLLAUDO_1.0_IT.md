# Collaudo di NewPat 1.0.0 sulle macchine di destinazione

Chi coordina il collaudo assegna a ciascun tester una riga della tabella e una cartella di lavoro privata. Esegui le prove con dati sintetici e un account ordinario dedicato. Per ogni scenario consegna un rapporto separato. Per i sette aggiornamenti servono due build complete.

## Prima di installare

1. Chiedi a chi coordina la versione, il commit completo, l’ID numerico della build **Installers (review build)** con `installer-required` superato, il relativo `installer-set-check.json` e i pacchetti della tua riga. Verifica gli SHA-256 dei file ricevuti prima di aprirli. Se non corrispondono, fermati e segnala quale file differisce.
2. Usa un ambiente di prova ripristinabile. Registra data e ora UTC, sistema operativo e build, modello della CPU, architettura, CPU logiche, RAM fisica in MiB, tipo di account, stato e versione iniziali di WSL2, Docker o Lima. Conserva un file di controllo estraneo a NewPat per verificare che rimanga intatto.
3. Esegui la procedura del tuo sistema, conserva eventuali avvisi e annota i riavvii. Dal collegamento abituale apri l’app e [controlla versione e commit attivi](DISTRIBUTION.md#identify-an-installed-build). Se differiscono da quelli assegnati, registra ciò che hai osservato e interrompi la prova della candidata.

## Scegli il percorso

Le due colonne di destra identificano **prove distinte**. Per Windows usa ambienti separati per ZIP e setup guidato. Prima della pubblicazione il setup EXE standard può scaricare la versione stabile precedente. Chi coordina deve fornire il [setup con il pacchetto della candidata](INSTALLER_ACCEPTANCE.md#launch-the-installed-gui-for-a-staged-trial).

| Sistema | File da misurare per l’aggiornamento | Primo avvio | Aggiornamento obbligatorio |
| --- | --- | --- | --- |
| Windows 10 22H2 x64, build 19045 | ZIP completo | `windows_10_zip_first_launch` | `windows_10_zip_upgrade` |
| Windows 10 22H2 x64, build 19045 | ZIP del payload del setup EXE | `windows_10_bootstrap_first_launch` | `windows_10_bootstrap_upgrade` |
| Windows 11 x64 | ZIP completo | `windows_11_zip_first_launch` | `windows_11_zip_upgrade` |
| Windows 11 x64 | ZIP del payload del setup EXE | `windows_11_bootstrap_first_launch` | `windows_11_bootstrap_upgrade` |
| Ubuntu Desktop 24.04 x86_64 | DEB | `ubuntu_first_launch` | `ubuntu_upgrade` |
| macOS 14 o successivo, Apple Silicon | PKG arm64 | `macos_arm64_first_launch` | `macos_arm64_upgrade` |
| macOS 14 o successivo, Intel | PKG x86_64 | `macos_x86_64_first_launch` | `macos_x86_64_upgrade` |

### Primo avvio e diagnostica

- **[Windows](WINDOWS_INSTALLER.md)**. Verifica la preparazione di WSL2 e gli esiti di `doctor --runtime` e `self-test` in `.runtime\installer`. Per il setup guidato conserva separatamente le impronte di EXE e payload effettivo. Esegui la [suite PowerShell per l’installazione scelta](WINDOWS_INSTALLATION_TEST.md) e conserva il `report.zip` della sessione.
- **[Ubuntu](LINUX_INSTALLER.md)**. Verifica l’accesso del tuo account a Docker e ai risultati. Dal terminale esegui `newpat doctor --runtime` e `newpat self-test`.
- **[Mac](MACOS_INSTALLER.md#command-line-and-diagnostics)**. Con il launcher installato esegui `--runtime status`, `doctor --runtime` e `self-test`. Registra l’architettura della macchina virtuale Lima, di R e di samtools. Su Apple Silicon verifica ARM64 con Rosetta disattivata. Se usi anche la [mini-suite](MINI_SUITE_MAC.md), conserva il rapporto del kit della stessa build.

### Verifica i risultati

Avvia la [demo](QUICKSTART_IT.md#apri-la-demo) con i parametri iniziali. Controlla prima i conteggi, poi ripeti le analisi successive con le [tabelle del trio v2](QUICKSTART_IT.md#provare-contaminazione-e-cpi), separatamente per DNP e SNP, senza esclusioni manuali.

| Modulo | Riscontro atteso |
| --- | --- |
| DNPcall e SNPcall | [18 righe complessive](../tests/fixtures/synthetic-trio-v2/expected.tsv). Per sito, REF/ALT 96/4 e genotipo `0/0` per la madre, 50/50 e `0/1` per padre e figlio. Altre letture sempre zero. |
| Contaminazione | Madre, tre siti informativi e media del 4%. Padre e figlio, nessun sito informativo e media non disponibile. |
| CPI prenatale | Frazione fetale mediana dell’8%. Log₁₀(CPI) arrotondato a 0,903 per `Full` e 0,301 per `First`. |
| CPI postnatale | Tre contributi pari a 2 e CPI pari a 8. Interpretazione inconclusiva alle soglie iniziali. |
| Sesso fetale | Usa i [due esempi materni separati](QUICKSTART_IT.md#sesso-fetale). Confronta le quattro tabelle di ciascun caso con i [riferimenti](../tests/fixtures/fetal_sex/README.md). Il motore riporta F e M. Il desktop e i due PDF devono indicare **Non valutabile** per i siti informativi insufficienti. |

Confronta [PDF sintetico e dettagliato](QUICKSTART_IT.md#esportare-e-ripetere-un-esperimento) con i dati a video. Verifica l’apertura del [grafico HTML prenatale](GUI.md#inspect-prenatal-cpi-curves) e del [visualizzatore IGV](GUI.md#inspect-alignments-in-igv) sui rispettivi input. Prova a modificare le preferenze mentre si conclude un salvataggio delle risorse. Controlla che l’ultima modifica, il cursore e la selezione restino al loro posto.

Chiudi e riapri l’app. Controlla i risultati salvati, i ruoli dei campioni, le preferenze e i file originali. Ripeti un’analisi e verifica che abbia una cartella distinta. Per catene di analisi, esclusioni e controlli negativi segui la [scheda di verifica](VALIDATION.md#composite-plans).

### Controllare insieme soglie e frequenze DNP

Usa una copia della tabella `frequencies/dnp.tsv` dell’esempio v2 in una cartella separata. Lascia inalterate le coordinate e sostituisci solo le due frequenze.

| Posizioni su chr1 | Ref_f.pop | Alt_f.pop |
| --- | ---: | ---: |
| 50 e 51 | 0.96 | 0.05 |
| 140 e 141 | 0.95 | 0.05 |
| 230 e 231 | 0.995 | 0.005 |

1. Seleziona la copia come tabella personalizzata. In **Verifica le frequenze DNP** controlla che solo il primo sito presenti lo scarto +0,01.
2. Con i tre conteggi DNP del trio v2, avvia entrambi i CPI senza esclusioni. Nel postnatale i contributi 10, 10 e 100 danno 10.000. Confronta il log₁₀(CPI) pari a +4 e l’esito **Inconclusivo** con la regola iniziale. Ripeti attivando **Attribuzione sul limite superiore** e controlla che cambi l’esito a parità di CPI.
3. Controlla l’avviso per un solo sito nel PDF sintetico e le coordinate e lo scarto nel dettagliato. Per la coppia prenatale il primo sito contribuisce anche alla mediana.
4. Escludi il primo sito solo dal trio postnatale e ricalcola. Il CPI del trio scende a 1.000. Controlla che l’avviso sulle frequenze scompaia per il trio e rimanga per la coppia. Riapri i risultati dall’archivio e confronta i due PDF.

## Prova di aggiornamento e recupero

Chi coordina prepara [un’unica coppia di build per tutti e sette i percorsi](INSTALLER_ACCEPTANCE.md#installed-upgrade-trials). Per la prima 1.0.0 si parte dalla candidata e si passa a una versione superiore, che può restare privata. Registra entrambi i commit, ID di build e pacchetti. Per la prova privata segui la [procedura di preparazione](INSTALLER_ACCEPTANCE.md#prepare-a-staged-trial) e usa il [comando di avvio per il sistema assegnato](INSTALLER_ACCEPTANCE.md#launch-the-installed-gui-for-a-staged-trial).

1. **Prima** (`before`). Imposta una preferenza riconoscibile. Scegli quattro file distinti e immutabili. Usa il riferimento, un risultato locale, uno importato e uno già bloccato dai controlli di integrità. Conserva anche una copia del manifesto installato della candidata e un [backup con le ricevute](RUNS.md#back-up-and-reopen-an-experiment).
2. **Recupero** (`recovered`). Avvia l’aggiornamento dalla GUI e annullalo prima dell’attivazione. Riapri normalmente e verifica versione, commit e pacchetto di partenza.
3. **Dopo** (`after`). Riprova dalla GUI, ripetendo il comando di prova se usi la distribuzione privata. Completa l’installazione e gli eventuali riavvii. Dal collegamento abituale verifica la nuova versione e il nuovo commit. Riapri i risultati locale e importato, verifica preferenze e riferimento. Il risultato bloccato deve restare inutilizzabile per riuso ed esportazione.

In ciascuna fase usa [`upgrade_snapshot.py`](INSTALLER_ACCEPTANCE.md#installed-upgrade-trials) con il manifesto attivo, il file della versione attiva indicato in tabella e gli stessi quattro file di controllo. Acquisisci ogni misura in un nuovo JSON anche quando ti aspetti valori identici. L’impronta aggregata dei quattro file deve rimanere invariata. Registra il trasporto `staged` per la prova privata o `published` per la distribuzione pubblica.

## Prove aggiuntive sulla candidata

Programma le prove di rimozione per ultime o su un’altra installazione della candidata. Ripristina lo stato iniziale richiesto da ogni scenario. Verifica sempre la conservazione dei dati, del file di controllo e delle risorse estranee.

| Sistema | Scenari da registrare separatamente |
| --- | --- |
| Windows 11, EXE | Senza WSL configurato (`windows_clean_wsl`), coesistenza (`windows_stable_coexistence`), [riparazione e rimozione](INSTALLER_ACCEPTANCE.md#windows-path-repair-and-removal-cases) (`windows_reinstall_removal`). |
| Ubuntu | Senza Docker (`ubuntu_clean_dependencies`), con Docker già attivo (`ubuntu_existing_docker`), reinstallazione e rimozione (`ubuntu_reinstall_removal`). |
| macOS | [Reinstallazione e rimozione](MACOS_INSTALLER.md#updates-resources-and-removal) per ciascuna architettura (`macos_arm64_reinstall_removal`, `macos_x86_64_reinstall_removal`). |

Usa i [criteri dettagliati per sistema](INSTALLER_ACCEPTANCE.md#recording-desktop-tests). Per avvio a freddo e coesistenza WSL2 (I14) e recupero Lima dopo una chiusura anomala (I15), segui le [prove isolate](INSTALLER_ACCEPTANCE.md#runtime-field-trials). Se trovi un contenitore residuo con blocco libero, lascia attiva la VM e attendi la fine del lavoro.

Per le [misure prestazionali](PERFORMANCE.md) confronta la 0.9.100 con la candidata sulla stessa macchina a parità di input compatibili, parametri e risorse. Separa avvio a freddo e ripetizioni, indicizzazione, primo risultato, tempo totale e memoria. Verifica prima l’accordo scientifico. Su Windows usa il [confronto tra versioni](https://github.com/GregorioDalia/NewPat-Desktop/blob/dev/1.0-integration/scripts/field_kit/Confronto-versioni.txt) con le due installazioni separate. Il [confronto tra modalità](PERFORMANCE.md#measuring-an-installed-windows-or-apple-silicon-job) sulla stessa build rimane disponibile per Windows e Apple Silicon.

## Consegna del rapporto

Per ogni prova riporta identificativo, ambiente iniziale, build, operatore, ora UTC (`YYYY-MM-DDTHH:MM:SSZ`), passaggi, parametri, risultati attesi e osservati, errori ed esito. Conserva localmente i log originali. Rimuovi dati personali, percorsi privati, sequenze e credenziali dalle copie condivise.

Chi coordina [raccoglie i moduli e controlla la bozza](INSTALLER_ACCEPTANCE.md#collect-and-check-forms). Per ogni osservazione verifica che il collegamento HTTPS identifichi esattamente il rapporto revisionato di cui viene calcolato lo SHA-256. Per lo schema 9, su entrambi i canali, valgono queste regole.

- **7 aggiornamenti**. Tutti devono avere esito `passed`.
- **15 altri scenari desktop**. I sette primi avvii e le otto prove aggiuntive devono essere superati oppure rinviati esplicitamente con `deferred` e una motivazione.
- **6 giudizi scientifici**. I responsabili scientifici definiscono i [criteri sui casi rappresentativi](VALIDATION.md#reproducible-comparisons-for-family-wgs-cases) prima delle analisi. Per la distribuzione di ricerca i giudizi possono restare `pending-domain-researchers`.

Un esito `failed` o `not-assessable` blocca l’accettazione anche se un altro tentativo è riuscito. La dicitura **Non valutabile** attesa nella prova sul sesso fetale è un risultato dell’applicazione. La verifica tecnica è superata se la dicitura, la motivazione e le tabelle coincidono con le attese.
