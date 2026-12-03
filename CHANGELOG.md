# Changelog

Tutte le modifiche rilevanti al progetto sono documentate in questo file.
Formato basato su [Keep a Changelog](https://keepachangelog.com/it/1.0.0/).
Versioning basato su [Semantic Versioning](https://semver.org/lang/it/).

---

## [3.1.1] - 2026-12-03

### Corretto
- `configura.sh telegram` e `telegram-off` riavviavano solo `custode-web`:
  systemd fermava prima tunnel e proxy LAN, `custode-web` restava l'ultimo
  container del pod, Podman fermava il pod e l'applicazione non ripartiva
  ("Bound to unit custode-pod.service, but unit isn't active"). Ora
  riavviano il pod intero tramite `avvia_pod`, come `aggiorna`. Rimedio su
  un'installazione rimasta spenta: `sudo bash deploy/podman/configura.sh avvia`.
- `docs/DEPLOYMENT.md` consigliava lo stesso riavvio di `custode-web.service`
  dopo `toggle_modalita.py` e `cloudflare_mode.py`: ora indica
  `restart custode-pod.service`.

---

## [3.1.0] - 2026-12-03

### Aggiunto
- Bot Telegram per l'invio dei documenti. Tecnici, admin e superadmin
  collegano il proprio account al bot e gli mandano PDF, Excel e CSV come file
  (al massimo 10 per volta, 20 MB ciascuno): l'analisi e le regole di conferma
  sono quelle dell'import da email, l'esito per ciascun file torna in chat.
  Quando la struttura o la divisione non sono certe, il bot chiede con dei
  bottoni (con "Altro" la destinazione la assegna l'amministratore).
- Collegamento con codice. Da "Il mio account" (`/account`) si genera un codice
  di 8 cifre, monouso e valido 10 minuti, da scrivere al bot con
  `/collega <codice>`; `/scollega` e il pulsante nella pagina tolgono il
  collegamento, che l'admin toglie anche dalla scheda utente e il superadmin
  da quella del tecnico.
- Pagina "Il mio account", raggiungibile da tutti gli utenti.
- Il canale di provenienza (Telegram) compare nell'anteprima dell'import e nel
  riepilogo ai superadmin.
- Riga "Bot Telegram" nello "Stato del sistema" e controllo `controllo_telegram`
  nella diagnosi (avviso se il bot non risponde).
- `configura.sh telegram` e `telegram-off`: il token del bot sta nel segreto
  Podman `custode-telegram-token` e raggiunge `custode-web` con un drop-in,
  mai nel file `custode-web.container`.
- Nuovi moduli `telegram_api.py`, `telegram_collegamento.py`,
  `telegram_logica.py`, `telegram_bot.py` e `schema_telegram.py`; il cuore
  dell'import da email e' ora condiviso con il bot (`import_email.py`).

### Modificato
- Schema 310: solo colonne, `utenti.telegram_id` (univoco), `telegram_collegato_il`,
  `telegram_codice_hash`, `telegram_codice_scade` e `import_history.canale`.
  `schema.sql` non dichiara piu' `PRAGMA user_version`: lo alza solo
  `apply_schema_updates()`.
- L'oggetto del riepilogo ai superadmin dice "Import da Telegram" o "Import da
  email" secondo il canale.
- Le colonne Telegram non sono copiate da `importa_installazione.py`.

### Limiti noti
- Un riavvio mentre un invio Telegram aspetta uno slot di analisi libero:
  i file importati al primo giro compaiono come "già ricevuto" nell'esito e
  nel riepilogo finale.
- I bottoni di scelta in sospeso non vengono riproposti dopo un riavvio (e
  quelli gia' in chat non valgono piu'): l'import resta al superadmin. I
  comandi scritti mentre il bot era fermo vengono ignorati.

---

## [3.0.3] - 2026-12-03

### Aggiunto
- Apparecchi non presenti nell'inventario. Dopo l'analisi di un inventario,
  gli apparecchi attivi della divisione che nessuna riga abbina vengono
  segnalati in tre gruppi: non trovati, matricola simile (probabile
  errore di lettura) e senza matricola; con nessun apparecchio trovato, un
  avviso dice che la divisione potrebbe essere sbagliata. La segnalazione
  compare nel riepilogo ai superadmin e nella conferma al mittente degli import
  da email, e nell'anteprima dell'import manuale, dove si torna dopo la
  conferma se l'elenco non e' vuoto. Nessun apparecchio viene dismesso e la
  conferma automatica non cambia. Nuovo modulo `inventario_assenti.py`,
  nessuna modifica allo schema.

---

## [3.0.2] - 2026-12-03

### Modificato
- I tecnici sono abilitati di default sulle strutture nuove. Alla creazione di
  una struttura (dall'interfaccia o con `importa_installazione.py`) tutti i
  tecnici attivi la ricevono; il superadmin toglie l'abilitazione da Tecnici →
  Modifica. Le strutture gia' esistenti non cambiano. Il modulo di un tecnico
  nuovo propone tutte le strutture attive gia' spuntate.

---

## [3.0.1] - 2026-12-03

Correzioni emerse dall'analisi del codice dopo la 3.0.0. Nessuna modifica allo
schema (resta 300).

### Aggiunto
- Modifica di una voce del piano di manutenzione di un impianto: pulsante
  "Modifica" su ogni riga, con il modulo precompilato. La rotta esisteva dalla
  2.7 ma nessuna pagina la chiamava. Cambiando la data, gli avvisi ripartono
  per la nuova scadenza.

### Corretto
- Inventario: una riga con una matricola non presente creava un apparecchio
  nuovo solo se nessuna scheda aveva la stessa descrizione o la stessa
  marca e modello; altrimenti veniva abbinata a quella scheda, l'apparecchio
  non veniva creato e la scheda esistente veniva riscritta. Ora l'abbinamento
  approssimato vale solo per le righe senza matricola, non prende mai un
  apparecchio dismesso e senza struttura non abbina nulla.
- Eliminare una manutenzione o una verifica cancellava l'allegato anche se
  altre righe lo usavano (il flusso email scrive lo stesso verbale su tutte le
  manutenzioni di un PDF con piu' apparecchi). Un file ora resta finche' una
  riga lo cita; vale anche per l'annullamento di un import.
- Strutture assegnate a un tecnico: salvate in una sola transazione, id non
  validi scartati, e le strutture disattivate non vengono piu' tolte salvando
  il modulo (che mostra solo le attive).
- Due conferme dello stesso import nello stesso istante potevano scrivere due
  volte le righe: ogni riga ora si prende in carico una sola volta, e la
  chiusura non riscrive i conteggi di una conferma gia' avvenuta.
- Un errore subito dopo una conferma automatica riuscita, allo scadere
  dell'attesa dell'inventario, riscriveva l'import come "da confermare" e
  mandava un riepilogo fuorviante.

### Rimosso
- Configurazione email per divisione (`/admin/email-config/nuova`,
  `/toggle` e il template): la tabella `email_config` non viene letta da
  nessuno. `/admin/email-config` resta come redirect.
- Dashboard superadmin (`/admin/superadmin/dashboard`), non raggiungibile da
  nessun link.
- Funzioni, costanti, variabili e import mai usati.

---

## [3.0.0] - 2026-12-03

Import automatico dei documenti ricevuti per email. Schema 300: nessuna tabella
nuova, solo colonne (`import_id` su apparecchi, verifiche e manutenzioni; hash,
conferma automatica, riconoscimento, attesa e annullamento su `import_history`).

### Aggiunto

- Import automatico via email: inventari, verbali e verifiche elettriche
  inviati da tecnici, admin e superadmin vengono importati senza passare
  dall'anteprima. Il mittente deve essere un utente attivo; il perimetro
  (strutture e divisioni) dipende dal suo ruolo.
- Riconoscimento con IA della struttura e della divisione dal contenuto del
  documento. Se la struttura non e' certa, l'import non viene analizzato e
  resta al superadmin.
- Conferma automatica quando struttura e divisione sono riconosciute con
  sicurezza alta e non ci sono anomalie; le anomalie che la bloccano sono
  elencate nell'anteprima e nel riepilogo.
- Verifiche in attesa dell'inventario: se le matricole non sono ancora
  presenti, la verifica attende fino a 24 ore l'arrivo dell'inventario.
- Riepilogo per messaggio ai superadmin, con destinatari aggiuntivi in
  `email_import_notifiche` (solo configurazione di sistema), e breve conferma
  al mittente.
- Annullamento di un import automatico entro 7 giorni, con pagina di conferma;
  bloccato, con i motivi, se le righe sono state modificate o collegate ad
  altri dati.
- Struttura da assegnare o da creare: dalla proposta dell'IA il superadmin
  assegna l'import a una struttura esistente o apre il modulo di nuova
  struttura gia' compilato.

### Cambiato

- La posta non e' piu' sospesa quando ci sono piu' strutture.
- In struttura singola, i mittenti non registrati continuano a usare il flusso
  di prima (solo PDF).
- L'esecuzione dell'import e' in `import_esecuzione.py`, condivisa tra
  anteprima manuale e posta.
- Le righe inserite da un import portano `import_id`.
- `migrate.py` riconosce la 3.0.0 come ultima versione.

### Non incluso

- Codice segreto nell'oggetto del messaggio.
- Notifiche Telegram.
- `importa_installazione.py` non copia le colonne nuove.

---

## [2.9.3] - 2026-12-02

Integrita' degli allegati e stato del sistema. Nessuna modifica allo schema
(resta 291): l'esito della diagnosi sta in `data/stato_sistema.json`.

### Aggiunto

- Pagina "Stato del sistema" (`/admin/stato-sistema`): esito dell'ultima
  diagnosi, pulsante "Esegui ora", elenco degli allegati mancanti.
- Diagnosi notturna (dalle 02:00) con mail ai superadmin solo per errori nuovi
  o cambiati; se l'invio fallisce si riprova la notte dopo.
- Rimozione confermata dei riferimenti mancanti: agisce solo sul database, solo
  sulle voci mostrate, ancora mancanti e invariate; mai automatica. Rifiutata
  se la cartella degli upload e' vuota, assente (volume non montato) o se
  manca oltre il 50% dei file.

### Corretto

- Gli allegati mancanti erano cercati su percorsi minuscolizzati: su
  filesystem case-sensitive (Linux, container) i file con maiuscole
  risultavano falsi mancanti.
- `/uploads` su un file assente risponde con un messaggio leggibile invece del
  404 generico; lo storico import segnala i file non piu' disponibili.
- Singolare/plurale nei messaggi di diagnosi e di rimozione ("1 errore").
- Un riferimento il cui file esiste con maiuscole diverse da quelle del database non e' piu' rimovibile (la pagina lo elenca a parte: "correggi il percorso"): toglierlo avrebbe reso il file un orfano cancellabile. Le mail della diagnosi ricadono sugli admin anche con una sola struttura (flag spento), come per le operazioni globali; lo storico import non segna piu' "file non piu' disponibile" sulle email senza allegato. La pagina e' raggiungibile dal menu Amministrazione > Stato del sistema.

---

## [2.9.2] - 2026-12-02

Correzioni sulla gestione dei modelli IA e sulle risposte di errore dei
provider, piu' le ottimizzazioni dei file statici. Nessuna modifica allo
schema (resta 291). Include le voci di Sicurezza gia' elencate in "Non
rilasciato".

### Correzioni

- L'avviso "modello non verificato" per le email compare anche in
  `errori_dettaglio`.
- Budget di classificazione piu' ampio (16000 token) per i modelli che
  ragionano, che prima esaurivano il limite prima di rispondere.
- `_da_api` non finisce piu' nel JSON delle risposte di errore.
- Fetcher dei cataloghi e `PROVIDER_CLOUD` espliciti e pubblici, senza
  `globals()`.
- "Test & Salva" della struttura rifiuta (400) un modello ereditato dalla
  configurazione di sistema che appartiene a un'altra famiglia di provider.
- Errori di rete leggibili: "Il provider X non risponde (timeout | connessione
  non riuscita)", senza URL (`ErroreReteIA`).
- Docstring di `_salva_modelli_struttura` e di `_chiama_ia` corrette.
- "Salva modelli" della struttura applica la stessa regola di "Test & Salva":
  un modello vuoto che si erediterebbe da un'altra famiglia di provider viene
  rifiutato, senza scrivere nulla (helper comune `_modello_ereditato_incompatibile`).
- `ErroreReteIA` registra nel log la classe dell'eccezione (mai URL o
  intestazioni); tolto il parametro `messaggio`, che non era usato.
- README e DOCUMENTAZIONE aggiornati sui provider; rimossa la riga della
  dipendenza `anthropic`, non piu' usata.

### Test

- Il test della versione di `config.json` non dipende piu' dal file locale:
  il riallineamento e' provato su una cartella temporanea.


### Prestazioni

- **Cache dei file statici dietro il tunnel.** Ogni CSS, JS e immagine di
  `static/` veniva rivalidato a ogni pagina (`Cache-Control: no-cache`), un
  giro fino al server di circa 110 ms per file attraverso Cloudflare. Ora
  `url_for('static', ...)` aggiunge da solo `?v=<impronta del contenuto>`,
  senza modifiche ai template, e gli URL versionati escono con
  `public, max-age=31536000, immutable`: dopo un aggiornamento l'impronta
  cambia e il browser scarica il file nuovo. Gli statici senza `v` si
  comportano come prima. I font richiamati con `url()` relativo dentro i CSS
  di terze parti (bootstrap-icons, inter) restano senza versione.
- **Niente cookie sugli statici.** La sessione permanente veniva riscritta
  anche sulle risposte dei file statici (`Set-Cookie`, `Vary: Cookie`), che
  Cloudflare non mette in cache. Ora la rinnovano solo le pagine; la scadenza
  scorrevole non cambia.

### Sicurezza

- `SEND_FILE_MAX_AGE_DEFAULT` resta non impostato di proposito: guida anche
  `/uploads`, verbali, documenti ed export, file privati di una struttura che
  un proxy condiviso non deve mai conservare. Un test lo verifica.

---

## [2.9.1] - 2026-12-02

Robustezza delle chiamate IA, provider principale per chi paga e catalogo dei
modelli. La migrazione e' automatica all'avvio (schema 291): la procedura di
aggiornamento non cambia.

### Attenzione all'aggiornamento

- **Posta arretrata.** L'analisi delle email ora gira anche per le strutture
  con Gemini, OpenAI o un server locale (prima solo con una chiave Anthropic),
  e il controllo posta dello scheduler non fallisce piu' con "Working outside
  of application context" (errore gia' presente in 2.9.0, che a ogni giro
  impediva di leggere la casella). Dopo l'aggiornamento il primo passaggio
  elabora tutta la posta NON LETTA (UNSEEN) accumulata: con i provider cloud
  ogni messaggio e' una chiamata a pagamento. Prima di riavviare, leggere o
  archiviare la posta che non deve essere analizzata.
- **Dipendenza rimossa.** L'SDK `anthropic` non serve piu': tutte le chiamate
  ai provider passano da `httpx`. Il file di lock e' rigenerato e le
  dipendenze transitive sono scomparse; reinstallare con `pip install -r`.
- **Configurazione globale.** Salvare il modulo della configurazione globale
  salva ora anche provider e modelli IA (prima restavano com'erano).
- **Modelli predefiniti.** Import `claude-sonnet-5-5`, email `claude-haiku-5-5`;
  README e DOCUMENTAZIONE aggiornati.

### Robustezza

- Una sola funzione di chiamata (`_chiama_ia`) per tutti i provider, con
  fino a 3 nuovi tentativi (attese di 2, 6 e 15 s) per gli errori transitori e
  un solo nuovo tentativo per il timeout di lettura, timeout di 180 s (cloud)
  e 300 s (locale).
- La configurazione IA si risolve una volta per analisi; il testo troppo
  lungo non viene piu' troncato in silenzio; gli errori di lettura dei PDF
  risalgono fino all'utente.
- Capacita' dei modelli: i PDF scansionati vengono letti con Gemini e OpenAI,
  e un modello solo testo avverte che non li leggera'.

### Provider principale

- Una struttura puo' usare il provider principale di sistema; l'interruttore
  `ia_principale_consentita` e' per struttura e lo cambia solo il superadmin.
- Registro `uso_ia_principale` (schema 291), con vista in amministrazione,
  filtri e totali. Le righe sono cancellate in CASCADE insieme alla loro
  struttura.

### Catalogo modelli

- Elenco dei modelli per Anthropic, Gemini e OpenAI salvato nella
  configurazione di sistema (`catalogo_modelli_*`), con "Aggiorna elenco"
  senza reinserire la chiave. Non c'e' catalogo per i provider locali.
- Il menu mostra la capacita' di ogni modello e conserva il valore attuale
  anche se fuori catalogo; le strutture possono salvare i propri modelli
  senza rifare il test.

### Correzioni

- Monitor email: funziona con qualunque provider configurato, non solo
  Anthropic (vedi sopra per l'effetto sull'arretrato).
- Errori dei provider IA: un 429 per credito o quota esauriti non viene piu'
  ritentato (si aspettavano 23 secondi per niente) e l'utente vede un messaggio
  in italiano (chiave non valida, credito esaurito, troppe richieste, modello
  non disponibile, servizio non disponibile) invece dell'errore HTTP tecnico,
  senza URL, intestazioni o chiavi.
- Scheduler: il controllo posta gira dentro il contesto applicativo.

---

## [2.9.0] - 2026-11-15

Installazione in container. Su Fedora MedInventory può girare in un pod Podman
rootless gestito da systemd tramite Quadlet: applicazione, nginx con TLS per la
rete locale e tunnel Cloudflare ripartono da soli dopo un riavvio. Le
installazioni esistenti (Windows, servizio systemd) continuano a funzionare
senza modifiche: nulla di ciò che segue è obbligatorio per chi non migra.
Nessun cambio di schema - `PRAGMA user_version` resta 271.

### Aggiunte

- **Stato separato dai sorgenti.** Il nuovo modulo `percorsi.py` è l'unico
  punto che decide dove stanno database, allegati, backup e configurazione.
  Con la variabile `MEDINVENTORY_RADICE` lo stato vive fuori dalla cartella
  del codice; senza, tutto resta dov'era.
- **Immagine e Quadlet.** `Containerfile` e `deploy/podman/`: pod `custode`
  con `custode-web`, `custode-lan` e `custode-tunnel`, volume `custode-stato`.
  L'unica porta pubblicata è la 443; l'applicazione ascolta solo dentro il pod.
- **`/health/ready`.** Verifica di prontezza senza autenticazione: apre il
  database e risponde `200` o `503`, senza esporre dati. `/api/health` resta
  com'era.
- **Comando `custode`.** Le CLI di manutenzione (`manutenzione.py`,
  `migrate.py`, `importa_installazione.py` e le altre) si usano dall'host
  attraverso un wrapper, anche ad applicazione ferma (`custode fermo`) e su
  un'altra installazione (`custode esterna`).
- **`configura.sh`.** Installazione, token del tunnel, certificato per la LAN,
  importazione di un'installazione esistente, stato, aggiornamento e
  disinstallazione da un solo script.
- **Diagnosi periodica.** Un timer esegue `manutenzione.py diagnosi` e rende
  visibile un esito negativo nello stato del servizio; non riaccende
  l'applicazione quando è stata fermata apposta.
- **`cloudflare_mode.py --test --hostname`.** Nel container la diagnostica
  salta i controlli su cloudflared dell'host, dice dove leggere i log del
  tunnel e prende il nome pubblico dall'opzione `--hostname`.

### Sicurezza

- **Token del tunnel solo come secret.** Viene chiesto con input nascosto e
  salvato come `podman secret`: non passa dalla riga di comando, non finisce
  in un file né nei log.
- **Chiave della CA fuori dai container.** `ca.key` resta in
  `/etc/pki/minventory-ca`; al container arrivano solo certificato e chiave
  del server.
- **Intestazioni inoltrate riscritte.** nginx sovrascrive `X-Forwarded-For`,
  `X-Forwarded-Proto` e `X-Forwarded-Host`: un client della LAN non può
  presentarsi con un indirizzo o uno schema scelti da lui.
- **Effetto collaterale da conoscere.** Per aprire la 443 senza privilegi
  l'installazione imposta `net.ipv4.ip_unprivileged_port_start=443`: su
  quell'host qualunque utente può aprire porte da 443 in su. È descritto in
  `docs/DEPLOYMENT.md`.

### Modifiche

- **Arresto pulito.** `run_production.py` gestisce `SIGTERM`: ferma lo
  scheduler e chiude il server entro il tempo concesso da `podman stop`.

### Documentazione

- **`docs/DEPLOYMENT.md`.** Prima installazione, migrazione con l'ordine dei
  passi e il rollback, certificato, log, backup, aggiornamento.
- **`CLAUDE.md`, `AGENTS.md`.** Il server di produzione usa 8 thread, non 4
  come era scritto.

---

## [2.8.4] - 2026-08-29

Dieci rilievi dell'audit del 28/08 lavorati in sequenza: la semantica delle
chiavi AI, il traffico durante ripristino e azzeramento, il backup che non era
un backup, la validazione dei dati che arrivano dall'AI, le scritture
multi-tabella, i thread di analisi senza tetto, gli asset da CDN senza CSP, gli
allegati controllati solo per estensione, le dipendenze non riproducibili e un
database che non dichiara la propria versione. Nessun cambio di schema —
`PRAGMA user_version` resta 271.

### Sicurezza
- **Allegati accettati per estensione (M05).** Ogni rotta di upload guardava
  solo il nome del file: `.pdf` bastava, qualunque cosa ci fosse dentro. Un file
  eseguibile rinominato finiva in `uploads/` e restava scaricabile dalla scheda
  che lo referenziava. Il nuovo modulo `allegati.py` (senza Flask) controlla i
  primi 4 KB — firme di pdf, jpg, png, gif, webp, docx, xlsx, doc, xls, testo
  per csv e txt — rifiuta i file vuoti e gli archivi con un rapporto di
  espansione da zip bomb (oltre 200x, o piu' di 512 MB espansi). Passa per
  `allegati.verifica()` ogni upload: foto e documenti degli apparecchi, verbali
  di manutenzione, documenti delle verifiche, documenti e verbali degli
  impianti, file dell'import e logo della struttura, ognuno con il proprio
  messaggio di rifiuto. Anche gli allegati che arrivano dalla posta: il mittente
  sceglie nome e content-type, e un allegato che si dichiarava PDF senza esserlo
  entrava comunque in `uploads/` restando scaricabile dalla coda import; ora
  viene scartato con una riga di log. La meta' `realpath` del rilievo era gia'
  chiusa da `impianti.py::_percorso_allegato()` nella 2.8.2.
- **Asset da CDN e nessuna Content-Security-Policy (M13).** Bootstrap, HTMX,
  Bootstrap Icons e Chart.js arrivavano da tre CDN diversi senza SRI: chi
  controlla quei domini — o la risoluzione DNS di una LAN ospedaliera — poteva
  servire altro codice a ogni pagina, e un'installazione senza uscita verso
  Internet restava senza interfaccia. Gli asset sono ora locali sotto
  `static/vendor/` e le pagine non caricano piu' nulla da fuori. In piu'
  `add_security_headers` invia una `Content-Security-Policy` con `default-src
  'self'`, `frame-ancestors 'self'`, `object-src 'none'`, `base-uri 'self'` e
  `form-action 'self'`, applicata anche a redirect e pagine di errore. Residuo
  dichiarato: `'unsafe-inline'` resta per script e stili, i template ne fanno
  uso diffuso e toglierlo e' un lavoro a se'.

### Correzioni
- **Una sola semantica per le chiavi AI (M02).** Vedi `ai_chiavi.py`: la mappa
  fra il nome di struttura (`ai_provider`) e quello di sistema
  (`default_ai_provider`) e l'ordine di risoluzione — override di struttura,
  globale `default_*`, chiave storica senza prefisso, predefinito — stanno in un
  modulo solo. Un override salvato come stringa vuota vale come assente, quindi
  svuotare un campo nell'interfaccia riporta la struttura al valore globale, e
  creare una struttura non scrive piu' alcuna riga AI: una riga copiata sarebbe
  stata un override, e avrebbe inchiodato la struttura ai valori del giorno in
  cui e' nata.
- **Traffico fermato durante ripristino e azzeramento (A07).** `manutenzione_globale.py`
  conta i lavori in corso, li drena a tempo e nega l'operazione se il traffico
  non si ferma; le richieste nuove ricevono 503 con `Retry-After`.
- **Archivio di ripristino completo e prova di restore (M12).** Un solo ZIP con
  database, `uploads/`, configurazione, manifest SHA-256 e istruzioni, piu' la
  verifica che vale come prova di ripristino documentata.
- **Validazione di dominio condivisa (M14).** `validazione_dominio.py` applica ai
  dati estratti dall'AI le stesse regole del form; una riga incoerente viene
  respinta con il motivo invece di essere normalizzata in silenzio.
- **Scritture multi-tabella in transazione (M03).** `models.transazione()`, con
  rimozione compensativa dei file gia' copiati quando la transazione torna
  indietro.
- **Tetto alle analisi AI (M07).** `coda_import.py` limita le analisi
  contemporanee, globali e per struttura; i due tetti sono politica di sistema e
  si leggono solo dal config globale.
- **Database che non dichiara la propria versione (B05).** Con `PRAGMA
  user_version = 0` ogni strumento deve dedurre la versione dalla forma delle
  tabelle, ed e' cosi' che un file gia' aggiornato si e' fatto riconoscere come
  v1.1 con nove migrazioni pendenti. `manutenzione.py diagnosi` ora lo dice, con
  il rimedio: backup verificato, poi un avvio del programma o `python
  manutenzione.py migra`, infine di nuovo la diagnosi. Il controllo tace quando
  ci sono migrazioni pendenti, che sono gia' un errore a se'. Nessuna scrittura
  automatica di `user_version`.

### Manutenzione
- **Dipendenze riproducibili (B03).** `requirements.txt` dichiarava solo limiti
  inferiori: un'installazione fatta oggi poteva risolvere versioni mai provate,
  major comprese. Ora ogni dipendenza diretta ha un minimo e un massimo, e
  `requirements.lock.txt` blocca le 44 versioni — indirette comprese — su cui la
  suite e' verde. In esercizio si installa dal lock. Il file lo genera
  `aggiorna_lock.py` (`--verifica` esce 1 se e' disallineato), e
  `.github/workflows/dipendenze.yml` installa dal lock, esegue la suite e passa
  `pip-audit` sulle versioni bloccate ogni lunedi': le CVE si valutano, non si
  aggiornano alla cieca su un prodotto installato in ospedale.

### Test
`tests/test_allegati.py` (27), `tests/test_asset_locali.py` (21),
`tests/test_dipendenze.py` (6), `tests/test_versione_schema.py` (9), oltre ai
test aggiunti con le voci precedenti.

---

## [2.8.2] - 2026-08-28

Quattro difetti rimasti aperti dopo l'audit del 28/08: l'indirizzo del server AI
locale che portava il server a bussare dove voleva chi lo configurava, uno
scheduler che girava due volte, l'API che scriveva sul database a ogni lettura,
e gli allegati degli impianti senza il controllo di contenimento che le altre
sezioni hanno gia'. Nessun cambio di schema — `PRAGMA user_version` resta 271.

### Sicurezza
- **Richieste in uscita verso l'indirizzo scelto dall'admin di struttura (SSRF).**
  Il `base_url` del server AI locale (Ollama, LM Studio, endpoint
  OpenAI-compatibile) lo compila l'admin di una struttura, ma la richiesta parte
  dal server: senza controlli era una sonda verso localhost, verso la LAN e verso
  gli indirizzi di metadata di un'installazione in cloud
  (`169.254.169.254`), con il risultato visibile nella pagina di prova. Il nuovo
  modulo `sicurezza_url.valida_url_ai_locale()` impone tre regole: solo `http` e
  `https` e nessuna credenziale nell'URL; nessun indirizzo su una rete di sistema
  — link-local (IPv4 e IPv6, anche mascherata da `::ffff:169.254.169.254`),
  multicast, riservata, broadcast — controllata **dopo** la risoluzione DNS e
  su tutti gli indirizzi restituiti, non solo sul primo; nessuna porta sotto la
  1024 tranne la 80 e la 443, perche' li' stanno SSH, SMTP e SMB, non un server
  AI. Loopback e reti private restano raggiungibili: e' li' che vive il server AI
  di un'installazione in LAN.
  Chi vuole stringere ancora ha la chiave `ai_local_url_allowlist` in
  `config.local.json` — lista di `host`, `host:porta`, `CIDR` o `CIDR:porta`
  (anche come stringa separata da virgole): se e' compilata passa solo quello che
  vi compare, ed e' l'unica deroga per una porta di sistema. L'allowlist e'
  politica di sistema: si legge sempre dalla configurazione globale, mai da
  `strutture_config`, cosi' l'admin di struttura non puo' allargarla.
  Il controllo scatta due volte, sul salvataggio e sull'uso: le rotte di prova
  (`/strutture/<id>/config/test-ai` e `/admin/configurazione/test-ai`) rispondono
  400 e registrano il rifiuto in `log_attivita` senza scrivere nulla in
  configurazione, mentre `_fetch_local_models()`, `_call_openai_compatible()` e
  `check_ai_configured()` rivalidano al momento della chiamata — un indirizzo
  arrivato per altre vie, per esempio da un ripristino, non diventa comunque una
  richiesta in uscita.

### Correzioni
- **Scheduler duplicato in sviluppo.** Con `debug=True` il reloader di Werkzeug
  tiene vivi due processi, e `init_scheduler()` viene chiamato prima di
  `app.run()`: lo scheduler partiva in tutti e due. Ogni ciclo — posta, backup,
  avvisi di scadenza — girava due volte, con lo stesso messaggio importato due
  volte e due email allo stesso destinatario. Ora `scheduler.deve_avviare_scheduler()`
  decide: fuori dal debug parte sempre, in debug solo nel processo che esegue
  davvero l'applicazione (`WERKZEUG_RUN_MAIN`). `run_production.py`, che non usa
  il reloader, non cambia; il messaggio di avvio dice quale dei due processi ha
  lo scheduler invece di dichiararlo attivo in entrambi.
- **L'API scriveva sul database a ogni chiamata.** Ogni richiesta autenticata
  aggiornava `api_tokens.ultimo_utilizzo`, anche le GET di sola lettura. SQLite
  serializza gli scrittori: un client che interroga `/api/v1/apparecchi` ogni
  pochi secondi apriva una transazione in scrittura altrettanto spesso, mettendo
  in coda l'importazione, lo scheduler e gli utenti del gestionale. Il timestamp
  serve a riconoscere i token abbandonati, non a contare le chiamate: ora si
  riscrive al massimo ogni cinque minuti, e il controllo si fa in memoria perche'
  anche un `UPDATE` che non aggiorna nessuna riga prende comunque il lock.
- **Allegati degli impianti fuori dalla cartella uploads.** Le rotte di scarico
  ed eliminazione dei documenti e dei verbali componevano il percorso unendo
  `UPLOADS_PATH` al valore del database senza verificare dove finisse, mentre
  apparecchi, manutenzioni e verifiche lo fanno da tempo. Un `filepath` che
  risale portava `send_file` a servire, e `os.remove` a cancellare, un file
  qualsiasi del server. Oggi quel valore lo scrive il programma, ma le stesse
  righe vengono ripercorse dopo un ripristino o un'importazione da un'altra
  installazione, dove il valore non l'abbiamo scritto noi. Ora tutte e tre le
  rotte passano da `impianti._percorso_allegato()`, che risolve il percorso e
  rifiuta quello che esce da `uploads`.

### Test
- Nuovo `tests/test_ssrf_ai_locale.py` (67 test): gli schemi diversi da HTTP(S),
  le credenziali nell'URL, ognuna delle reti vietate compresa quella mascherata
  da IPv6, il nome che risolve sui metadata, il nome con piu' record A di cui uno
  solo vietato, le porte di sistema, tutte le forme dell'allowlist e le due rotte
  di prova che rifiutano con 400 senza lasciare nulla in `strutture_config`.
- Nuovo `tests/test_audit_residui.py` (30 test): la tabella di verita' della
  guardia sul reloader, la soglia dei cinque minuti sul timestamp del token con
  la verifica sul database vero attraverso l'API, e i percorsi che escono da
  `uploads` respinti sia dalla funzione sia dalle rotte — compreso il file
  esterno che l'eliminazione non deve toccare.

---

## [2.8.1] - 2026-08-28

Seguito della 2.8.0: le correzioni dell'audit ora hanno i test di regressione
che mancavano, piu' quattro difetti che la revisione della copertura ha fatto
emergere. Nessun cambio di schema — `PRAGMA user_version` resta 271.

### Sicurezza
- **Operazioni globali riservate al superadmin.** `operazione_globale_required`
  concedeva l'accesso a qualunque `admin`: l'amministratore di una struttura
  poteva scaricare il backup, ripristinarlo e leggere la configurazione globale,
  cioe' i dati e le credenziali di tutti gli altri tenant. Ora passa il solo
  superadmin. Fa eccezione l'installazione a struttura singola, dove `seed.py`
  non crea nessun superadmin e "globale" coincide con "la mia struttura": li'
  l'admin conserva l'accesso. Le strutture si contano tutte, anche quelle
  disattivate, perche' i loro dati restano nel database.
- **Formule nei fogli Excel esportati.** Descrizioni, ubicazioni e note le
  scrivono gli utenti, i report li apre qualcun altro: una cella che inizia per
  `=`, `+`, `-`, `@`, TAB o CR viene eseguita da Excel e LibreOffice. Ogni
  valore passa ora da `export_service.cella_sicura()`, che antepone un apostrofo
  alle sole stringhe a rischio; numeri e date restano numeri e date.

### Correzioni
- **Verbali email bruciati da un errore di elaborazione.** La posta si leggeva
  con `FETCH RFC822`, che marca `\Seen` da solo. Un'eccezione a meta' lavoro
  lasciava il messaggio letto e la ricerca successiva, che e' su `UNSEEN`, non lo
  ritrovava piu': il verbale era perso senza traccia in coda. Ora si legge con
  `BODY.PEEK[]`, un FETCH fallito o incompleto solleva, e il flag di lettura lo
  mette il chiamante solo dopo un giro andato a buon fine.
- **Il launcher apriva sempre la porta 5000.** `launcher.pyw` leggeva soltanto
  `config.json`, ma dalla 2.6 `port` e `app_name` stanno in
  `config.local.json`. Ora fonde i due file, con il locale che vince, come fa
  `load_config()` in `app.py`.

### Test
- Nuovo `tests/test_hardening_audit.py` (29 test) sui quattro punti sopra: i
  ruoli ammessi alle operazioni globali nelle due modalita' di installazione,
  il FETCH che non tocca il flag di lettura, la neutralizzazione delle formule
  fino al foglio scritto, e la porta letta dal launcher.
- La suite completa e' a 597 test.

---

## [2.8.0] - 2026-08-28

Release di correzione: un audit della codebase ha trovato sedici difetti, in
larga parte punti in cui il codice riscriveva a mano uno scope che
l'applicazione ha gia' pronto e fail-closed. La regola applicata ovunque e'
quella di `models.filtro_divisione()`: in un'applicazione multi-tenant
l'assenza di scope significa "nessun dato", mai "tutti i dati".

### Sicurezza
- **Dashboard senza filtro per l'admin senza struttura attiva.** La rotta `/`
  riscriveva lo scope inline e il ramo "admin, nessuna struttura" cadeva su una
  clausola vuota: conteggi, scadenze e ultimi interventi erano quelli di tutte
  le strutture. Ora usa `filtro_divisione()`, unica fonte dello scope.
- **Badge scadenze in `auth.py`** aveva lo stesso ramo scoperto: rivelava il
  volume di lavoro degli altri tenant. Senza scope non si conta nulla.
- **Elenchi e ricerche degli import** (`import_bp.py`) cadevano su una query
  senza filtro quando lo scope mancava. Introdotto `_scope_import()`.
- **`/uploads/<path>`**: i file senza il prefisso `strutture/<id>/` — quelli
  delle installazioni precedenti alla 2.5, della modalita' single-struttura e
  di ogni `upload_subdir()` con `struttura_id` a None — venivano serviti a
  qualunque utente autenticato. Ora `models.strutture_proprietarie_file()`
  risale al proprietario dalla riga che referenzia il file; un file che nessuna
  riga referenzia viene negato.
- **Pagina sicurezza / sblocco IP** (`admin.py`) era `@admin_required`, ma
  `login_attempts` e' una tabella globale: un admin di struttura leggeva IP ed
  email di chi tenta l'accesso alle altre. Ora `@operazione_globale_required`.
- **Import email senza struttura attribuibile.** Con IMAP globale e piu'
  strutture attive il monitor proseguiva con `struttura_id` a None e
  `_find_apparecchio()` cercava la matricola su tutto il database: manutenzioni
  e verbali potevano finire sull'apparecchio di un'altra struttura. Ora
  l'import si sospende e lo dice nel log; la ricerca per matricola senza scope
  non restituisce nulla.
- **Token API in chiaro dentro il cookie di sessione.** Il segreto appena
  creato viaggiava in un `flash()` — quindi nel cookie firmato ma non cifrato,
  nella cronologia del browser e nei log di ogni proxy. Ora esiste solo nel
  corpo della risposta che lo mostra.
- **Login su struttura disattivata.** L'accesso riusciva lo stesso e l'utente
  si ritrovava con `g.struttura_id` a None, che diverse rotte leggevano come
  "nessun filtro". Ora viene rifiutato con un messaggio esplicito.

### Corretto
- **Task dello scheduler in loop.** `last_run` veniva aggiornato dopo la
  chiamata: un task che sollevava un'eccezione veniva ritentato ogni 30 secondi
  per sempre, riempiendo il log e, per il controllo email, ribussando all'IMAP
  di continuo. Ora `last_run` si aggiorna comunque.
- **Avvisi scadenza e backup settimanale legati all'ora esatta.** Entrambi i
  controlli confrontavano `now.hour ==` su un task che gira ogni 3600 secondi
  *di orologio*: il timer deriva, quindi la finestra poteva essere colpita due
  volte (digest doppio) o saltata del tutto (nessun avviso, nessun backup per
  una settimana). Ora si risponde a una domanda indipendente dall'istante del
  controllo — "il momento di questo periodo e' passato, e ho gia' agito?" — con
  la risposta persistita: `strutture_config.ultimo_avviso_scadenze` per i
  digest, la data del backup piu' recente su disco per i backup. Un riavvio non
  provoca piu' un doppio invio, e un'applicazione spenta la domenica recupera
  il backup nei giorni successivi.
- **Piano di manutenzione duplicato.** `applica_catalogo()` filtrava le voci
  gia' presenti nella rotta chiamante, non nel servizio: un doppio invio del
  modulo (o due schede aperte) duplicava le scadenze, e da li' ogni avviso
  partiva due volte. Il controllo e' ora dentro il servizio.
- **Paginazione API senza limiti.** `?per_page=-1` arrivava a SQLite come
  `LIMIT -1`, cioe' nessun limite, e `?page=0` dava un OFFSET negativo. Pagina
  e dimensione sono ora riportate dentro limiti sensati (max 200 per pagina).
- **`POST /api/v1/manutenzioni`** rispondeva 500 invece che 400 su `costo` o
  `periodicita_giorni` non numerici o negativi. Le scritture via API finiscono
  ora anche nel registro attivita'.

### Modificato
- I dati dei grafici della dashboard passano al template come oggetti e
  vengono resi con `|tojson` invece che con `json.dumps()` piu' `|safe` dentro
  una stringa JavaScript fra apici: un valore proveniente dal database non puo'
  piu' chiudere il tag `<script>`.

### Test
- `tests/test_schema_impianti_sync.py`: verifica che il DDL degli impianti in
  `schema.sql` e quello in `schema_impianti.DDL_IMPIANTI` creino gli stessi
  oggetti con lo stesso testo. Le due copie servono percorsi diversi
  (installazione nuova / migrazione) e una divergenza sulla vista
  `prossime_scadenze_impianti` resterebbe invisibile fino allo scadenzario.

---

## [2.7.1] - 2026-08-28

### Corretto
- **Versione dichiarata dal database.** `apply_schema_updates()` scriveva
  `PRAGMA user_version` solo sui database nati prima dell'introduzione del
  versioning: un'installazione aggiornata riceveva le tabelle impianti ma
  continuava a dichiararsi `200`, mentre un'installazione nuova partiva da
  `schema.sql` con il numero corrente. Stesso schema, numero diverso — e quel
  numero e' letto da `manutenzione.py`, `migrate.py` e
  `importa_installazione.py`. Ora la versione viene allineata a `271` a ogni
  avvio, ma solo se le tabelle impianti esistono davvero e solo verso l'alto:
  un database piu' recente non viene retrocesso da un'installazione rimasta
  indietro.
- **`migrate.py` non conosceva la 2.7.** Il registro delle migrazioni si
  fermava alla v2.3: su un database senza impianti lo strumento rispondeva
  "nessuna migrazione necessaria". L'avvio di Flask creava comunque le
  tabelle, quindi nessun dato mancava, ma il report era falso proprio dove lo
  si consulta — prima di aggiornare. Aggiunta la voce `v2.7`.

### Modificato
- Il DDL delle tabelle impianti vive ora in `schema_impianti.py`, importato
  sia da `models.apply_schema_updates()` sia da `migrate.py`. Il modulo non
  importa Flask: e' cio' che continua a permettere a `migrate.py --db` di
  puntare a un'altra installazione.

---

## [2.7.0] - 2026-08-27

### Aggiunto
- **Gestione impianti.** Accanto agli apparecchi elettromedicali la struttura
  puo' ora tenere il registro dei propri impianti (elettrico, antincendio,
  gas medicali, elevatori, climatizzazione...). Ogni impianto appartiene a una
  divisione, ha un'anagrafica, i componenti che lo compongono, la
  documentazione (dichiarazioni di conformita', certificati, libretti,
  planimetrie) con i dati dell'emittente, un piano di manutenzione e lo
  storico degli interventi. Nuovo blueprint `impianti.py` sotto `/impianti`,
  servizio `impianti_service.py`, sette tabelle nuove (`manutentori`,
  `impianti`, `impianti_componenti`, `impianti_documenti`,
  `impianti_scadenze`, `impianti_interventi`, `impianti_avvisi_inviati`) e la
  vista `prossime_scadenze_impianti`.
- **Catalogo delle periodicita' standard** (`impianti_catalogo.py`): creando un
  impianto si propongono le scadenze di legge del suo tipo (con riferimento
  normativo e periodicita'), da applicare in blocco o una alla volta. Il
  catalogo e' un suggerimento iniziale: modificarlo non riscrive i piani gia'
  in essere, e non ripropone le voci che sono state sospese.
- **Registrazione degli interventi con verbale.** Chiudere un intervento con
  esito positivo su una scadenza ne sposta in avanti la data secondo la
  periodicita'; il PDF del verbale resta allegato all'intervento.
- **Anagrafica manutentori** per struttura, agganciabile all'impianto e al
  singolo intervento.
- **Scadenzario unificato.** `/scadenzario` mostra insieme le scadenze degli
  apparecchi e quelle degli impianti, con il filtro `origine`
  (tutto / apparecchi / impianti); i contatori della dashboard e i badge
  tengono conto di entrambe le origini.
- **Libretto dell'impianto in PDF**: anagrafica, componenti, documentazione,
  piano di manutenzione e storico degli interventi in un unico documento
  scaricabile. Il report PDF periodico include la sezione degli impianti in
  scadenza.
- **Avvisi di scadenza degli impianti** via email, con soglie di preavviso e
  cascata dei destinatari (manutentore, indirizzi aggiuntivi della scadenza,
  referenti della struttura): un invio per indirizzo, senza doppioni grazie a
  `impianti_avvisi_inviati`, e disattivabili per struttura
  (`avvisi_impianti_attivi`). Le scadenze degli impianti compaiono anche nel
  digest giornaliero.

### Modificato
- **Perimetro della struttura.** Esportazione e cancellazione di una struttura
  comprendono impianti, componenti, documenti, scadenze, interventi e
  manutentori; il riepilogo `ESPORTAZIONE.txt` li elenca.
- **`importa_installazione.py`** importa anche le tabelle degli impianti, con
  i relativi allegati (`uploads/strutture/<id>/impianti/`) e la rimappatura
  delle chiavi esterne fra impianto, componente, scadenza, intervento e
  manutentore. Come `sessioni` e `login_attempts`, `impianti_avvisi_inviati`
  non viene importata: gli avvisi gia' partiti appartengono al deployment di
  origine.
- `PRAGMA user_version` 200 -> 270.

### Corretto
- **La cancellazione di una struttura falliva se i suoi impianti erano
  firmati.** `impianti.created_by`, `impianti.updated_by`,
  `impianti_documenti.uploaded_by` e `impianti_interventi.created_by` non
  hanno `ON DELETE`, e la rimozione cancella gli utenti prima della struttura:
  quando la cascata avrebbe portato via gli impianti, l'utente era gia'
  sparito e il vincolo saltava. Ora quelle colonne vengono azzerate insieme
  agli altri riferimenti utente. Di riflesso, il conteggio dei riferimenti
  mostrato prima di cancellare un utente comprende anche gli impianti.
- **L'esportazione dello scadenzario ignorava la struttura**: il file usciva
  con le scadenze di tutte le strutture.

---

## [2.6.4] - 2026-08-25

### Corretto
- **Il registro attivita' era vuoto per l'admin di struttura.** Le voci
  venivano scritte con `struttura_id` NULL, e `/admin/log-attivita` filtra per
  struttura per chiunque non sia superadmin: il registro c'era, pieno, e non
  lo vedeva nessuno tranne il superadmin. Ora `log_attivita()` deduce la
  struttura dalla richiesta in corso; le operazioni davvero globali (backup,
  ripristino, configurazione di sistema, tecnici) passano `struttura_id=None`
  in modo esplicito, cosi' non finiscono attribuite alla struttura che un
  superadmin sta momentaneamente impersonando.
- **Gli allegati delle email stavano fuori dal perimetro della struttura.**
  Sostavano in `uploads/email/`, mentre `/uploads/<percorso>` sa isolare per
  struttura soltanto i percorsi che iniziano per `strutture/`. Ora passano da
  `upload_subdir()` come tutti gli altri file.
- **Una manutenzione creata via API compariva dal nulla.**
  `POST /api/v1/manutenzioni` scriveva senza lasciare traccia nel registro
  attivita'. Ora la voce c'e', con il nome del token nei dettagli e
  `utente_id` vuoto: l'autore e' un token, non una persona.
- **Un'email si poteva perdere.** La lettura IMAP marcava il messaggio come
  gia' letto nell'atto stesso di scaricarlo: se l'elaborazione falliva a
  meta', il messaggio restava letto e non veniva piu' ripreso. Ora si scarica
  senza marcare (`BODY.PEEK[]`) e il flag si mette solo dopo che
  l'elaborazione e' andata a buon fine.
- **Il login rispondeva 500 su un'installazione migrata da Werkzeug 2.**
  `check_password_hash` solleva un'eccezione sulle impronte in formati che non
  sa piu' verificare; ora viene intercettata e l'accesso viene rifiutato con
  il messaggio normale, annotando nel log il metodo incriminato. L'impronta va
  comunque rigenerata (`manutenzione.py utenti azzera`): quell'utente non puo'
  entrare in nessun modo.
- **`config.json` non veniva creato da nessuno.** Non e' in git e nessuna
  procedura lo scriveva: la prima esecuzione su un'installazione pulita
  falliva. Ora `load_config()` lo crea da `config.example.json`.

### Aggiunto
- `tests/test_log_attivita.py`: il registro di un'operazione ordinaria deve
  tornare nella pagina dell'admin della sua struttura e in nessun'altra.

## [2.6.3] - 2026-08-20

### Aggiunto
- `manutenzione.py`, strumento unificato a riga di comando. Senza argomenti
  fotografa l'installazione, ne diagnostica i problemi e apre un menu; con un
  subcomando lavora senza presidio. `--db PERCORSO` permette di ispezionare
  un'installazione diversa da quella corrente.
- Diagnosi degli accessi: distingue i casi che il login riassume tutti in
  "credenziali non valide" -- indirizzo assente, utente disattivato, password
  diversa, blocco per tentativi ripetuti -- e riconosce le impronte in formati
  che Werkzeug 3 non sa piu' verificare, che fanno rispondere 500 invece di
  rifiutare.
- `manutenzione.py utenti azzera`: cancella gli utenti conservando apparecchi,
  manutenzioni, verifiche e documenti. Di predefinito lascia le righe come
  voci storiche e non tocca le colonne `*_by`; con `--definitivo` le rimuove.
  L'accesso di rimpiazzo nasce nella stessa transazione: l'operazione non puo'
  lasciare un'installazione senza nessuno che possa entrare.

### Modificato
- `crea_superadmin.py` non ha piu' una logica propria: richiama
  `manutenzione.py utenti superadmin`. Il comando resta invariato.
- `migrate.py`, `toggle_modalita.py` e `pulisci_uploads.py` sono invariati e
  continuano a funzionare come prima; lo strumento unificato li richiama.

## [2.6.2] - 2026-08-05

### Aggiunto

- **Cancellazione degli utenti.** Fino a ieri un utente si poteva solo disattivare, e la
  sua riga restava in elenco per sempre. Ora si cancella: l'account viene distrutto —
  password resa inutilizzabile, indirizzo liberato per un eventuale nuovo account della
  stessa persona, sessioni chiuse — ma **la riga resta come voce storica**, perche' otto
  colonne referenziano `utenti(id)` e su un registro di elettromedicali «chi ha inserito
  questo apparecchio» non deve sparire. La pagina di conferma dice **chi** si sta
  cancellando e **cosa resta** a suo nome, riga per riga.
- **Reset della password dalla schermata di accesso.** «Password dimenticata?» manda per
  email una temporanea valida 30 minuti, che al primo accesso obbliga a sceglierne una
  nuova. La temporanea vale **accanto** alla password attuale, non al suo posto: sulla
  pagina di accesso chiunque puo' digitare l'indirizzo di un collega, e sostituirgli la
  password sarebbe il modo di buttarlo fuori dal suo account. L'email lo dice
  esplicitamente a chi la riceve senza averla chiesta. Il collegamento compare solo se il
  server di posta e' configurato.
- **Fusione manuale di due schede.** «Fondi con…» nella scheda dell'apparecchio apre una
  ricerca e porta alla stessa pagina di confronto dell'elenco automatico. Serve alle
  coppie che nessun criterio accosta — `R-00015` e `INV/2019/887` sono la stessa macchina,
  ma nessun algoritmo puo' saperlo — che fino a ieri non erano fondibili affatto. La
  ricerca trova anche gli apparecchi **dismessi**, contrassegnandoli: e' il caso di chi si
  e' accorto del doppione e, invece di fondere, ne ha dismessa una delle due.
- **Il report PDF delle scadenze si puo' finalmente accendere.** Il codice c'era, completo,
  dalla 2.5: si attivava con una chiave di configurazione che nessun modulo e nessun
  template hanno mai scritto, quindi non e' mai stato raggiungibile. Ora gli avvisi di
  scadenza hanno un interruttore e un formato — elenco nel corpo dell'email, oppure report
  PDF allegato.

### Corretto

- **Il blocco anti-forza-bruta del login non e' mai scattato.** I tentativi falliti si
  contano su una finestra temporale che veniva calcolata con l'ora locale e confrontata
  con una colonna scritta in UTC da SQLite: su qualunque installazione a est di Greenwich
  una riga appena scritta risultava gia' fuori finestra, e il conteggio tornava sempre
  zero. Ne' il blocco per IP (5 tentativi in 15 minuti) ne' quello per indirizzo (10 in 30)
  hanno mai funzionato; l'unico freno era il secondo di attesa dopo ogni tentativo. Per lo
  stesso motivo la pagina Sicurezza mostrava sempre un elenco vuoto, e le sessioni
  duravano le ore configurate **piu'** lo scarto del fuso.
- **L'ultimo amministratore di una struttura non si perde piu' in nessun modo.** Cancellarlo
  era gia' vietato; ora lo sono anche disattivarlo e declassarlo a utente semplice, e le
  tre operazioni contano allo stesso modo — solo gli amministratori **attivi**. Prima un
  amministratore disattivato contava come superstite, e bastava a lasciare una struttura
  senza nessuno in grado di entrarci.
- **Non ci si puo' piu' disattivare o declassare da soli** dal modulo di modifica utente,
  e l'operatore viene avvisato di cosa e' stato ignorato invece di ricevere un «Utente
  aggiornato» che non dice la verita'. Per l'unico superadmin — o l'unico admin di
  un'installazione a struttura singola — era un blocco totale rimediabile solo da riga di
  comando.
- **Cancellare un tecnico** non restituisce piu' un errore 500, e l'autore resta sulle
  schede che aveva inserito.
- **I tecnici si gestiscono solo dalla loro pagina**: il modulo generico degli utenti li
  rifiuta, cosi' come rifiuta un utente gia' cancellato.

### Modificato

- **Il server di posta e' unico e di sistema.** Ogni struttura poteva averne uno proprio,
  credenziali comprese: significava moltiplicare le password da tenere aggiornate e
  portarsele dietro in ogni archivio esportato. Alla struttura restano le preferenze — se
  vuole gli avvisi, in che formato, con che frequenza. Tutte le email partono dallo stesso
  mittente e **nominano la struttura** nell'oggetto e nel corpo. Le impostazioni del server
  presenti nelle strutture vengono cancellate alla prima partenza, password cifrata
  compresa; chi riceveva gli avvisi continua a riceverli.
- **La barra di navigazione mostra la struttura quando la divisione e' una sola.** Un menu
  con una voce sola non e' una scelta, e il nome che mostrava sembrava quello della
  struttura solo perche' la divisione predefinita nasce con lo stesso nome. Per un
  amministratore o un utente semplice, in che struttura stesse lavorando non era scritto da
  nessuna parte. Con una sola divisione l'ambito di amministratori e tecnici diventa quello
  di struttura, cosi' gli apparecchi delle divisioni **disattivate** restano visibili: erano
  raggiungibili solo con il comando «Tutte le divisioni», che spariva insieme al menu.
- **«Possibili duplicati» si e' spostato nell'elenco degli apparecchi**, accanto a «Nuovo
  apparecchio»: riguarda tutto il parco, e stava dentro la scheda di un singolo apparecchio.
- Il monitoraggio di una casella di posta per struttura compare nella configurazione
  **disabilitato**, in attesa di un'implementazione vera. Non ha una chiave di
  configurazione: un valore che niente puo' scrivere e' esattamente il difetto trovato con
  il report PDF.

### Note

- **Aggiornamento senza interventi manuali.** Le migrazioni girano alla prima partenza:
  aggiungono le colonne nuove su `utenti`, convertono le preferenze di posta e cancellano
  le impostazioni del server per struttura.
- La cancellazione di un utente **non e' reversibile** e non restituisce la password: per
  rimettere in servizio la stessa persona si crea un account nuovo con lo stesso indirizzo.
- Il reset della password richiede un server SMTP configurato. Senza, il collegamento non
  compare affatto e nel log resta scritto perche'.
- Questa versione introduce la suite di test automatici del progetto: 391 test.

---

## [2.6.1] - 2026-07-31

### Aggiunto

- **Fusione di apparecchi duplicati.** Lo stesso apparecchio fisico registrato due
  volte — `R-00015` e `R00015`, `MON-1` e `MON-l` — si incontra dopo un import da
  documenti diversi o un inserimento manuale in due reparti. Tenerne due schede
  spezza lo storico e falsa lo scadenzario, perche' la vista `prossime_scadenze`
  tiene l'ultimo record per apparecchio e ne vede due; cancellarne una perde i dati
  che solo quella aveva. Ora si fondono: manutenzioni, verifiche, documenti e
  accessori confluiscono sulla scheda che sopravvive, che **conserva il proprio id**
  perche' i QR code gia' stampati e attaccati sull'apparecchio restino validi.
- **Elenco dei possibili duplicati** (`/apparecchi/duplicati`), con il criterio che
  ha proposto ogni coppia: matricola identica a meno di trattini e maiuscole, una
  matricola contenuta nell'altra, oppure stesso modello e ubicazione con matricole
  che differiscono per un carattere. Sono proposte, non certezze: due macchine
  gemelle acquistate insieme hanno la stessa forma di un errore di battitura, e
  nessun criterio automatico puo' distinguerle — per questo si confronta prima di
  fondere.
- Nella pagina di confronto si sceglie quale scheda sopravvive e, per ogni campo
  diverso, quale valore tenere. E' preselezionato quello della scheda principale,
  **tranne dove e' vuoto e l'altra ha un valore**: nel caso comune basta confermare,
  e non si perde il dato che solo la scheda scartata aveva. Gli interventi
  confluiscono tutti; scartarne uno e' una scelta esplicita, e la riga dice se solo
  quella copia ha il verbale allegato.
- La fusione e' **definitiva** e non si annulla dall'interfaccia. Nel registro
  attivita' finisce la scheda cancellata campo per campo, cosi' ricostruirla a mano
  resta possibile.

### Note

- Riservata ad `admin`, `tecnico` e `superadmin`: la fusione cancella una scheda, e
  un `utente` non puo' nemmeno dismetterne una. Entrambe le schede devono essere
  accessibili all'operatore — nessuna fusione fra strutture diverse. (I tre ruoli
  ammessi vedono comunque tutte le divisioni della propria struttura, quindi
  un vincolo "ne' fra divisioni non assegnate" non si applica mai a loro: non
  esiste un ruolo che possa fondere ed essere limitato a una divisione.)
- Se i valori scelti facessero collidere la scheda risultante con un terzo apparecchio
  (`UNIQUE(struttura_id, modello, matricola)`), l'operazione viene rifiutata con un
  messaggio che nomina il terzo, invece di fallire con un errore di database.
- **Nessun file si sposta**: gli allegati stanno in `uploads/strutture/<id>/<tipo>/`,
  non in cartelle per apparecchio, quindi fondere due schede della stessa struttura
  cambia solo la riga che li referenzia.
- Lo **spostamento di un apparecchio fra strutture** resta da progettare: a differenza
  della fusione, li' i file si spostano davvero, perche' cambia il prefisso del
  percorso.
- **Limiti noti:**
  - L'elenco dei duplicati resta quadratico nel numero di apparecchi (i criteri
    `matricola_contenuta` e `matricola_distanza_uno` confrontano matricole diverse fra
    loro): su un parco di qualche migliaio di apparecchi si sente, misurato sulla rotta
    vera — circa 0.3s a 500 apparecchi, 1.8s a 1500, 5.9s a 3000.
  - Una scheda **dismessa** puo' comunque essere fusa raggiungendo l'URL di confronto a
    mano: l'elenco dei duplicati le esclude, ma la rotta di fusione non lo controlla.

---

## [2.6.0] - 2026-07-30

Release dedicata all'isolamento fra strutture e al ciclo di vita di una struttura.

### Corretto

- **Un admin o tecnico senza struttura attiva vedeva gli apparecchi di tutte le
  strutture.** `_get_divisione_filter()` restituiva "nessun filtro" invece di "nessun
  dato", in quattro copie divergenti (apparecchi, manutenzioni, verifiche, export). Lo
  stato si raggiungeva sia eliminando una struttura sia semplicemente disattivandola.
  Il caso piu' grave era l'esportazione: per un superadmin non impersonante
  restituiva davvero "nessun filtro", cioe' i dati di tutte le strutture; le altre tre
  rotte fallivano gia' chiuse (nessun risultato). Ora il filtro e' uno solo, in
  `models.py`, e l'assenza di scope significa nessun dato.
- Lo stesso difetto in `models.apparecchio_accessibile()`, il controllo che protegge i
  download degli allegati.
- **Lo stesso difetto in nove rotte per singolo record (dodici query) — e li' si poteva
  anche scrivere e cancellare.** Le rotte di dettaglio, modifica, dismissione, caricamento
  foto e documenti di un apparecchio, e di modifica ed eliminazione di manutenzioni e
  verifiche, avevano ciascuna la propria copia del controllo, scritta come
  `AND (struttura_id = ? OR ? IS NULL)`: senza struttura attiva la condizione era vera
  per qualunque riga di qualunque struttura, e il controllo di divisione che seguiva
  escludeva esplicitamente i ruoli `admin`, `superadmin` e `tecnico`. Non serviva
  alcuno stato anomalo per arrivarci: **un tecnico assegnato a piu' strutture, nei
  minuti fra il login e la scelta della struttura, poteva leggere e dismettere
  apparecchi di una struttura a cui non era assegnato**, ed eliminare manutenzioni e
  verifiche altrui. Un admin la cui struttura fosse stata disattivata poteva fare
  altrettanto. Ora tutte passano da `apparecchio_accessibile()`, che era gia' l'unico
  posto in cui la regola andava scritta. I due caricamenti — foto e documenti — il
  controllo di divisione non l'avevano affatto, nemmeno per gli utenti semplici: ora
  ce l'hanno, quindi un utente non puo' piu' allegare file a un apparecchio di una
  divisione che non gli e' assegnata, pur restando nella sua struttura.
- La stessa famiglia negli import: `import_bp.analizza()` saltava il controllo di
  divisione per il ruolo `admin` (che poteva cosi' attribuire un import alla divisione
  di un'altra struttura, file compreso), passava al thread di analisi la struttura
  della sessione invece di quella dell'import, e l'apparecchio individuato
  automaticamente dall'AI veniva usato senza verificarne lo scope — mentre
  l'associazione scelta a mano accanto veniva verificata. Il risultato poteva essere
  una manutenzione di una struttura scritta su un apparecchio di un'altra.
- `utenti.struttura_id` passa da `ON DELETE SET NULL` a `RESTRICT`: una cancellazione
  diretta sul database non puo' piu' lasciare un admin o un utente senza struttura.
  Per chi ne aveva gia' una NULL (installazioni aggiornate da uno schema anteriore
  alla 2.6): se esiste esattamente una struttura attiva vengono assegnati a quella;
  se non ce n'e' nessuna restano cosi, con un avviso nel log; con due o piu'
  strutture attive vengono disattivati, segnalati anch'essi nel log.
- **L'archivio di una struttura conteneva il superadmin del deployment ed ogni
  tecnico, hash della password compreso, anche senza alcun rapporto con la
  struttura esportata.** `esporta_struttura` riusa la primitiva di cancellazione
  con il predicato invertito: quella lascia intenzionalmente fuori chi ha
  `struttura_id NULL` (superadmin e tecnici), perche' nella direzione
  cancellazione quell'account non deve sparire. Nella direzione esportazione
  significava che finiva nell'archivio consegnato a terzi. Ora l'esportazione
  toglie anche questi account dalla copia (`tecnici_strutture` segue in
  cascata): un archivio contiene solo gli utenti della struttura esportata,
  tecnici compresi, a prescindere da un'eventuale assegnazione.
- **L'archivio di una struttura conteneva le chiavi delle API AI e le credenziali
  SMTP del deployment in chiaro**, seminate in `strutture_config` da
  `strutture_bp.nuova()` per ogni struttura creata dall'interfaccia (o inserite
  dalla configurazione SMTP): sono dell'operatore del deployment, non della
  struttura, anche se la riga e' formalmente sua. Ora l'esportazione azzera dalla
  copia ogni chiave di `strutture_config` il cui nome contiene `api_key`,
  `password`, `token` o `secret` — per schema del nome, non un elenco delle
  chiavi note, cosi' una chiave futura vi rientra da sola.
- **Un'installazione promossa da single a multi-struttura con `toggle_modalita.py`**
  (che cambia solo il flag di configurazione, senza spostare gli allegati)
  produceva un archivio senza quegli allegati — il sottoalbero
  `uploads/strutture/<id>/` che l'esportazione copia non esiste ancora — e la
  pagina di conferma della cancellazione diceva "0 file allegati saranno
  cancellati" mentre le righe referenziavano ancora i verbali di manutenzione: la
  cancellazione che seguiva li perdeva per sempre, perche' l'unica copia
  (l'archivio) non li aveva mai avuti, e il messaggio finale indirizzava a
  `pulisci_uploads.py`, che li cancellava perche' non piu' referenziati da
  nessuna riga. Ora l'esportazione e la cancellazione si rifiutano (e la scheda
  non arriva nemmeno a mostrare la pagina di conferma) finche' quegli allegati
  non vengono spostati manualmente sotto `uploads/strutture/<id>/`. Un singolo
  riferimento incrociato a un'altra struttura (per esempio una risalita nel
  percorso) resta invece un'anomalia isolata di una riga, segnalata come prima
  senza bloccare l'operazione.
- `toggle_modalita.py` dichiarava "single-struttura" quando la chiave di
  configurazione mancava, mentre il resto del progetto (compreso il punto sopra)
  tratta l'assenza della chiave come "multi": uno strumento e l'applicazione
  potevano descrivere due modalita' diverse per la stessa installazione.

### Aggiunto

- **Scheda della struttura** (`/strutture/<id>`): conteggi, spazio occupato, utenti e
  tecnici assegnati. Riattivazione di una struttura disattivata dall'elenco.
- **Esportazione** di una struttura in un archivio con la forma di un'installazione,
  reimportabile con `importa_installazione.py`. Disponibile anche da sola, non solo
  come passaggio della cancellazione. Limite noto: il reimporto non ripristina il
  logo (`strutture.logo_path` e il relativo file) ne' lo storico import
  (`import_history`, dietro il flag opt-in `--con-import-history`) — i dati restano
  nell'archivio, solo non vengono riscritti automaticamente in questi due punti.
- **Cancellazione completa** di una struttura: apparecchi, manutenzioni, verifiche,
  documenti, accessori, import, divisioni, configurazione, token, utenti e allegati.
  Tre freni in serie: la struttura dev'essere gia' disattivata, l'archivio viene
  prodotto prima di toccare qualsiasi cosa, e il nome va scritto a mano. I tecnici
  sopravvivono, perdendo solo l'assegnazione. Il registro attivita' sopravvive,
  slegato dalla struttura. La cancellazione dei file segue le righe del database, non
  un `rmtree` dell'intero albero: un file gia' fuori dal perimetro della struttura
  (per esempio lasciato da un'importazione interrotta) non viene toccato e resta sul
  disco — per questo `pulisci_uploads.py`, qui sotto, fa parte di questa stessa
  release e non della prossima.
- **`pulisci_uploads.py`**: elenca i file sotto `uploads/` che nessuna riga del
  database referenzia. Elenca soltanto, salvo `--elimina` — che chiede comunque
  conferma e si rifiuta se il database non referenzia alcun percorso pur essendoci
  file sotto `uploads/`: e' il segno di un database vuoto o di un percorso
  configurato male, non di un'installazione senza allegati.

### Modificato

- Il logo precedente viene cancellato quando se ne carica uno nuovo, e
  `percorso_logo_struttura()` verifica che il percorso resti dentro `uploads/`.

- **L'avvio su un database non ancora migrato dice cosa fare.** Le migrazioni
  autonome (`migrate.py` e i singoli `migrate_v*.py`) restano una scelta
  dell'operatore — fanno un backup e possono rinominare colonne, quindi non vengono
  applicate da sole all'avvio. Ma finora, se non erano state eseguite, l'applicazione
  moriva in `init_db()` con `no such column: descrizione`, perche' `schema.sql` crea
  un indice su una colonna che `migrate_v1_2.py` deve ancora ottenere rinominando
  `codice_interno`. Un messaggio che non dice nulla, nel momento peggiore: ora
  l'errore nomina `python migrate.py --check` e rimanda al README. Nessun
  cambiamento su cosa riesce e cosa no.

### Limiti noti

- Il reimporto di un archivio non ripristina logo e storico import (vedi
  l'esportazione qui sopra).
- L'archivio di una struttura non contiene mai il superadmin ne' i tecnici (nemmeno
  quelli effettivamente assegnati): dopo un reimporto le assegnazioni vanno rifatte a
  mano dal nuovo deployment. Scelta deliberata (vedi il punto sopra): un tecnico e' un
  account condiviso fra strutture, non di proprieta' di una sola, e portarne l'hash
  della password fuori dal deployment per il rapporto di assegnazione — disponibile,
  non di proprieta' — non sembra un compromesso ragionevole.
- L'archivio di una struttura non contiene la configurazione sensibile (chiavi delle
  API AI, credenziali SMTP): va reinserita a mano dopo un reimporto.
- **Il travaso degli allegati di un'installazione promossa da single a multi resta da
  fare**: `toggle_modalita.py` cambia solo il flag. Fino a quando gli allegati non
  vengono spostati a mano sotto `uploads/strutture/<id>/`, l'esportazione e la
  cancellazione di quella struttura si rifiutano (vedi sopra) invece di procedere su
  un archivio incompleto.

Dove l'isolamento non arriva ancora — noto, misurato, non corretto in questa release:

- **`pulisci_uploads.py --elimina` cancella le pagine di un import in attesa di
  revisione.** Gli import multipagina salvano le pagine sotto `uploads/import/pages_*`
  e le referenziano da `import_preview.dati_estratti`, che non e' una colonna di
  percorso: lo strumento le dichiara orfane. Se poi si conferma quell'import, la
  manutenzione nasce senza verbale allegato, **senza errore e senza avviso**. Il PDF
  di partenza resta in `import_history`, quindi si recupera rifacendo l'import.
  Conviene chiudere gli import in sospeso prima di usare `--elimina`.
- **`email_monitor` puo' agganciare un verbale ricevuto via email all'apparecchio di
  un'altra struttura.** La ricerca parte con lo scope giusto, ma se dentro la struttura
  non trova nulla prosegue senza filtro; il risultato alimenta un inserimento
  automatico, senza revisione umana. E' il piu' insidioso dei tre perche' non c'e'
  nessuno a guardare.
- **Gli allegati sotto `uploads/import/` non sono isolati per struttura.** `/uploads/`
  sa proteggere solo i percorsi nella forma `strutture/<id>/...`: i documenti caricati
  per un import sono leggibili da qualunque utente autenticato, di qualunque struttura.
- **Un utente spostato da una struttura a un'altra lascia la propria email nel registro
  dell'archivio.** L'esportazione non annota piu' le identita' che rimuove (vedi sopra),
  ma la primitiva di cancellazione, che l'esportazione riusa per togliere le altre
  strutture, continua a farlo: un admin che ha lavorato sulla struttura A e oggi
  appartiene alla B lascia il proprio indirizzo nelle voci di registro della A. Il
  contenuto e' molto piu' debole del caso chiuso in questa release — e' l'indirizzo di
  chi quella struttura l'ha davvero amministrata, non di un estraneo — ma resta un dato
  personale che esce dal deployment.
- **`importa_installazione.py` assegna una struttura anche agli utenti `tecnico` che
  importa**, e non importa `tecnici_strutture`. Quel tecnico non riesce ad accedere
  finche' un admin non lo riassegna, e — avendo una struttura — verrebbe cancellato
  insieme ad essa, contro la garanzia che i tecnici sopravvivono. Non riguarda gli
  archivi prodotti da questa applicazione, che non contengono tecnici; riguarda
  l'assorbimento di un'installazione estranea.

---

## [2.5.2] - 2026-07-30

Release correttiva urgente, un solo difetto. Chi ha gia' installato la 2.5.x su un
database aggiornato non e' interessato; chi aggiorna da una versione anteriore alla
2.2 deve passare da qui.

> **Precisazione aggiunta il 30/07/2026.** Questa correzione riguarda la migrazione
> incrementale che `apply_schema_updates()` applica all'avvio. Non sostituisce le
> migrazioni autonome: un'installazione anteriore alla v2.0 va prima portata avanti
> con `python migrate.py` (che crea un backup e, fra le altre cose, rinomina
> `apparecchi.codice_interno` in `descrizione`), altrimenti l'avvio si interrompe
> prima di arrivare qui. Fino alla 2.6.0 lo faceva con un messaggio criptico.

### Corretto

- **La migrazione v2.2 svuotava la tabella `utenti`** partendo da uno schema anteriore
  alla 2.0. `INSERT INTO utenti SELECT ...` non nominava le colonne di destinazione:
  con una `utenti` vecchia che ha meno colonne della nuova (manca `struttura_id`)
  SQLite rifiuta l'inserimento, e siccome `ALTER TABLE RENAME` e `CREATE TABLE` sono
  DDL gia' in autocommit, il rollback del gestore d'errore non li annullava. Restava
  una `utenti` vuota con i dati reali in `utenti_old_v22`: l'applicazione si avviava
  regolarmente e nessuno riusciva piu' ad accedere, amministratori compresi.
  Quando invece i conteggi coincidevano per caso — una colonna aggiunta a mano
  nell'installazione di partenza al posto di `struttura_id` — l'inserimento riusciva
  disallineando i valori, e il contenuto di quella colonna finiva in `struttura_id`.
  Ora le colonne di destinazione sono nominate esplicitamente e l'elenco e' ridotto
  all'intersezione fra vecchia e nuova tabella, con le colonne scartate segnalate nel
  log invece di essere perse in silenzio.

  Se l'aggiornamento e' gia' stato tentato e la tabella `utenti_old_v22` esiste ancora
  nel database, i dati sono recuperabili: ripristinare il backup precedente
  all'aggiornamento e ripetere l'aggiornamento con questa versione.

---

## [2.5.1] - 2026-07-28

Release di rifinitura delle stampe: correzioni emerse dalla revisione finale del
branch 2.5 e dal primo uso sul campo. Nessuna modifica allo schema del database.

### Aggiunto

- **Descrizione dell'apparecchio** nelle stampe di inventario, PDF ed Excel. Marca,
  modello e matricola da soli non bastano a capire di che macchina si tratta per chi
  non conosce a memoria il parco installato.
- **Colonna Tipo** nel report che lo scheduler allega alle email. E' l'unico prospetto
  che elenca manutenzioni e verifiche insieme: senza, due scadenze dello stesso
  apparecchio risultano identiche tranne che nella data, e chi riceve l'email non puo'
  capire quale girare alla ditta di assistenza e quale allo studio di ingegneria.
- **Workflow GitHub Actions** per la review automatica delle pull request e per le
  menzioni `@claude` in issue e commenti.

### Modificato

- **Corpo delle tabelle a 8 pt** (righe da 5,5 mm) in tutti i prospetti e nel report
  email: quaranta apparecchi stanno in una pagina sola, contro i trentasette di prima,
  e resta larghezza per la colonna Descrizione senza stringere le altre.
- Il **logo della struttura** viene scalato in proporzione entro 40 mm di larghezza e
  15 di altezza, e la testata si sposta a destra. Prima era vincolata la sola altezza:
  un logo a banda usciva largo 150 mm, sopra il nome della struttura.
- La logica che decide l'ambito di una stampa (quale struttura, quali divisioni) vive
  ora in un solo punto, condiviso fra inventario e scadenze.

### Corretto

- Un **intervallo di date libero che parte nel passato** — "cosa scade in tutto il
  2026" — faceva comparire la stessa scadenza sia fra le scadute sia fra quelle in
  arrivo, con il totale in calce che la contava due volte.
- Il **report email** aveva due definizioni di "oggi": l'etichetta del periodo in ora
  locale, il confine delle query in UTC. Nella fascia notturna le due potevano indicare
  giorni diversi.

---

## [2.5.0] - 2026-07-28

### Aggiunto

- **Stampe** — quattro prospetti PDF pensati per il foglio A4: inventario generale,
  inventario di divisione, scadenze manutenzioni e scadenze verifiche. Ogni prospetto
  riporta marca, modello, matricola e ubicazione; l'inventario generale delle strutture
  multi-divisione e' raggruppato per reparto con i conteggi. Per admin, tecnico e
  superadmin l'inventario generale copre l'intera struttura, incluse le divisioni
  disattivate — a differenza dell'elenco a video, che le nasconde.
- **Periodo delle scadenze** a scelte rapide (30 giorni, 90 giorni, entro l'anno in corso
  o il prossimo) oppure con intervallo di date libero, che include entrambi gli estremi
  indicati. Le scadute compaiono sempre in testa, prima di quelle in arrivo.
- **`report_service.py`** — motore di stampa indipendente da Flask e dal database:
  riceve righe gia' filtrate e restituisce byte, quindi serve sia la stampa manuale sia
  il report che lo scheduler allega alle email.
- **Logo della struttura** nella testata dei prospetti, caricabile dalla configurazione.
- **Colonna di spunta** e **spazio per data e firma**, opzionali.
- **Versione Excel** di tutti e quattro i prospetti.
- **Prima rete di test automatici del progetto** (pytest): motore di stampa, normalizzazione
  dei caratteri, confini di visibilita' sulle rotte.

### Modificato

- Il report email dello scheduler ora usa lo stesso motore delle stampe manuali: il
  documento che arriva in posta e' identico a quello generato a mano, logo della
  struttura compreso, e resta un solo generatore da mantenere.
- Nuova colonna `strutture.logo_path` (migrazione idempotente).

---

## [2.4.0] - 2026-07-27

Release dedicata all'isolamento fra strutture, alla migrazione da installazioni
v1.x e a una serie di funzioni che risultavano rotte in esercizio. Tutte le
correzioni sono state verificate eseguendo l'applicazione, non solo per lettura
del codice.

### Aggiunto

- **`importa_installazione.py`** — strumento da riga di comando che assorbe
  un'altra installazione MedInventory in questa, come nuova struttura, allegati
  compresi. Pensato per far confluire un'installazione monostruttura già in
  esercizio dentro un deployment multi-struttura.
  - La sorgente non viene mai modificata: si legge uno snapshot preso con
    `sqlite3.backup()` da connessione read-only, coerente anche a installazione
    accesa.
  - Regge sorgenti di **versioni diverse**: le colonne si risolvono per
    introspezione più una mappa di rinomini noti (`codice_interno` →
    `descrizione`), le assenti prendono un default, le sconosciute vengono
    segnalate, i valori fuori dai vincoli `CHECK` normalizzati ed elencati.
  - `--dry-run` mostra il piano senza scrivere; backup automatico del database
    di destinazione prima della prima scrittura; import in transazione unica,
    con rimozione dei file copiati in caso di rollback.
  - Idempotente: ogni entità ha una chiave naturale, quindi una seconda
    esecuzione con `--in-struttura` non duplica nulla. Creare una struttura con
    un nome già esistente viene rifiutato, indicando le alternative.
  - Opzioni: `--struttura-nome`, `--in-struttura`, `--con-log`, `--con-config`,
    `--con-import-history`, `--senza-file`, `--senza-utenti`,
    `--reset-password`, `--se-esiste`, `--report`, `--target`, `--db`,
    `--uploads`.
- **`models.apparecchio_accessibile()`** — verifica in un punto solo struttura e
  divisione di un apparecchio, da usare prima di servire o scrivere qualsiasi
  cosa a esso collegata.
- **`auth.operazione_globale_required`** — decoratore per le operazioni che
  agiscono sull'intero database. Le installazioni a struttura singola mantengono
  l'accesso da parte dell'admin.
- **`import_history.struttura_id`** — colonna esplicita per l'isolamento degli
  import (migrazione idempotente con backfill).

### Sicurezza — isolamento fra strutture

- **Download accessibili da altre strutture**: documenti apparecchio, verbali di
  manutenzione, documenti di verifica e QR code venivano serviti conoscendo il
  solo id. Ora passano tutti da `apparecchio_accessibile()`. Il download dei
  documenti di verifica era anche privo del controllo di path traversal.
- **Import leggibili ed eseguibili da altre strutture**: le rotte di anteprima,
  stato, esecuzione e coda email non verificavano la proprietà del record. Ora
  passano da `get_import_in_scope()`. L'isolamento non poteva basarsi su
  `divisione_id`, che è NULL per gli import da email: da qui la nuova colonna
  `struttura_id`.
- **Elenchi non filtrati**: divisioni nell'import verifiche, abbinamento per
  matricola, e la tendina apparecchi mostrata all'admin includevano dati di
  tutte le strutture.
- **Override dal form non validati** per admin e superadmin: l'`apparecchio_id`
  scelto a mano ora viene verificato per ogni ruolo.
- **Operazioni globali esposte all'admin di struttura**: backup, download del
  backup, ripristino, azzeramento totale e parziale, configurazione globale e
  chiavi AI di default erano dietro `@admin_required`. Un admin di una struttura
  poteva scaricare o cancellare i dati di tutti gli altri.
- **Scritture fuori dalle divisioni assegnate**: un utente poteva creare o
  spostare record in reparti a cui non aveva accesso.
- **Allegati fuori dall'area isolata**: gli upload di import, verbali e verifiche
  generati dall'AI finivano in cartelle non scoped, mentre `/uploads/<path>` sa
  isolare solo il prefisso `strutture/<id>/`.

### Corretto

- **Migrazione v1.x → v2 che rendeva l'applicazione inutilizzabile.** SQLite
  ≥ 3.26 riscrive le foreign key delle tabelle figlie quando si rinomina il
  padre. Le migrazioni v2.1, v2.2 e v2.3 non usavano
  `PRAGMA legacy_alter_table`, così 12 riferimenti su 9 tabelle finivano a
  puntare a `utenti_old` / `divisioni_old`, eliminate subito dopo. Con
  `foreign_keys=ON` ogni INSERT falliva e il login restituiva 500
  (`no such table: main.utenti_old`). Aggiunta la protezione mancante e, in
  `models._ripara_fk_orfane()`, la riparazione automatica all'avvio per i
  database già migrati.
- **Statistiche mensili della dashboard che contavano tutto lo storico.** In una
  f-string il doppio segno di percentuale non viene consumato e arriva a SQLite
  come formato letterale, rendendo il confronto sempre vero: un mese con un solo
  intervento da 100 € riportava 1.099 €, e il grafico dei costi collassava in
  un'unica barra.
- **Cinque form che restituivano 400** per assenza del token CSRF: azzeramento
  totale e parziale del database, eliminazione manutenzione, eliminazione
  verifica, eliminazione divisione.
- **Digest scadenze mai inviato**: il task girava ogni 86400 secondi mentre la
  condizione richiede le 7:00, quindi si allineava all'ora di avvio
  dell'applicazione senza mai centrare la finestra.
- **Coda email invisibile in multi-struttura**: i verbali importati via IMAP
  venivano salvati senza struttura e non comparivano a nessuno.
- **Script da riga di comando in crash su Windows**: stampavano accenti e
  caratteri di riquadro senza forzare UTF-8 su stdout, con `UnicodeEncodeError`
  sotto cp1252 appena l'output veniva rediretto su file o log.
- **Struttura predefinita creata senza nome** dalla migrazione: le
  configurazioni reali contengono `structure_name` valorizzato a stringa vuota, e
  `config.get(chiave, default)` non ricade sul default in quel caso.
- **`PRAGMA user_version` fermo a 200** anche su database portati a v2.3: ora
  ogni migrazione allinea il proprio codice.
- **Filtro divisioni negli export** esteso a `tecnico` e `superadmin`.
- **`prossima_scadenza`** ora validata come data anche nel form manutenzioni.

### Modificato

- `requirements.txt` dichiara `httpx`, usato da `strutture_bp` e `admin` ma
  presente solo come dipendenza indiretta di `anthropic`.
- Rimosso `modalita_avanzata_required`, diventato inefficace da quando tutte le
  strutture sono in modalità avanzata.
- `.gitignore` esclude l'intera cartella `.claude/`.
- `CLAUDE.md` e `AGENTS.md` riscritti sullo stato reale del progetto: blueprint
  mancanti, i quattro ruoli, la separazione fra `config.json` e
  `config.local.json`, le regole di isolamento e il funzionamento dello
  strumento di importazione.

---

## [2.0.0] - 2026-04-03

### Aggiunto — Architettura multi-struttura (multi-tenant)

- **Tabella `strutture`** — gestione di strutture/clienti indipendenti con codice univoco, modalità operativa (`standard` / `ingegneria_clinica`), email notifiche e flag attiva.
- **Tabella `strutture_config`** — configurazione per-struttura (AI provider, SMTP, report) con fallback al config globale.
- **Ruolo `superadmin`** — accesso globale a tutte le strutture; può impersonare qualsiasi struttura tramite banner di impersonazione.
- **Impersonazione struttura** — il superadmin può operare nel contesto di una struttura specifica senza cambiare account.
- **Divisioni e utenti scoped** — ogni divisione e utente appartiene a una struttura; i dati sono completamente isolati tra strutture.
- **Flag `single_struttura`** in `config.json` — compatibilità backward con installazioni v1.x: disabilita UI multi-struttura e forza modalità `ingegneria_clinica`.

### Aggiunto — REST API

- **Blueprint `api_bp`** su `/api/v1` — 5 endpoint autenticati con Bearer token.
- **Tabella `api_tokens`** — token SHA-256 con scope `read` / `read write`, scadenza opzionale, log ultimo utilizzo.
- **Endpoint**: `GET /apparecchi`, `GET /apparecchi/<id>`, `GET /scadenze`, `GET /manutenzioni`, `POST /manutenzioni`.
- **UI gestione token** in Strutture → Config → Token API (solo superadmin).

### Aggiunto — Sicurezza

- **Rate limiting login** — blocco per IP dopo 5 tentativi falliti in 15 minuti; sbloccabile da admin in Amministrazione → Sicurezza.
- **Tabella `login_attempts`** — registrazione di ogni tentativo con IP, email ed esito.
- **`logout_ovunque`** — invalida tutte le sessioni attive della struttura corrente.
- **`@superadmin_required`**, **`@admin_struttura_required`**, **`@modalita_avanzata_required`** — tre nuovi decoratori di autorizzazione.

### Aggiunto — Modalità ingegneria clinica

- **QR code apparecchi** — generazione e download QR code con URL assoluto alla scheda apparecchio (`/apparecchi/<id>`).
- **Audit log avanzato** — filtri per utente, entità, intervallo date; export CSV; paginazione 50 voci.
- **Report PDF schedulati** — generazione automatica PDF scadenzario per struttura, inviato via email con frequenza configurabile (giornaliera/settimanale/mensile).

### Aggiunto — Scheduler

- **Task `report_schedulati`** — ogni ora verifica se inviare report PDF per-struttura.
- **`_invia_digest`** aggiornato per supporto per-struttura con SMTP e frequenza configurabili.
- **`_decrypt_smtp_password`** — helper centralizzato per decifratura password SMTP con Fernet/SHA-256.

### Modificato

- **`auth.py`**: `admin_required` accetta ora `('admin', 'superadmin')`; sessione arricchita con dati struttura.
- **`ai_service.py`**: `get_ai_config(struttura_id=None)` per config AI per-struttura con fallback globale.
- **`app.py`**: `APP_VERSION = "2.0.0"`; registra `strutture_bp` e `api_bp`; `inject_globals()` espone `g_struttura`, `g_struttura_modalita`, `single_struttura`, `strutture_list`.
- **`admin.py`**: aggiunta dashboard superadmin, pagina sicurezza IP, audit log con filtri struttura.

### Migrazione

- **`migrate_v2_0.py`** — aggiunge tabelle `strutture`, `strutture_config`, `api_tokens`, `login_attempts`; aggiunge colonna `struttura_id` a `divisioni`, `utenti`, `log_attivita`; crea struttura default per installazioni v1.x.

---

## [1.4.3] - 2026-03-29

### Modificato — Schema database

- **Vincolo UNIQUE rimosso dalla sola colonna `matricola`** (`schema.sql`, `migrate_v1_4.py`):
  apparecchi di modelli diversi possono condividere la stessa matricola (numero di serie del
  costruttore, non globalmente univoco). Il vincolo è stato spostato sulla coppia composita
  `UNIQUE(modello, matricola)`, che garantisce comunque l'unicità all'interno di uno stesso modello.
- **Validazione aggiornata** (`apparecchi.py`): il controllo di duplicato nel form ora verifica
  la combinazione `modello + matricola` anziché la sola matricola. Il messaggio di errore è stato
  aggiornato di conseguenza.
- **Migrazione** (`migrate_v1_4.py`): ricrea la tabella `apparecchi` con il nuovo vincolo,
  preservando tutti i dati e gli indici esistenti. Eseguire prima di avviare la nuova versione.

---

## [1.4.2] - 2026-03-28

### Corretto — Robustezza e affidabilità

- **Nessun handler HTTP per 404/403/413/500** (`app.py`): aggiunto set completo di error handler
  che restituisce una pagina standalone (`templates/errors/error.html`) senza dipendenza dal
  context processor. Previene le eccezioni non gestite che mostravano stack trace all'utente.
- **`session.permanent` senza `PERMANENT_SESSION_LIFETIME`** (`app.py`): aggiunto
  `PERMANENT_SESSION_LIFETIME = timedelta(hours=session_lifetime_hours)`. In precedenza Flask
  applicava la sua default (31 giorni) indipendentemente dal valore configurato.
- **Eccezioni DB silenziate in `query_one`, `query_all`, `execute`** (`models.py`): aggiunti
  blocchi `try/except` che registrano l'errore con logger prima di rilanciare l'eccezione.
  Permette di correlare errori di produzione ai log senza perdere il tracciato.
- **`sqlite3.connect()` senza timeout nell'email monitor** (`email_monitor.py`): aggiunti
  `timeout=10` a tutte le connessioni dirette aperte dal thread di monitoraggio email.
  Senza timeout, un lock DB poteva bloccare il thread scheduler indefinitamente.
- **Logging applicativo assente** (`app.py`): aggiunta funzione `_setup_logging()` che configura
  un `RotatingFileHandler` su `logs/medinventory.log` (5 MB × 5 file di backup). L'handler
  si attiva all'import del modulo prima della creazione dell'app.
- **`config.example.json` ancora alla versione 1.1.6**: aggiornato a 1.4.2.

---

## [1.4.1] - 2026-03-28

### Miglioramento — Import AI asincrono

- **Analisi AI non bloccante** (`import_bp.py`): l'operazione di import non occupa più
  un thread HTTP per 15–50 secondi. Il file viene salvato e il record `import_history`
  creato in ~1 secondo; l'elaborazione (classificazione + analisi AI + popolamento preview)
  prosegue in un thread daemon separato. Il browser viene reindirizzato a una pagina di
  attesa che fa polling ogni 2 secondi verso il nuovo endpoint `/import/<id>/stato`.
- **Pagina di attesa** (`templates/import/attendi.html`): nuovo template con spinner
  Bootstrap, barra di progresso animata e redirect automatico alla preview al termine.
  In caso di errore mostra il messaggio e un link per riprovare.
- **Cleanup import bloccati** (`models.py`): al riavvio del server, eventuali record
  `import_history` rimasti in stato `processing` vengono marcati automaticamente come
  `failed` (i thread vengono terminati allo shutdown).

### Miglioramento — Capacità server

- **Thread Waitress** (`run_production.py`): aumentati da 4 a 8. Combinato con l'import
  asincrono, consente di gestire più utenti simultanei senza che le operazioni AI
  monopolizzino il pool di thread HTTP.

---

## [1.4.0] - 2026-03-28

### Corretto — Sicurezza

- **Path traversal nel download documenti apparecchi** (`apparecchi.py`): aggiunta validazione
  `os.path.realpath` che verifica che il percorso risolto sia dentro la cartella `uploads/`
  prima di invocare `send_from_directory`. Previene accesso a file arbitrari dal DB.
- **Path traversal nelle operazioni backup** (`admin.py`): i tre endpoint
  `backup_scarica`, `backup_ripristina`, `backup_elimina` ora rifiutano qualunque filename
  contenga `/`, `\` o `..`, oltre al check `startswith`/`endswith` già presente.
- **Limite dimensione upload mancante** (`app.py`): aggiunto `MAX_CONTENT_LENGTH = 32 MB`
  alla configurazione Flask, che impedisce upload di file enormi.

### Corretto — Validazione input

- **Porta di rete accettava valori fuori range** (`apparecchi.py`): aggiunto controllo
  `1 <= porta <= 65535` dopo la conversione a intero.
- **Indirizzo IP accettava ottetti > 255** (`apparecchi.py`): sostituita regex `\d{1,3}` con
  `ipaddress.ip_address()` che valida correttamente sia IPv4 che IPv6.
- **Data intervento senza validazione formato** (`manutenzioni.py`): aggiunto
  `datetime.strptime(value, '%Y-%m-%d')` con messaggio di errore appropriato.
- **Data verifica senza validazione formato** (`verifiche.py`): stesso fix applicato.

### Corretto — Email e Scheduler

- **Thread scheduler bloccato su IMAP irraggiungibile** (`email_monitor.py`): aggiunto
  `timeout=30` alle istanze `IMAP4_SSL` e `IMAP4`. In precedenza un server IMAP che non
  rispondeva bloccava il thread del scheduler indefinitamente.

### Corretto — Backup

- **Nessun backup di sicurezza prima del ripristino** (`admin.py`): `backup_ripristina`
  ora chiama `create_backup()` sul DB corrente prima di sovrascriverlo con il ripristino.
  Il backup di sicurezza viene contato fuori dal numero di retention configurato.

### Corretto — Recovery schema DB

- **`import_preview` con FK rotta verso `_import_history_old`** (`models.py`): aggiunta
  funzione `_fix_import_tables()` chiamata a ogni avvio da `apply_schema_updates()`.
  Rileva automaticamente database con `import_history` mancante o `import_preview` con FK
  verso la tabella temporanea della migrazione v1.3.2. Corregge entrambe le condizioni
  senza intervento manuale.

---

## [1.3.4] - 2026-03-27

### Corretto — Sicurezza

- **Route `/uploads/` accessibile senza autenticazione**: qualunque utente non autenticato
  poteva scaricare verbali, foto e PDF indovinando il percorso. Aggiunto `@login_required`
  sulla route `uploaded_file` in `app.py`.
- **Controllo divisione mancante nelle route di modifica/eliminazione**: le route
  `apparecchi/modifica`, `manutenzioni/modifica`, `manutenzioni/elimina`,
  `verifiche/modifica`, `verifiche/elimina` non verificavano che l'utente avesse accesso
  alla divisione del record. Un utente non-admin poteva modificare o cancellare qualsiasi
  record indovinando l'ID. Aggiunto controllo `accessible_ids` su tutte le route. Le query
  di `modifica` sono state estese per includere `a.divisione_id`; le query di `elimina`
  ora usano un JOIN su `apparecchi`.

### Corretto — Vista `prossime_scadenze` (scadenzario)

- **Vista che restituiva tutte le manutenzioni invece dell'ultima**: il JOIN sulla vista
  `prossime_scadenze` non aveva un filtro sull'ultima manutenzione/verifica per tipo,
  producendo righe duplicate e date di scadenza errate. Aggiunta subquery correlata
  `ORDER BY data_intervento DESC LIMIT 1` per entrambi i branch (manutenzioni e verifiche).
- **Aggiornamento automatico della vista**: `apply_schema_updates()` in `models.py` esegue
  ora `DROP VIEW IF EXISTS prossime_scadenze` + `CREATE VIEW` al primo avvio, aggiornando
  i database esistenti senza migrazione manuale.

### Corretto — Logica filtro divisione

- **Badge navbar e stat dashboard mancanti per utenti non-admin senza divisione attiva**:
  il contatore delle scadenze in `auth.py` e la stat "scadenze attive" in `app.py` usavano
  una logica binaria (divisione specifica / tutto) che escludeva il caso utente non-admin
  con `divisione_attiva = None`. Corretto con la logica a tre rami coerente con gli altri
  blueprint.
- **Export scadenzario (Excel/PDF) ignorava il filtro divisione** per utenti non-admin con
  divisione attiva nulla. Corretto in `export_bp.py`.

### Corretto — Sistema di import AI

- **Classificazione AI con eccezione silenziosa**: `classify_document_type()` e
  `classify_document_type_from_pdf()` ingoiavano silenziosamente le eccezioni e restituivano
  sempre `'inventario'`, mascherando errori di rete o di configurazione AI. Le eccezioni
  propagano ora al chiamante.
- **Parsing classificazione AI non robusto**: aggiunto `_parse_classification_result()` che
  applica prima corrispondenza esatta poi substring fallback sui tre tipi validi.
- **Modello AI errato per verbali/verifiche**: `_process_verbali()` e `_process_verifiche()`
  usavano `ai_email_model` (Haiku) invece di `ai_import_model` (Sonnet). Corretto.
- **Matching matricola case-sensitive**: `_match_apparecchi()` non trovava corrispondenze
  se la matricola nel documento aveva capitalizzazione diversa dal database. Ora usa
  `LOWER()` su entrambi i lati.
- **`_execute_verbali` e `_execute_verifiche`**: corretti multipli bug di validazione:
  elementi con `_errore=True` ora scartati invece di crashare; `apparecchio_id` da form
  verificato contro le divisioni accessibili; `data_intervento`/`data_verifica` validati
  non vuoti; `tipo` normalizzato su `TIPI_VALIDI_MANUTENZIONE`, `esito` su
  `ESITI_VALIDI_VERIFICA`; `periodicita_giorni` convertito con `int(float(...))` per
  gestire valori come `"365.0"`; `prossima_scadenza` stringa vuota coerced a NULL.
- **`_execute_inventario` — match per `descrizione`**: `find_duplicates()` usava
  `match_type='esatto', confidence=1.0` per il match su `descrizione` nonostante il campo
  non sia più UNIQUE dalla v1.2.0. Corretto in `match_type='fuzzy', confidence=0.5`.
- **`analizza()` — divisione non validata**: `divisione_id` dal form non veniva convertito
  in intero né verificato contro le divisioni accessibili all'utente. Aggiunta validazione.
- **Conversione `costo` non sicura**: `float(data['costo'])` crashava su valori non numerici.
  Aggiunto try/except con fallback a `None`.

### Corretto — Monitor email

- **Default periodicità verifiche 365 invece di 730**: in `email_monitor.py` il valore di
  default per `periodicita_giorni` delle verifiche era 365 giorni (1 anno) invece dei 730
  richiesti (2 anni). Corretto.
- **Auto-calcolo `prossima_scadenza` verifiche non eseguito**: il calcolo automatico della
  data di scadenza era condizionato alla presenza di `periodicita_giorni` nell'output AI.
  Se il campo era null, la scadenza restava NULL anche con una data di verifica valida.
  Ora usa sempre il default 730 se `periodicita_giorni` manca.
- **`tipo` manutenzioni non normalizzato**: valori non validi restituiti dall'AI (es. `"repair"`)
  causavano violazione del CHECK constraint SQLite. Aggiunta normalizzazione verso
  `TIPI_VALIDI_MANUTENZIONE` con fallback `'preventiva'`.
- **`esito` verifiche non normalizzato**: stessa problematica per il campo `esito`. Aggiunta
  normalizzazione verso `ESITI_VALIDI_VERIFICA` con fallback `'positivo'`.

### Migliorato — Import inventario

- **Prompt AI inventario**: aggiunti tre nuovi campi estratti dall'AI: `codice_fornitore`,
  `garanzia_scadenza`, `contratto_manutenzione`.
- **INSERT nuovo apparecchio**: include ora `codice_fornitore`, `garanzia_scadenza`,
  `contratto_manutenzione` oltre ai campi già presenti.
- **UPDATE apparecchio esistente**: ora integra i campi mancanti con `COALESCE(campo, ?)`:
  `descrizione`, `anno_fabbricazione`, `classificazione`, `codice_fornitore`,
  `garanzia_scadenza`, `contratto_manutenzione`. I valori già presenti non vengono
  sovrascritti; quelli NULL vengono completati.

### Migliorato — Default verifiche

- **Default periodicità verifiche 365→730**: il prompt `VERIFICA_BATCH_SYSTEM_PROMPT` e il
  codice di `_execute_verifiche()` usavano 365 giorni (1 anno) come default per la
  periodicità. Allineati a 730 giorni (2 anni) come richiesto dalle normative IEC 62353.

### Migliorato — Affidabilità

- **Logging migrazioni schema**: le eccezioni in `apply_schema_updates()` ora producono un
  `logger.warning` invece di essere ingoiate silenziosamente.

---

## [1.3.3] - 2026-03-08

### Corretto

- **Bug salvataggio provider AI**: le chiavi `ai_provider`, `ai_local_base_url` e `ai_local_model`
  non erano incluse in `LOCAL_CONFIG_KEYS`, quindi venivano scartate al salvataggio di
  `config.local.json`. Selezionare un provider diverso da Anthropic non aveva effetto permanente.
- **Bug variabile `parsed_items` in `email_monitor.py`**: la variabile `parsed_items` era
  referenziata fuori dal branch manutenzioni dove era definita, causando un bug latente
  nel calcolo di `totale_righe` per il branch verifiche.
- **Code smell `'safe_name' in dir()`**: sostituito con inizializzazione esplicita a `None`
  e check diretto.

### Migliorato

- **Efficienza `_match_apparecchi()`**: sostituito N query individuali con una singola query
  batch `WHERE matricola IN (...)` per il matching degli apparecchi durante l'import.
- **Efficienza `email_queue()`**: consolidate 3 query `COUNT(*)` separate in una singola query
  con aggregazione condizionale.
- **Efficienza `email_monitor.py`**: refactoring N+1 connessioni DB nei loop di auto-import
  (verifiche e manutenzioni). Ora una singola connessione per branch con commit finale.
- **Riuso codice Fernet**: `admin.py` ora usa `get_fernet()` da `email_monitor` invece di
  duplicare la logica di derivazione chiave.
- **Riuso estrazione PDF**: `email_monitor.py` ora usa `extract_from_pdf()` da `ai_service`
  (rinominata da `_extract_from_pdf` a API pubblica) invece di reimplementare l'estrazione inline.
- **Helper `_find_apparecchio()`**: estratta funzione dedicata in `email_monitor.py` per
  eliminare la duplicazione della query di lookup matricola tra i due branch.
- **Helper `_parse_email_ai_response()`**: estratta funzione in `import_bp.py` per il parsing
  JSON delle risposte AI email, eliminando duplicazione tra `email_queue()` e `email_dettaglio()`.
- **Collision filename**: `_execute_verbali()` e `_execute_verifiche()` usano ora
  `batch_ts + index` per i nomi file, eliminando il rischio di sovrascrittura.

### Nota

- `APP_VERSION` in `app.py` era rimasto a `1.2.0`; corretto a `1.3.3`.

---

## [1.3.2] - 2026-03-07

### Aggiunto

- **Import unificato con classificazione AI**: il sistema di import ora classifica automaticamente
  il tipo di documento caricato (inventario, verbale di manutenzione, verifica di sicurezza
  elettrica) utilizzando un sistema ibrido euristico + AI.
- **Splitting automatico PDF multipagina**: per i verbali di manutenzione e le verifiche, i PDF
  multipagina vengono divisi automaticamente in singole pagine, ciascuna analizzata come documento
  separato. Le pagine vengono salvate come file individuali per l'allegamento ai record importati.
- **Import verbali di manutenzione**: il flusso di import ora supporta l'importazione diretta di
  verbali di manutenzione, creando record in `manutenzioni` con il PDF allegato come verbale.
- **Import verifiche da import unificato**: anche le verifiche di sicurezza elettrica possono
  essere importate dal flusso unificato, con allegamento automatico del PDF documento.
- **Classificazione per keyword + AI fallback** (`classify_document_type()`): analisi euristica
  con parole chiave specifiche per ogni tipo documento, con fallback alla classificazione AI
  per i casi ambigui.
- **Classificazione PDF scansionati** (`classify_document_type_from_pdf()`): classificazione
  nativa per PDF scansionati tramite Anthropic Claude.
- **Funzioni utilità PDF**: `split_pdf_pages()`, `get_pdf_page_count()`,
  `extract_text_from_pdf_page()` per manipolazione e analisi pagina per pagina.
- **Dipendenza `pypdf`**: aggiunta per la manipolazione (splitting) dei file PDF.
- **Preview multi-tipo**: la pagina di preview si adatta dinamicamente al tipo di documento,
  mostrando colonne specifiche (inventario: marca/modello/classe; verbale: data/tipo/esito;
  verifica: data/esito/periodicità). Per verbali e verifiche non matchati, dropdown per
  selezione manuale dell'apparecchio.
- **`CLASSIFICATION_SYSTEM_PROMPT`**: nuovo prompt di sistema per la classificazione AI.
- **Migrazione `migrate_v1_3_2.py`**: aggiornamento CHECK constraint su `import_history.tipo_import`
  per includere il nuovo valore `verbale_manutenzione`.

### Modificato

- **`import_bp.py`**: refactoring completo del flusso di import. La route `analizza()` ora
  classifica il documento prima dell'analisi, branching su helper dedicati per tipo
  (`_process_inventario()`, `_process_verbali()`, `_process_verifiche()`). La route `esegui()`
  gestisce l'importazione per tutti e tre i tipi (`_execute_inventario()`, `_execute_verbali()`,
  `_execute_verifiche()`).
- **`templates/import/upload.html`**: rinominato da "Import Inventario" a "Import Documenti"
  con descrizione aggiornata per il flusso unificato.
- **`templates/import/preview.html`**: template multi-tipo con layout condizionale per
  inventario, verbale e verifica.
- **`schema.sql`**: aggiornato CHECK constraint `import_history.tipo_import` con
  `verbale_manutenzione`.

---

## [1.3.1] - 2026-03-07

### Aggiunto

- **Supporto multi-provider AI**: oltre a Anthropic Claude, ora è possibile utilizzare modelli
  AI locali tramite **Ollama**, **LM Studio** o qualsiasi server **OpenAI-compatibile**.
  Configurabile dalla pagina Configurazione nel pannello admin.
- **Selezione provider AI** nel pannello Configurazione: dropdown con 4 opzioni (Anthropic Claude,
  Ollama, LM Studio, Altro OpenAI-compatibile). L'interfaccia si adatta dinamicamente mostrando
  i campi pertinenti al provider selezionato.
- **Caricamento modelli disponibili**: pulsante "Carica modelli" nel pannello Configurazione che
  interroga il server AI locale per elencare i modelli installati, con dropdown di selezione rapida.
- **Nuovi campi configurazione**: `ai_provider`, `ai_local_base_url`, `ai_local_model`.
- **`check_ai_configured()`**: funzione helper in `ai_service.py` che verifica la corretta
  configurazione del provider AI (chiave API per Anthropic, URL e modello per provider locali).
- **Fallback automatico PDF scansionati**: per i provider locali che non supportano l'analisi
  diretta di PDF, il sistema estrae prima il testo con pdfplumber e poi lo invia al modello AI.
  I PDF puramente scansionati (immagine) richiedono comunque Anthropic Claude.

### Modificato

- **`ai_service.py`**: refactoring completo con astrazione provider. Tutte le funzioni AI
  (`analyze_inventory_with_ai`, `parse_verbale_with_ai`, `analyze_verifiche_with_ai`, ecc.)
  ora accettano un parametro `config` opzionale e instradano automaticamente le chiamate
  al provider configurato.
- **`import_bp.py`**: usa `check_ai_configured()` al posto del controllo diretto della chiave API.
- **`verifiche.py`**: usa `check_ai_configured()` e passa `config` alle funzioni AI.
- **`email_monitor.py`**: propaga `app_config` a tutte le chiamate AI nella catena di elaborazione.
- **`admin.py`**: aggiunta gestione dei nuovi campi provider nel salvataggio configurazione.
- **`templates/admin/configurazione.html`**: interfaccia AI completamente riscritta con
  visibilità condizionale dei campi in base al provider selezionato, hint contestuali e
  caricamento dinamico dei modelli locali via fetch API.

---

## [1.3.0] - 2026-03-06

### Aggiunto

- **Verbale PDF allegato alle manutenzioni**: ogni manutenzione può ora avere un file PDF
  allegato (verbale dell'intervento). Upload tramite il form di creazione/modifica,
  download dalla scheda dettaglio apparecchio (colonna "Verb." nella tabella manutenzioni)
  e dal form di modifica.
- **Allegato automatico da email**: quando il monitor IMAP riceve un verbale di manutenzione
  via email, il PDF originale viene automaticamente allegato alla manutenzione creata
  (`verbale_path`), oltre a essere analizzato dall'AI per l'estrazione dei dati.
- **Route download verbale** (`GET /manutenzioni/<id>/verbale`): endpoint dedicato per
  scaricare il PDF del verbale allegato.
- **`migrate_v1_3.py`**: script di migrazione che aggiunge la colonna `verbale_path TEXT`
  alla tabella `manutenzioni` e crea la cartella `uploads/verbali/`.

### Schema database

- `manutenzioni.verbale_path TEXT` — percorso relativo al file PDF del verbale (nullable)

### Migrazione

```bash
python migrate_v1_3.py
```

---

## [1.2.0] - 2026-03-04

### Aggiunto

- **Campo `descrizione`**: sostituisce `codice_interno` (UNIQUE rimosso). Testo libero, nessun
  vincolo di unicità — lo stesso valore può essere assegnato a più apparecchi.
- **Stato `da_sostituire`**: nuovo valore nel CHECK di `apparecchi.stato`, con badge arancio
  dedicato (`badge-da_sostituire`). Gli apparecchi in questo stato rimangono visibili nello
  scadenzario (esclusi solo i `dismesso`).
- **Toggle "Dismessi"** nella barra filtri della lista apparecchi: interruttore Bootstrap
  (`mostra_dismessi=1`) che mostra/nasconde i dismessi preservando gli altri filtri attivi.
  Di default nascosti.
- **Accessori**: ogni apparecchio può avere zero o più accessori (tabella `accessori`).
  Ogni accessorio ha: `descrizione` (obbligatoria), `produttore`, `modello`, `matricola`.
  Sezione dedicata nel form di inserimento/modifica con righe aggiungibili/rimovibili
  dinamicamente via JavaScript. Visualizzazione in tabella nella scheda dettaglio.
  Eliminazione a cascata con l'apparecchio (`ON DELETE CASCADE`).
- **`migrate_v1_2.py`**: script di migrazione con backup automatico, rename-copy del schema
  `apparecchi`, ricreazione vista `prossime_scadenze`, creazione tabella `accessori`,
  integrity check post-migrazione.

### Modificato

- **Ricerca** in lista apparecchi: estesa al campo `descrizione` (oltre a matricola, marca,
  modello, ubicazione, fornitore).
- **Dropdown marca** in lista: ora include le marche dei dismessi quando il toggle è attivo.
- **Import AI** (`INVENTORY_SYSTEM_PROMPT`): campo `codice_interno` → `descrizione` nel prompt
  e nella duplicate detection.
- **Export Excel/PDF**: intestazione e dato della colonna `Cod. Interno` → `Descrizione`.
- **`static/css/style.css`**: aggiunta classe `.badge-da_sostituire` (arancio `#f97316`).

### Schema database

- `apparecchi.codice_interno TEXT UNIQUE` → `apparecchi.descrizione TEXT`
- `apparecchi.stato CHECK` esteso con `'da_sostituire'`
- Indice `idx_apparecchi_codice_interno` → `idx_apparecchi_descrizione`
- Vista `prossime_scadenze`: colonna `codice_interno` → `descrizione`
- Nuova tabella `accessori` con FK CASCADE su `apparecchi(id)`

### Migrazione

```bash
python migrate_v1_2.py
```

---

## [1.1.6] - 2026-02-25

### Aggiunto

- **`config.local.json`**: separazione della configurazione utente dal config di sistema.
  Contiene tutte le impostazioni personalizzabili (chiave API Anthropic, modelli AI, credenziali
  IMAP/SMTP, chiavi crittografiche, organizzazione, porta, ecc.). Non viene mai sovrascritto
  durante gli aggiornamenti.
- **`config.local.example.json`**: template per la creazione di `config.local.json` su nuove
  installazioni.
- **`config.json`** ridotto ai soli default di sistema (`version` + path database/upload/backup):
  ora è sicuro sovrascriverlo durante un aggiornamento senza perdere le impostazioni utente.
- **`.gitignore`**: creato con esclusione di `config.local.json` (credenziali), `venv/`,
  `data/`, `uploads/`, `backups/`, `logs/` e cache Python/OS.
- **Migrazione automatica**: al primo avvio dopo l'aggiornamento, se `config.local.json` non
  esiste, `load_config()` lo crea automaticamente migrando i campi utente dal vecchio
  `config.json` e generando le chiavi crittografiche se assenti.

### Modificato

- **`app.py` — `load_config()`**: carica `config.json` (base) e lo fonde con
  `config.local.json` (priorità alle impostazioni locali).
- **`app.py` — `save_config()`**: scrive esclusivamente su `config.local.json`; non modifica
  mai `config.json`.

---

## [1.1.5] - 2026-02-25

### Aggiunto

- **Paginazione HTMX corretta su Apparecchi, Manutenzioni e Verifiche**: i pulsanti di
  navigazione tra pagine (precedente, numerici, successivo) ora aggiornano correttamente
  sia le righe della tabella che il blocco paginazione. Il bug precedente lasciava invariato
  il footer con i numeri di pagina dopo ogni click. Fix tramite HTMX Out-of-Band swap
  (`hx-swap-oob`) nei partial `apparecchi_table.html`, `manutenzioni_table.html` e
  `verifiche_table.html`.
- **Frecce «/» e ellissi nella paginazione di Manutenzioni e Verifiche**: allineamento
  al comportamento già presente in Apparecchi (pulsanti precedente/successivo e `…` per
  liste con molte pagine).
- **Contatore totale risultati nel footer paginazione** di Manutenzioni e Verifiche
  (già presente in Apparecchi).

### Corretto

- **Import AI — risposta JSON troncata**: aumentato `max_tokens` da 4096 a 8192 in
  `analyze_inventory_with_ai()` per evitare troncamenti su inventari con molti apparecchi.
- **Import AI — markdown code fences**: aggiunta gestione esplicita del caso in cui Claude
  restituisce il JSON avvolto in ` ```json ... ``` `. Il parser ora estrae il contenuto
  prima di tentare il parsing.
- **Import AI — messaggio di errore JSON più diagnostico**: in caso di risposta non
  parseable, il messaggio flash include ora la lunghezza della risposta e i primi 200
  caratteri per facilitare il debug.
- **Import AI — mappatura colonna "Seriale" → matricola**: migliorato il system prompt
  di `INVENTORY_SYSTEM_PROMPT` con una sezione dedicata "REGOLE MAPPATURA COLONNE" che
  elenca tutte le varianti italiane/inglesi di "numero di serie" (Seriale, S/N, SN,
  Serial Number, ecc.) e distingue esplicitamente le colonne "Codice"/"Codice Interno"
  (→ `codice_interno`) dalle colonne seriale (→ `matricola`).
- **`setup.sh` — installazione dipendenze con spazi nel path**: il bootstrap pip ora usa
  `python -m pip` invece del binario `pip` direttamente, e aggiunge un controllo esplicito
  con tentativo di recupero via `ensurepip` se pip non è disponibile nel venv (problema
  frequente con Python 3.13 su alcune distribuzioni Ubuntu/Xubuntu).

---

## [1.1.4] - 2026-02-22

### Aggiunto

- **Supporto accesso remoto via Cloudflare Tunnel**: MedInventory è ora accessibile da internet
  in modo sicuro senza aprire porte sul router e senza IP pubblico fisso.
- **`CLOUDFLARE_TUNNEL.md`**: guida completa per la configurazione di Cloudflare Tunnel.
  Copre installazione di `cloudflared` su Windows e Linux, autenticazione, creazione tunnel,
  configurazione `config.yml` specifica per MedInventory (porta 5000), routing DNS,
  installazione come servizio (Windows SCM e Linux systemd), Cloudflare Access per
  autenticazione aggiuntiva, manutenzione e risoluzione problemi.
- **`DOCUMENTAZIONE.md`**: aggiunta sezione 15 "Accesso remoto — Cloudflare Tunnel" con
  schema del flusso, prerequisiti, link a `CLOUDFLARE_TUNNEL.md` e tabella comparativa
  tra le opzioni di accesso remoto disponibili.

### Modificato

- **`app.py` — `ProxyFix` middleware**: aggiunto `werkzeug.middleware.proxy_fix.ProxyFix`
  (`x_for=1, x_proto=1, x_host=1`) per correggere `request.remote_addr`, lo schema e l'host
  quando l'app è raggiunta tramite Cloudflare Tunnel, Nginx o qualsiasi reverse proxy.
  Senza questa modifica tutti gli accessi remoti venivano registrati nel log attività come
  `127.0.0.1` invece dell'IP reale del client.

---

## [1.1.3] - 2026-02-22

### Aggiunto

- **`setup.sh`**: equivalente Linux di `setup.bat`. Controlla Python 3.10+, crea il virtual
  environment, installa le dipendenze, esegue `seed.py` e mostra l'indirizzo IP locale al termine.
- **`install_service.sh`**: equivalente Linux di `install_service.bat`, usa **systemd** al posto
  di NSSM. Menu identico (8 opzioni), scelta dell'utente di esecuzione (utente corrente, root o
  utente specifico), creazione del file unit `/etc/systemd/system/medinventory.service`,
  verifica stato post-avvio con `systemctl is-active`, log tramite `journalctl` e file
  `logs/service_stderr.log`.

---

## [1.1.2] - 2026-02-22

### Aggiunto

- **Reset database completo** (`POST /admin/reset-database`): nuovo pulsante nella pagina
  Configurazione che cancella l'intero database, crea automaticamente un backup di sicurezza,
  ricrea lo schema da `schema.sql`, esegue il seed con utente admin e due divisioni di default,
  invalida la sessione corrente e reindirizza al login.
- **Reset database parziale** (`POST /admin/reset-parziale`): cancella solo i dati di inventario
  (apparecchi, manutenzioni, verifiche elettriche, documenti, storico import, configurazioni
  email, log attività) mantenendo utenti, divisioni e sessioni attive. Crea anch'esso un backup
  automatico prima dell'operazione.
- **Card "Zona Pericolosa"** nella pagina Configurazione con due pulsanti distinti (giallo per il
  reset parziale, rosso per il reset completo), ognuno con la descrizione dell'impatto.
- **Modal di conferma con campo di testo** per entrambe le operazioni: il pulsante di conferma
  rimane disabilitato finché l'utente non digita esattamente `RESET`.
- **Opzione 7 in `install_service.bat`** — "Mostra log errori": visualizza direttamente nel
  terminale il contenuto di `logs\service_stderr.log` senza dover aprire manualmente il file.
- **Verifica `waitress` in `install_service.bat`**: controllo preventivo che il pacchetto
  sia installato nel virtual environment prima di procedere con l'installazione del servizio.
- **Configurazione account di servizio in `install_service.bat`**: durante l'installazione,
  scelta tra `LocalSystem` (default) e un account utente specifico (`.\utente` o `DOMINIO\utente`)
  per risolvere i problemi di permessi su cartelle utente e unità di rete.
- **Verifica stato reale dopo l'avvio in `install_service.bat`**: dopo `nssm start`, il bat
  attende 4 secondi e usa `sc query` per verificare se il servizio è effettivamente in esecuzione,
  mostrando un messaggio di errore con il percorso del log in caso di fallimento.
- **Controllo servizio già installato in `install_service.bat`**: avviso esplicito se il servizio
  è già presente, evitando installazioni duplicate.

### Corretto

- **`install_service.bat` — trailing backslash in `AppDirectory`**: `%~dp0` include sempre
  una `\` finale che in alcune versioni di NSSM causava un path malformato per `AppDirectory`.
  Ora viene rimossa con `if "%APP_DIR:~-1%"=="\" set APP_DIR=%APP_DIR:~0,-1%`.
- **`install_service.bat` — logica di rilevamento NSSM**: la logica precedente non impostava
  correttamente la variabile `%NSSM%` in tutti i casi. Riscritta con `set NSSM=` vuoto e
  assegnazione condizionale tramite `where nssm` e fallback su `nssm.exe` locale.
- **`install_service.bat` — messaggio di avvio sempre positivo**: il messaggio `"Servizio avviato."`
  veniva stampato incondizionatamente anche in caso di errore. Ora il bat controlla `%errorlevel%`
  e lo stato reale del servizio tramite `sc query`.
- **`install_service.bat` — opzione "Mostra stato"**: sostituito `nssm status` con `sc query`
  per una verifica più affidabile e indipendente dalla versione di NSSM installata.

---

## [1.1.0] - 2025-xx-xx

### Aggiunto

- **Modulo Verifiche di Sicurezza Elettrica** (`verifiche.py`): gestione collaudi periodici
  (IEC 62353 / CEI 62-148) parallela alle manutenzioni, con esito positivo/negativo/con_riserva,
  allegato PDF, import AI batch e scadenzario unificato.
- **Launcher Windows con System Tray** (`launcher.pyw`): avvia `run_production.py` in background,
  icona verde/rossa nella system tray, menu contestuale per avvio browser, riavvio e log.
- **Selezione modelli AI** (`ANTHROPIC_MODELS` in `admin.py`): dropdown precompilato nel pannello
  Configurazione per scegliere il modello Claude per import inventario e parsing email/verifiche.
- **Vista `prossime_scadenze` unificata**: la vista SQL usa UNION tra `manutenzioni` e `verifiche`
  per il calcolo delle scadenze in tutto il sistema (dashboard, badge navbar, scadenzario).
- **Script di migrazione** `migrate_v1_1.py`: aggiornamento idempotente da v1.0 a v1.1 con
  backup automatico del database originale.
- **Versione dinamica nel footer**: letta da `config.json` tramite il context processor.
- **Classificazione automatica email**: il monitor IMAP distingue verbali di manutenzione
  da rapporti di verifica elettrica prima di invocare il parser AI appropriato.

### Modificato

- Schema database: aggiunta tabella `verifiche`, aggiunto campo `soggetto_verifica` in
  `apparecchi`, aggiornato `CHECK` in `import_history` per accettare `verifica_elettrica`.
- Dashboard: aggiunte 3 nuove statistiche (verifiche scadute, in scadenza, senza verifica)
  e grafico stato verifiche elettriche.

---

## [1.0.0] - 2025-xx-xx

### Prima versione

- Inventario apparecchi elettromedicali con CRUD completo
- Gestione manutenzioni con scadenzario a 5 livelli di priorità
- Import AI da Excel/PDF/CSV tramite Claude Sonnet
- Monitoraggio email IMAP con parsing PDF tramite Claude Haiku
- Gestione multi-divisione con controllo accessi per ruolo
- Export report Excel e PDF
- Backup automatico settimanale con retention configurabile
- Pannello amministrazione: utenti, divisioni, configurazione, log attività
- Installazione come servizio Windows tramite NSSM
