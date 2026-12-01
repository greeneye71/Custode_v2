# IA: robustezza, provider principale con registro d'uso, catalogo modelli — design

Rilascio **2.9.1** (schema `PRAGMA user_version` 291). La 3.0.0 è riservata al
rilascio 2 (import generale con creazione struttura, Telegram).

## Perché

- L'analisi IA è il cuore dell'import, e oggi cede su casi banali: risposta
  vuota, risposta troncata in silenzio, modelli nuovi che rifiutano i parametri.
- Le strutture senza provider proprio usano già, di fatto, quello di sistema:
  ma il superadmin non sa chi lo usa né quanto. Serve per capire i costi,
  non al centesimo.
- Cambiare modello oggi è macchinoso: il menu contiene solo il modello
  corrente finché non si lancia un test, e la pagina non dice che la chiave
  salvata viene riusata lasciando vuoto il campo. La chiave non si perde
  (viene già riusata), ma l'elenco dei modelli non è salvato.

## Obiettivi

1. **Robustezza** del codice IA e supporto ai modelli recenti.
2. **Provider principale**: una struttura senza provider proprio usa quello
   configurato dal superadmin; ogni uso è registrato e visibile al superadmin
   (struttura, divisione, utente, quando, pagine, token).
3. **Selezione modello comoda**: elenco persistente, aggiornabile senza
   reinserire la chiave, con l'indicazione di quali modelli leggono i PDF.

## Non obiettivi

- Import non legato a una struttura, creazione automatica della struttura,
  Telegram/WhatsApp: rilascio 2.
- Soglia mensile con avviso via mail: rimandata, servono prima dati reali.
- Costo in euro: si registrano pagine e token, il prezzo resta fuori.
- SDK ufficiali dei provider: si resta su `httpx`/chiamate dirette (A2 scartata).

## Anti-obiettivi

- Una struttura non deve poter allargare le politiche di sistema
  (`ai_local_url_allowlist`, quote di import, il nuovo interruttore sotto).
- Nascondere un modello nuovo valido perché la mappa delle capacità non lo
  conosce ancora.
- Una chiamata IA che fallisce non deve far fallire il registro, né il
  registro far fallire l'import.

## Approcci

| Parte | Scelto | Scartati |
|---|---|---|
| Robustezza | **A1** un'unica funzione di chiamata con retry, timeout, estrazione sicura del testo, parametri per modello | A2 SDK ufficiali: 3 dipendenze nuove nel container |
| Registro d'uso | **B1** tabella dedicata, aggregabile | B2 riuso di `log_attivita`: niente somme né filtri |
| Selezione modello | **C1** catalogo salvato sul server + mappa statica delle capacità | C2 chiamata di prova per modello: costa token e tempo |

## A. Robustezza (`ai_service.py`)

Un punto unico (`_chiama_ia()` o simile) per tutti i provider, che restituisce
testo **e** uso (token di input/output, motivo di stop), non solo la stringa.

- Retry con backoff su 429/5xx/timeout per tutti i provider (oggi solo Gemini);
  `e.response` può essere `None`. Timeout esplicito su ogni chiamata.
- Estrazione del testo che non assume `content[0]` né un `content` non nullo
  (Anthropic: concatena i blocchi `text`; OpenAI: `message.content` può essere
  `None`).
- Troncamento rilevato (`stop_reason == "max_tokens"`, `finish_reason ==
  "length"`, `MAX_TOKENS` Gemini): log di avviso ed errore leggibile
  nell'import, non un JSON spezzato che fallisce dopo.
- Parametri per famiglia di modello: OpenAI reasoning (`o*`, `gpt-5*`) →
  `max_completion_tokens`, niente `temperature`; Gemini `thinkingConfig` solo
  dove il modello lo accetta, non più `thinkingBudget: 0` fisso.
- Via l'header beta `pdfs-2024-09-25` (il PDF è GA).
- Via il troncamento silenzioso `[:15000]`: se il testo eccede, si avvisa e si
  passa alla via PDF/pagina singola, che esiste già.
- `extract_from_pdf` non ingoia più le eccezioni: le registra e le propaga, o
  restituisce un esito che il chiamante distingue da "PDF vuoto".
- Default ed elenchi di modelli aggiornati (ID Anthropic verificati con la
  skill `claude-api`; Gemini e OpenAI con le rispettive API di elenco).
- La configurazione IA si risolve **una volta per analisi** e si passa alle
  chiamate di pagina; oggi si rilegge a ogni pagina e potrebbe cambiare a metà.

## B. Provider principale e registro d'uso

**Risoluzione: "principale" = chi paga** (decisione dell'utente).
`ai_chiavi.risolvi()` dice già da dove viene un valore. Si estende con
`usa_principale`: vero quando la **chiave effettiva** viene dalla config di
sistema (`default_*` o chiave legacy), qualunque sia l'origine di provider e
modello. Per i provider locali (Ollama, LM Studio, openai_compatible) conta
l'origine del `base_url`. La stessa regola decide la riga di registro e il
blocco a interruttore spento.

**Interruttore per struttura** `ia_principale_consentita` (default **acceso**,
comportamento attuale invariato). È una politica del superadmin: si legge e si
scrive solo dalla pagina superadmin della struttura, non dalla config che
l'admin di struttura può modificare, e non entra in `CHIAVI_AI`. Spento: se
`usa_principale` è vero, `check_ai_configured` risponde "IA non configurata per
questa struttura" e l'import si ferma prima di caricare. Vale anche per il
monitor email: quella struttura non analizza più i verbali via IA.

**Monitor email** (correzione, scelta del builder): oggi
`check_emails_for_division` non chiama `check_ai_configured` e salta se manca
`ai_cfg['api_key']`, cioè la sola chiave Anthropic — Gemini/OpenAI/locali non
funzionano via email. Si sostituisce con `check_ai_configured`, che rispetta
anche l'interruttore.

**Tabella `uso_ia_principale`** (in `models.apply_schema_updates()`, poi
`user_version` 291):

| colonna | note |
|---|---|
| `id` | PK |
| `struttura_id` | NOT NULL, FK `strutture` |
| `divisione_id` | NULL per gli import da email |
| `utente_id` | NULL per email/scheduler |
| `import_id` | FK `import_history`, NULL se non applicabile |
| `origine` | `import` / `email` ("Prova connessione" e "Aggiorna elenco" non chiamano modelli e non si registrano) |
| `provider`, `modello` | |
| `pagine` | PDF: pagine del documento; Excel/CSV: 1 |
| `token_input`, `token_output` | somma delle chiamate dell'analisi; NULL se il provider non li dà |
| `creato_il` | timestamp |

Una riga **per analisi** (documento), non per chiamata: i token si sommano
lungo l'analisi. Un'analisi usa due modelli (classificazione con
`model_email`, analisi con `model_import`): `modello` è quello d'analisi, i
token includono anche la classificazione (scelta del builder). Scrittura in
try/except con log: il registro non blocca mai l'import.

**Vista superadmin** `/admin/uso-ia` (`@superadmin_required`): filtri per
struttura e mese; tabella con data, struttura, divisione, utente, origine,
modello, pagine, token in forma compatta (`12k / 3k`); in testa i totali del
periodo per struttura. Voce di menu accanto al registro attività.
In modalità `single_struttura` non c'è superadmin: il registro si scrive
comunque e la vista è aperta all'admin (scelta del builder). In multi-struttura
l'admin di struttura non la vede.

## C. Catalogo modelli

**Salvataggio**: per provider, elenco modelli + data dell'ultimo aggiornamento,
nella config di sistema (chiavi globali, scritte da `save_config()` →
aggiungerle a `LOCAL_CONFIG_KEYS`) — una tabella è eccessiva per pochi elenchi.
Scelte del builder:
- catalogo salvato solo per i provider cloud (Anthropic, Gemini, OpenAI); i
  locali (Ollama, LM Studio, openai_compatible) mantengono l'elenco dal vivo
  dal proprio `base_url`, che cambia per struttura;
- solo l'"Aggiorna elenco" del superadmin scrive il catalogo globale; quello di
  una struttura con chiave propria mostra l'elenco fresco senza salvarlo, così
  un admin di struttura non scrive mai la config di sistema.

**Pagine di config** (sistema e struttura):
- il menu del modello si riempie al caricamento dal catalogo salvato;
- **"Aggiorna elenco"** chiama i fetcher esistenti (`_fetch_*_models` in
  `strutture_bp.py`) con la chiave salvata; il campo chiave può restare vuoto;
- cambiare modello = scegliere e salvare, nessun test obbligatorio;
- "Prova connessione" resta, separato, per chi vuole verificare la chiave;
- testo d'aiuto esplicito sotto il campo chiave: "Già configurata: lascia vuoto
  per mantenerla".

**Capacità**: mappa statica per famiglia di ID (es. `claude-*` → legge PDF,
`gemini-*` → legge PDF, `gpt-4o*`/`gpt-4.1*`/`gpt-5*` → legge PDF, modelli
locali → solo testo, ignoti → "non verificato"). Badge nel menu: "legge PDF",
"solo testo", "non verificato". I modelli inadatti restano selezionabili;
scegliere un "solo testo" mostra un avviso che i PDF scansionati non saranno
letti. Modelli chiaramente non di chat (embedding, tts, immagini) si filtrano
già nei fetcher: verificare che restino fuori.

**PDF scansionati** (decisione dell'utente): il controllo oggi in
`import_bp.py` (`is_anthropic_provider()`) si sostituisce con la mappa delle
capacità del modello d'analisi: "legge PDF" passa, "non verificato" passa con
avviso nel log e nell'anteprima, "solo testo" si blocca con messaggio chiaro
("il modello X non legge PDF scansionati: sceglierne uno 'legge PDF'").
Sblocca Gemini e OpenAI.

## Test

- PDF **sintetico** in `tests/` con la struttura delle verifiche reali
  (intestazione, `Cod:`, `Fabbricante/Modello/Sn`, checkbox ✔/□), 3 pagine,
  nessun dato del cliente. `esempifile/` non entra mai nel repository né nei
  test.
- Unit: estrazione testo con risposte vuote/None/troncate per ogni provider
  (risposte HTTP finte), retry, parametri per modello, risoluzione
  `usa_principale` (chiave globale con provider della struttura e viceversa,
  `base_url` locale), interruttore spento anche per l'email, PDF scansionato
  con modello "legge PDF" / "non verificato" / "solo testo", catalogo non
  scritto dal refresh di una struttura, riga di registro con pagine e token,
  registro che fallisce senza bloccare l'import, vista superadmin negata ad
  admin/tecnico, catalogo che si salva e si rilegge.

## Rilascio

- Versione 2.9.1 in `config.example.json`; `user_version` 291.
- `CHANGELOG.md`, `CLAUDE.md` (tabella `uso_ia_principale`, interruttore,
  catalogo, chiamata unica in `ai_service.py`), `docs/DEPLOYMENT.md` se cambia
  la procedura di aggiornamento sul server.
- A fine implementazione: **revisione complessiva** del codice toccato e di
  quello IA circostante per bug, difetti, codice inutilizzato o non
  ottimizzato, con correzioni.
- Deploy sul server Podman secondo `docs/DEPLOYMENT.md`.

## Lasciato al builder

- Nome e firma esatti della funzione di chiamata unica e del tipo restituito.
- Valori di retry/timeout (indicativo: 3 tentativi, backoff 2/6/15 s, timeout
  120 s per i PDF).
- Elenco preciso dei prefissi nella mappa delle capacità.
- Paginazione della vista superadmin.
