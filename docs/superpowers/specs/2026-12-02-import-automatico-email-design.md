# Import automatico via email — design

Data: 2026-12-02. Stato: bozza da approvare. Versione di rilascio: 3.0.0.

## Intento

Un tecnico esterno fa le verifiche elettriche in quasi tutti gli studi seguiti
da Studio Bergamaschi. A fine visita manda due file per cliente: l'**inventario**
degli elettromedicali di una sede e le **verifiche** di sicurezza elettrica.
Oggi arrivano su WhatsApp e vengono importati a mano, uno per uno, scegliendo
struttura e divisione. Il nome del file di solito contiene la denominazione
dello studio.

Obiettivo: il tecnico inoltra i file alla casella email che Custode già legge, e
Custode li importa da solo nella struttura e nella divisione giuste, avvisando
via mail. L'intervento umano serve solo per le eccezioni.

## Stato attuale (rilevante)

- `email_monitor.check_all_emails()` legge una casella IMAP globale. In modalità
  multi-struttura è **sospeso** (`_struttura_unica()` è None ⇒ non importa
  nulla), perché un allegato non sarebbe attribuibile. Sulla VM di produzione
  (6 strutture) la posta oggi non viene letta.
- La posta accetta solo PDF e li tratta solo come verbale di manutenzione
  (`tipo_import='verbale_email'`).
- L'import manuale (`import_bp`) ha già: classificazione inventario / verbale
  manutenzione / verifica elettrica, analisi IA per pagina, anteprima con
  abbinamento apparecchi, conferma, registro `uso_ia_principale`, quote
  `coda_import`, interruttore `ia_principale_consentita`.
- `import_history.struttura_id` è già facoltativo.
- Le righe inserite (`apparecchi`, `verifiche`, `manutenzioni`) non ricordano da
  quale import vengono.

## Obiettivi

1. La posta funziona anche in multi-struttura: ogni allegato viene attribuito a
   una struttura e a una divisione.
2. Allegati accettati: PDF, Excel (xlsx/xls), CSV — gli stessi dell'import manuale,
   validati con `allegati.verifica()`.
3. **Riconoscimento con IA**: all'IA si passano nome del file, oggetto della mail,
   intestazione del documento (testo della prima pagina o prime righe) e
   l'**elenco delle strutture con le loro divisioni** (id, nome, città, P.IVA se
   nota, nomi delle divisioni) limitato al perimetro del mittente. Risponde in
   JSON: `struttura_id` (o null), `divisione_id` (o null), `sicurezza`
   (alta/media/bassa), `motivo` (breve, leggibile), e, se nessuna struttura
   corrisponde, i dati letti dal documento (denominazione, indirizzo, città,
   P.IVA). Può viaggiare nella chiamata di classificazione già esistente.
4. Il programma **non si fida** della risposta: l'id deve esistere, essere nel
   perimetro del mittente, la divisione deve appartenere a quella struttura.
   Altrimenti la sicurezza diventa bassa.
5. Dopo il riconoscimento, lo stesso flusso dell'import manuale (classificazione,
   analisi, abbinamento). Un inventario riguarda sempre **una sola** sede/divisione:
   la divisione si decide una volta per file.
6. **Conferma automatica** quando struttura e divisione hanno sicurezza alta e
   l'anteprima non ha anomalie bloccanti (vedi sotto); altrimenti l'import resta
   in anteprima, come oggi.
7. **Mail di riepilogo** al superadmin per ogni import: file, mittente, quando,
   struttura e divisione scelte con il motivo, apparecchi inseriti / aggiornati /
   già presenti, verifiche agganciate, anomalie (es. matricole delle verifiche non
   presenti in quella divisione), link all'import. Se non confermato: "da
   confermare" con link all'anteprima. Al **mittente** una conferma breve
   (ricevuto; importato in <struttura> oppure in attesa di revisione), senza dati
   di altre strutture.
8. **Annulla import** per gli import confermati automaticamente: per 7 giorni
   cancella le righe che quell'import ha **inserito** (apparecchi nuovi con le loro
   verifiche, verifiche nuove). Gli aggiornamenti ad apparecchi già esistenti non
   si annullano: sono elencati nella mail. Serve una colonna `import_id`
   (nullable, `ON DELETE SET NULL`) su `apparecchi`, `verifiche`, `manutenzioni`.
9. **Verifiche prima dell'inventario**: se nella stessa mail ci sono entrambi, si
   importa prima l'inventario. Se le verifiche arrivano da sole e molte matricole
   non si trovano, restano in attesa (fino a 24 h) di un inventario della stessa
   struttura/divisione; poi si rianalizza l'abbinamento; scaduto il tempo vanno in
   anteprima.
10. **Struttura nuova**: se l'IA dice "nessuna", l'import va in anteprima con una
    proposta di struttura precompilata dai dati letti; il superadmin la crea con un
    clic (form precompilato) e l'import prosegue su quella struttura. Mai
    creazione automatica senza conferma.

## Mittenti ammessi

Il nuovo flusso accetta solo mail il cui mittente (`From`, indirizzo) corrisponde
a un utente **attivo** di Custode con ruolo `tecnico`, `admin` o `superadmin`.
Perimetro: tecnico ⇒ strutture in `tecnici_strutture`; admin ⇒ la sua struttura;
superadmin ⇒ tutte. Ruolo `utente` e mittenti sconosciuti: la mail viene segnata
letta, registrata in `log_attivita` e citata nella mail al superadmin; nessun
dato importato. Il mittente si può falsificare: è una protezione utile, non
forte (vedi "Lasciato al builder" per un eventuale codice nell'oggetto, non
richiesto ora).

## Anomalie che bloccano la conferma automatica

- sicurezza non alta su struttura o divisione;
- verifiche con matricole non abbinate (oltre una soglia piccola, es. > 0 dopo
  l'attesa del punto 9);
- righe con errori di analisi, risposta troncata, documento troppo lungo;
- modello "non verificato" per un PDF scansionato;
- un inventario che **sposterebbe** apparecchi esistenti da un'altra divisione.

## Non obiettivi

- Bot Telegram / WhatsApp: versione successiva (il riconoscimento qui progettato
  servirà anche a quel canale).
- Annullare gli aggiornamenti ad apparecchi esistenti.
- Creare strutture senza conferma.
- Soglia mensile dell'uso IA con avviso: separata.
- Mittenti autenticati in modo forte (firma, codice segreto): non ora.

## Anti-obiettivi (fallimento anche se "funziona")

- Dati in una struttura o divisione sbagliata senza che nessuno se ne accorga.
- Un estraneo che conosce l'indirizzo riesce a scrivere dati.
- L'IA che sceglie un id fuori dal perimetro e il codice che lo accetta.
- Un admin di struttura che, via mail, scrive in un'altra struttura.
- Costi IA fuori controllo (mail con decine di allegati, file enormi): valgono
  le quote `coda_import` e i limiti di dimensione esistenti.

## Vincoli

- Isolamento tenant come da CLAUDE.md; `import_history.struttura_id` resta la
  colonna autorevole.
- L'interruttore `ia_principale_consentita` e il registro `uso_ia_principale`
  (origine `'email'`) valgono anche qui; il riconoscimento usa la configurazione
  IA di sistema (la struttura non è ancora nota), le analisi successive quella
  della struttura riconosciuta.
- Le mail partono solo da `posta.py`.
- Schema in `models.apply_schema_updates()` + `migrate.py`, idempotente; versione
  dichiarata alzata solo quando le colonne esistono.
- Ogni azione significativa in `log_attivita` (import automatico, annullamento,
  mittente rifiutato).
- Testi, nomi, commenti in italiano.
- Chiavi API mai in log/mail/messaggi.

## Approcci considerati

- **A. Import completamente automatico dalla posta, riusando il flusso
  dell'import manuale** — scelto dall'utente. Un solo flusso collaudato;
  l'utente interviene solo sulle eccezioni.
- B. La posta come casella di arrivo: coda in Custode con struttura/divisione
  proposte, conferma manuale di ogni file. Più semplice e prudente, ma non
  toglie il lavoro manuale che è la ragione della funzione.
- (Scartato) Bot Telegram come primo canale: l'utente ha scelto di partire dalla
  mail, che esiste già; Telegram dopo.

## Decisioni prese nella conversazione

- Canale: email (casella IMAP già configurata). Telegram rimandato.
- Riconoscimento con IA passando l'elenco strutture + divisioni.
- Un inventario = una sola divisione.
- Sicurezza alta ⇒ inserimento automatico con mail che illustra l'import.

## Scelte mie (correggibili)

- Destinatari: superadmin (riepilogo completo) e mittente (conferma breve);
  l'admin della struttura non riceve nulla in questa versione.
- Finestra di annullamento 7 giorni; attesa verifiche-senza-inventario 24 h.
- Mittenti sconosciuti: mail segnata letta, nessun import, segnalazione.
- Il vecchio caso "verbale di manutenzione via mail" resta: è uno dei tipi della
  classificazione, con la logica attuale di creazione della manutenzione.
- Destinatari del riepilogo: tutti i superadmin attivi con email, più un
  indirizzo facoltativo in configurazione di sistema (`email_import_notifiche`).
  Il riepilogo parte anche quando il mittente è un superadmin.
- Attore delle azioni automatiche (`*_by`, `log_attivita`, `imported_by`): il
  mittente riconosciuto.
- Costo IA del riconoscimento: registrato in `uso_ia_principale` sulla struttura
  riconosciuta; se nessuna è riconosciuta, solo nel log applicativo (la colonna
  è NOT NULL). Il riconoscimento usa sempre il provider di sistema (è
  un'operazione di sistema, pochi token); le analisi seguono le regole della
  struttura riconosciuta, quindi con `ia_principale_consentita=0` e senza
  provider proprio l'import si ferma in anteprima con il messaggio di oggi.
- Riconoscimento **per file**: una mail può portare file di strutture diverse;
  la conferma al mittente è una per mail. Massimo 10 allegati per mail, gli
  altri ignorati e segnalati.
- Doppioni: hash SHA-256 del file salvato in `import_history` (nuova colonna);
  lo stesso file per la stessa struttura già importato ⇒ saltato e citato nel
  riepilogo come "già ricevuto".
- Abbinamento apparecchi esistenti per matricola **nella struttura**, non solo
  nella divisione: così un apparecchio trovato in un'altra divisione è
  riconosciuto e blocca la conferma automatica.
- Attesa delle verifiche: l'import resta `pending` con le pagine già analizzate in
  `import_preview` e una nota "in attesa dell'inventario" in `errori_dettaglio`;
  chiave struttura + divisione, mittente indifferente. Quando un inventario di
  quella coppia viene confermato (in automatico o a mano) le verifiche in attesa
  vengono riabbinate e, se ora è tutto a posto, confermate. Dopo 24 h restano in
  anteprima e parte la mail "da confermare".
- Annulla import: eccezione esplicita al soft delete (dati mai validi). Bloccato,
  con l'elenco dei motivi, se dopo l'import su quelle righe sono stati aggiunti
  manutenzioni, documenti o verifiche di altri import, o se sono state modificate.
  Possono farlo il superadmin e l'admin della struttura.
- Mittenti sconosciuti o con ruolo `utente`: nessuna risposta (non si rivela che
  la casella esiste).

## Numero di versione

Rilascio **3.0.0** (decisione dell'utente): schema `user_version` 300, formula
invariata. Prima escono 2.9.2 (minor) e 2.9.3 (allegati e integrità); Telegram
andrà in una 3.1.

## Installazioni a struttura singola

Decisione dell'utente: in single-struttura il vecchio comportamento resta intatto
per i **verbali** (qualsiasi PDF, qualsiasi mittente, come oggi). Il nuovo flusso
(inventari e verifiche, controllo del mittente, conferma automatica) si aggiunge
accanto; il riconoscimento della struttura è saltato (è l'unica), quello della
divisione no.

## Lasciato al builder

- Formato esatto del prompt di riconoscimento e se fonderlo con la
  classificazione.
- Soglie numeriche (quante matricole non abbinate tollerare, dimensione massima).
- Come si presenta in UI l'import automatico (badge "automatico", pulsante
  "Annulla" con conferma).
- Struttura del job: stesso ciclo dello scheduler della posta (15 min).
- Codice segreto nell'oggetto come rinforzo del mittente: solo se costa poco,
  disattivato di default.
