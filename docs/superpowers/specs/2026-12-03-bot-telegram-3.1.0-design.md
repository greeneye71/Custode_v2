# 3.1.0 — Bot Telegram per l'invio di inventari e verifiche

## Intento e perché

I tecnici, sul campo, hanno i documenti sul telefono. La 3.0.0 ha aperto la mail
come canale d'arrivo con riconoscimento e conferma automatica; Telegram è il
secondo canale previsto fin da allora, più comodo dal telefono. Lo usano i
tecnici per mandare **verifiche elettriche e inventari** già in file.
Successo: un tecnico manda il PDF o l'Excel al bot e, in pochi minuti, riceve in
chat l'esito; i superadmin ricevono lo stesso riepilogo della mail.

## Obiettivi

- Bot Telegram privato che accetta file (PDF, xlsx, xls, csv) da utenti Custode
  collegati, e li importa con **lo stesso percorso dell'import da mail**:
  doppioni per SHA-256, riconoscimento di struttura/divisione/tipo, ordine
  (inventari prima, verifiche dopo), quote `coda_import`, conferma automatica se
  `anomalie_bloccanti()` è vuota e la sicurezza è `alta`, attesa dell'inventario
  per le verifiche, anteprima altrimenti, annullamento entro 7 giorni.
- Collegamento dell'account con codice monouso generato nel profilo.
- Struttura o divisione incerte: il bot chiede con bottoni, limitati al
  perimetro del mittente.
- Esito in chat; riepilogo ai superadmin come per la mail; segnalazione 3.0.3
  degli apparecchi non presenti nell'inventario in chat e nel riepilogo.

## Non obiettivi

- Foto e immagini (verbali fotografati): risposta "manda il PDF o l'Excel".
- Notifiche (scadenze, avvisi) e interrogazioni (`/scadenze`) via Telegram.
- Gruppi e canali: solo chat private.
- Webhook.
- Verbali di manutenzione: seguono il percorso già previsto per la mail
  (struttura certa ⇒ logica del verbale), senza nulla di specifico qui.

## Anti-obiettivi

- Un estraneo che trova il bot riesce a scrivere dati o a sapere che esistono
  strutture.
- Un tecnico che, scegliendo un bottone, scrive fuori dal proprio perimetro
  (callback forgiate, import di un altro).
- Il token del bot in un file, nel volume, in un log, in un comando o in chat.
- Il bot che blocca o rallenta l'interfaccia web.

## Vincoli

- Tutto quello della 3.0.0 (isolamento tenant, `import_history.struttura_id`
  autorevole, `log_attivita`, mail solo da `posta.py`, testi in italiano).
- Nessuna libreria nuova: API HTTP di Telegram con `httpx`.
- Token solo da variabile d'ambiente `MEDINVENTORY_TELEGRAM_TOKEN`. Nel
  container arriva dal segreto Podman `custode-telegram-token`, impostato con
  `configura.sh telegram` a inserimento nascosto (stesso schema di
  `configura.sh token`). La riga
  `Secret=custode-telegram-token,type=env,target=MEDINVENTORY_TELEGRAM_TOKEN`
  **non** va in `custode-web.container` (Podman non avvia un container il cui
  segreto non esiste, cfr. `configura.sh:137-144` per il tunnel): la aggiunge
  `configura.sh telegram` come drop-in di `custode-web`, e la toglie quando il
  token viene rimosso. Senza variabile il bot non parte e Custode funziona come
  oggi.
- Nella 3.1.0 la segnalazione 3.0.3 (`inventario_assenti.py`) esiste già: la
  3.0.3 si rilascia prima.
- Schema: colonne nuove in `apply_schema_updates()` + `migrate.py`, idempotenti,
  versione dichiarata **310** solo quando esistono.

## Approcci

- **A. Thread in `custode-web` con long polling via `httpx`** — scelto.
  Stesso processo e database della mail, riuso diretto di `import_email`;
  nessuna porta aperta. Un riavvio ferma il bot pochi secondi: Telegram
  conserva gli aggiornamenti non confermati fino a 24 ore.
- B. Container `custode-bot` con `python-telegram-bot` — scartato: dipendenza
  grande, due processi su un SQLite, unità Quadlet in più, import da
  riadattare fuori da Flask.
- C. Webhook — scartato: URL pubblico sul tunnel, superficie in più senza
  beneficio per pochi tecnici.

## Decisioni prese

### Ruoli e perimetro
- Ammessi gli stessi ruoli della mail (`RUOLI_AMMESSI`: tecnico, admin,
  superadmin), utente attivo e non eliminato; perimetro da
  `riconoscimento_struttura.perimetro()`. Un utente disattivato o eliminato
  resta collegato ma viene trattato come sconosciuto.

### Collegamento
- Schema: `utenti.telegram_id` (INTEGER, indice UNIQUE parziale sui non NULL),
  `utenti.telegram_collegato_il`, `utenti.telegram_codice_hash`,
  `utenti.telegram_codice_scade`.
- Oggi non esiste una pagina profilo (c'è solo `/cambio-password`). Nuova pagina
  "Il mio account" (`/account`, voce nel menu utente) con il collegamento al
  cambio password e la sezione Telegram. *(Scelta di chi ha scritto il design.)*
- Nella pagina: "Collega Telegram" genera un codice di **8 cifre**, valido
  **10 minuti**, mostrato una volta; nel DB solo l'hash SHA-256. Un nuovo codice
  sostituisce il precedente. Il profilo mostra lo stato e il bottone
  "Scollega"; superadmin e admin della struttura vedono lo stato nella scheda
  utente e possono scollegare.
- In chat: `/collega <codice>`. Codice valido ⇒ `telegram_id` = id dell'utente
  Telegram (non della chat), codice cancellato, `log_attivita`. Un
  `telegram_id` già collegato a un altro utente viene spostato sul nuovo solo
  con un codice valido di quest'ultimo (il vecchio collegamento si azzera).
- Tentativi: massimo 5 codici errati per utente Telegram all'ora, poi il bot
  risponde "troppi tentativi, riprova più tardi" senza verificare. In memoria
  (un riavvio azzera: accettato).
- `/scollega` in chat: azzera il collegamento, `log_attivita`.

### Comandi e messaggi
- `/start` e `/aiuto`: istruzioni brevi (come collegarsi, cosa mandare). Non
  dicono nulla di strutture o utenti.
- Chi non è collegato e manda un file: "Account non collegato: usa /collega"
  e il file **non** viene scaricato; `log_attivita` (al massimo una riga per
  utente Telegram all'ora, per non riempire il log).
- Foto, video, audio, testo libero da collegato: risposta d'aiuto.
- Chat non private: ignorate.

### File
- Ammessi PDF, xlsx, xls, csv, con `allegati.verifica()` (magic bytes) come
  ogni upload. Massimo **20 MB** per file (limite di download dei bot Telegram:
  oltre, risposta "file troppo grande") e **10 file** per invio.
- Un **invio** = i documenti dello stesso utente arrivati senza pause di oltre
  **5 secondi** (gli album di Telegram arrivano come messaggi separati). Ogni
  invio è un "messaggio" nel senso della mail: un riepilogo, ordine dei tipi,
  segnalazione 3.0.3 sull'unione degli inventari della stessa divisione.
- Il bot risponde subito "Ricevuti N file, analisi in corso" e poi l'esito.

### Esecuzione
- Un thread di polling (`getUpdates` con timeout lungo) che non analizza nulla:
  accoda gli invii completi a **un** thread di lavoro, che li elabora uno alla
  volta. Il polling resta reattivo anche durante un'analisi lunga.
- Avvio e arresto insieme allo scheduler (stessa condizione
  `deve_avviare_scheduler`, arresto in `stop_scheduler`); con il reloader di
  debug parte solo nel figlio.
- Nessuna tabella per gli invii in attesa: l'offset di `getUpdates` si conferma
  solo fino all'aggiornamento più vecchio il cui invio è **concluso**. Così un
  riavvio fa riconsegnare da Telegram tutto quello che era in raccolta, in coda
  o in attesa di slot (Telegram conserva fino a 24 ore); gli `update_id` già
  presi in carico si tengono in memoria per non accodarli due volte, e il
  doppione per SHA-256 copre un file già scritto prima del riavvio.
  *(Scelta di chi ha scritto il design.)*
- Coda piena (`coda_import`): l'invio torna in fondo alla coda del thread di
  lavoro e si riprova dopo un minuto, senza bloccare gli invii degli altri; il
  tecnico riceve una volta "molte analisi in corso, il file verrà elaborato
  appena possibile".
- Il thread di lavoro esegue l'analisi **nel proprio thread** (come fa la mail
  in `_elabora_allegati`), non tramite `avvia_analisi_email`/`coda_import.avvia`
  in background: così sa quando ha finito e manda l'esito in chat, il
  riepilogo ai superadmin e la segnalazione 3.0.3.
- IA del riconoscimento non configurata: risposta "servizio non disponibile,
  riprova più tardi", nessun file salvato.

### Riuso di `import_email`
- Il cuore dell'elaborazione (doppioni, riconoscimento, ordine, import,
  `VoceFile`) va separato dal parsing del messaggio email, così che mail e
  Telegram passino da una sola funzione che riceve una lista di allegati e un
  contesto. Il comportamento della mail non cambia (i test 3.0.0 restano verdi).
- `import_history`: nuova colonna `canale` (`NULL` = come oggi, `'telegram'`);
  `email_from` = email dell'account collegato, così l'attesa dell'inventario,
  l'annullamento e la pagina import funzionano senza ramificazioni;
  `email_subject` = "Telegram". La pagina import mostra il canale.
- `uso_ia_principale.origine` resta `'email'` per gli import Telegram (canale
  automatico); il canale si ricava dal JOIN con `import_history`. Niente
  ricostruzione della tabella per allargare il CHECK.

### Struttura o divisione incerte
- Sotto `alta` il file viene registrato come oggi ("da assegnare", sotto
  `uploads/email_senza_struttura/`) **e** il bot manda bottoni inline con le
  strutture del perimetro del mittente (al massimo 20, poi "Altro: lo assegnerà
  l'amministratore"). Struttura scelta ⇒ se la divisione non è certa, bottoni
  con le divisioni attive di quella struttura.
- Struttura `alta` ma divisione incerta, per un **inventario** (un inventario =
  una divisione): bottoni con le divisioni **prima** dell'analisi; il file non
  va in analisi con `divisione_id` NULL. Per le verifiche la divisione si
  ricava dagli apparecchi abbinati, come oggi: nessun bottone.
  *(Scelta di chi ha scritto il design.)*
- La callback porta solo l'id dell'import e la scelta. Il codice verifica che
  chi preme sia il mittente collegato di quell'import, che l'import sia ancora
  da assegnare, che la scelta sia nel suo perimetro; poi il file viene rimesso
  nella coda del thread di lavoro, che lo analizza con la destinazione scelta e
  manda l'esito in chat. Qualsiasi controllo fallito ⇒ "scelta non più valida".
- La scelta del tecnico vale come sicurezza `alta` (deciso dall'utente): se
  `anomalie_bloccanti()` è vuota l'import si conferma da solo, come quando l'IA
  è sicura. Il riconoscimento salvato nell'import registra che struttura e/o
  divisione sono state scelte dal mittente (es. `scelta_mittente: true`), e il
  riepilogo ai superadmin lo dice ("destinazione scelta dal tecnico"), così un
  bottone sbagliato si nota e si annulla entro 7 giorni.
- Nessuna scelta entro 24 ore: l'import resta al superadmin, come per la mail.

### Cosa vede il tecnico in chat
- Per file: esito (importato / in revisione / già ricevuto / non elaborato),
  struttura e divisione di destinazione, conteggi, link all'import se il suo
  ruolo può aprirlo, segnalazione 3.0.3. Come nella risposta mail: niente
  motivi né anomalie bloccanti, niente altre strutture.
- Nessun link nella chat: non esiste un'impostazione con l'indirizzo pubblico
  di Custode, e non se ne aggiunge una per questo. Gli apparecchi si indicano
  con marca, modello e matricola. *(Scelta di chi ha scritto il design.)*
- Fine dell'attesa dell'inventario (`controlla_attese`): per un import con
  `canale = 'telegram'` anche il tecnico riceve in chat l'esito finale.
- I superadmin ricevono `invia_riepiloghi` con oggetto
  "[Custode] Import da Telegram": `componi_riepilogo` riceve il canale (oggi
  l'oggetto "Import da email" è fisso, `riepilogo_import_email.py:73`), anche
  per i riepiloghi di `controlla_attese`. Nessuna mail di conferma al mittente
  (ha la chat).

### Configurazione e stato
- Pagina "Stato del sistema": riga "Bot Telegram" (non configurato / attivo
  come @username / errore con l'ultimo messaggio leggibile, mai il token).
- Diagnosi (`manutenzione_lib/diagnosi.py`): avviso se la variabile c'è ma
  `getMe` fallisce.
- Documentazione: `docs/DEPLOYMENT.md` (creazione con BotFather, `configura.sh
  telegram`), `DOCUMENTAZIONE.md` (uso per i tecnici), CLAUDE.md/AGENTS.md.

## Lasciato a chi costruisce

- Struttura dei moduli (es. `telegram_bot.py` per polling/API e
  `import_canale.py` o simile per il cuore condiviso).
- Formato di `callback_data` (≤ 64 byte, nessun dato sensibile).
- Testi esatti dei messaggi, in italiano.
- Test: API di Telegram simulata (nessuna chiamata reale nei test).
