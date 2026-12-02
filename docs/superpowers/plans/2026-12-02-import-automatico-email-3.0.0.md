# Import automatico via email (3.0.0) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** la casella IMAP già configurata riceve inventari e verifiche dal tecnico, e Custode li attribuisce da solo a struttura e divisione, li importa con il flusso dell'import manuale, li conferma in automatico quando è sicuro e avvisa via mail; l'uomo interviene solo sulle eccezioni.

**Architecture:** due moduli nuovi senza Flask (`riconoscimento_struttura.py`: mittente, perimetro, prompt e validazione della risposta IA; `riepilogo_import_email.py`: testo delle mail e destinatari) e un modulo di DDL (`schema_import_email.py`). L'esecuzione dell'import (oggi `_execute_*` in `import_bp`, legata a `g`/`request`) diventa `import_esecuzione.py`, chiamabile con un esecutore esplicito da rotta, posta e scheduler. `conferma_automatica.py` decide le anomalie bloccanti; `import_email.py` orchestra messaggio → allegati → riconoscimento → analisi (le funzioni di `import_bp`, rese pubbliche) → conferma / attesa / anteprima → riepilogo. `email_monitor.py` smette di sospendersi in multi-struttura e smista ogni messaggio. `annulla_import.py` (senza Flask) valuta e cancella le righe inserite da un import automatico.

**Tech Stack:** Flask 3, SQLite (ALTER TABLE ADD COLUMN), imaplib/email, Jinja + Bootstrap 5, `posta.invia`, `coda_import`, pytest.

**Spec:** docs/superpowers/specs/2026-12-02-import-automatico-email-design.md

**Punto di partenza:** rilascio 2.9.3 (`APP_VERSION = "2.9.3"`, `PRAGMA user_version` 291, `schema_ia.SCHEMA_VERSION_CORRENTE == 291`).

## Global Constraints

- Versione **3.0.0**: `app.APP_VERSION`, `config.example.json`. Schema `user_version` **300** (`SCHEMA_VERSION_IMPORT_EMAIL = 300`, formula `major*100 + minor*10 + patch`), alzato in `models.apply_schema_updates()` solo verso l'alto e solo quando impianti, parte IA **e** colonne 3.0.0 esistono; stessa migrazione in `migrate.py` (`Migration('v3.0.0', 300, ...)`). `schema_ia.SCHEMA_VERSION_CORRENTE` diventa 300 (tetto dei backup).
- Colonne nuove, nessuna tabella nuova: `apparecchi.import_id`, `verifiche.import_id`, `manutenzioni.import_id` = `INTEGER REFERENCES import_history(id) ON DELETE SET NULL`; su `import_history`: `hash_sha256 TEXT`, `conferma_automatica INTEGER NOT NULL DEFAULT 0`, `riconoscimento TEXT` (JSON di `Riconoscimento`), `attesa_inventario_fino TEXT` (UTC, `YYYY-MM-DD HH:MM:SS`), `annullato_il TEXT`. Gli **indici** sulle colonne nuove stanno solo in `schema_import_email.py`, mai in `schema.sql`: `init_db()` esegue `schema.sql` a ogni avvio prima delle migrazioni, e un indice su una colonna non ancora aggiunta ferma l'avvio.
- Stati di un import (il CHECK di `import_history.stato` non si tocca): in analisi = `processing`; **in anteprima** = `completed` con `completed_at IS NULL` (come oggi nell'import manuale); confermato = `completed_at` valorizzato; **in attesa dell'inventario** = `pending` + `attesa_inventario_fino` + nota in `errori_dettaglio`; **da assegnare** = `pending`, `struttura_id IS NULL`, file sotto `uploads/email_senza_struttura/`; fermo prima dell'analisi (coda piena, IA non consentita) = `pending` senza righe, con il motivo in `errori_dettaglio`; annullato = `annullato_il` valorizzato.
- Riconoscimento: **una** chiamata IA per file con la configurazione di **sistema** (`ai_service.get_ai_config(struttura_id=None, config=...)`, modello `model_email`), **fusa con la classificazione**: la risposta porta anche `tipo`. Motivo: il tipo serve prima dell'analisi per importare l'inventario prima delle verifiche, la struttura non è ancora nota (quindi nemmeno la sua configurazione IA), e il testo d'intestazione è già nel prompt. JSON atteso: `struttura_id`, `divisione_id`, `sicurezza` (`alta|media|bassa`), `motivo`, `tipo` (`inventario|verbale_manutenzione|verifica_elettrica|null`), `dati_letti` (`denominazione`, `indirizzo`, `citta`, `partita_iva`). Il codice non si fida: id inesistente, fuori perimetro, divisione di un'altra struttura, tipo JSON sbagliato, risposta illeggibile o eccezione ⇒ sicurezza `bassa`.
- Sicurezza derivata dal codice: `sicurezza_struttura` = quella dell'IA se l'id è valido, altrimenti `bassa`; `sicurezza_divisione` = quella dell'IA se la divisione è valida, `= sicurezza_struttura` se la struttura ha una sola divisione attiva (scelta d'ufficio), altrimenti `bassa`.
- **Struttura non `alta` ⇒ l'import nasce senza struttura** (`struttura_id NULL`, visibile solo al superadmin) e nessuna analisi parte: la proposta (struttura esistente o dati letti per una nuova) sta in `riconoscimento`; il superadmin assegna o crea. Così il contenuto di un file incerto non finisce davanti all'admin di una struttura che potrebbe non essere la sua.
- Mittenti ammessi: `From` (indirizzo da `email.utils.parseaddr`, confronto senza maiuscole) = utente con `attivo = 1`, `eliminato_il IS NULL`, ruolo `tecnico|admin|superadmin`. Perimetro: tecnico ⇒ `tecnici_strutture`; admin ⇒ `utenti.struttura_id`; superadmin ⇒ tutte; sempre solo strutture e divisioni con `attiva = 1`. In multi-struttura, sconosciuto o `utente` ⇒ messaggio segnato letto, `log_attivita(None, 'email_mittente_rifiutato', 'email', None, ..., struttura_id=None)`, riepilogo al superadmin, **nessuna risposta** al mittente.
- Struttura singola (= `email_monitor._struttura_unica()` non None): mittente non ammesso ⇒ **vecchio flusso identico a oggi** (`_process_email`, solo PDF, verbali e verifiche come ora); mittente ammesso ⇒ nuovo flusso con `struttura_fissa`: riconoscimento della struttura saltato (sicurezza `alta`), quello della divisione no. Il perimetro in questo caso è sempre e solo la struttura unica.
- Allegati: estensioni `import_bp.ALLOWED_IMPORT_EXT` (`xlsx, xls, pdf, csv`), `allegati.verifica()` su `werkzeug.datastructures.FileStorage(io.BytesIO(dati), filename=nome)`, al massimo `MAX_BYTE_ALLEGATO = 32 * 1024 * 1024` (come `MAX_CONTENT_LENGTH`). `MAX_ALLEGATI = 10` per messaggio, gli altri "ignorati" e citati. Parti `image/*` (loghi delle firme) ignorate in silenzio e non contate. Altri formati: citati come "formato non supportato".
- Doppioni: SHA-256 dei byte; un `import_history` con lo stesso `hash_sha256`, `struttura_id` nel perimetro del mittente (o `NULL` e stesso `imported_by`), `stato != 'failed'` e `annullato_il IS NULL` ⇒ file saltato **prima** della chiamata IA, voce "già ricevuto".
- Conferma automatica solo se `sicurezza_struttura == sicurezza_divisione == 'alta'` e `conferma_automatica.anomalie_bloccanti()` è vuota. Anomalie: sicurezza non alta; nessuna riga; righe `_errore` (pagina non analizzata); righe che non passano `valida_apparecchio`/`valida_verifica`; PDF scansionato con modello `NON_VERIFICATO`; verifiche con matricole non abbinate oltre `SOGLIA_NON_ABBINATE = 0`; inventario con abbinamento a un apparecchio di **un'altra divisione**; abbinamento incerto (`match_confidence < 1.0` o `_match_ambiguo`). Testi delle anomalie in italiano, citati nel riepilogo.
- Ordine: nello stesso messaggio prima tutti i riconoscimenti, poi le analisi in ordine `inventario` → altri → `verifica_elettrica`. Verifiche la cui **unica** anomalia sono le matricole non abbinate e la cui coppia (struttura, divisione) non ha avuto un inventario confermato nello stesso messaggio ⇒ attesa `ATTESA_INVENTARIO = timedelta(hours=24)`; chiave struttura + divisione, mittente indifferente.
- Tipo `verbale_manutenzione` su PDF con struttura `alta`: logica di oggi (`email_monitor`, `tipo_import='verbale_email'`), inserimento automatico solo se la struttura è `alta`; le righe non abbinate restano nella coda email come oggi. Su file non PDF: anteprima normale.
- Mail solo da `posta.invia`. Riepilogo a `stato_sistema.destinatari(conn, single)` + `config['email_import_notifiche']` (facoltativo, solo configurazione di sistema, in `LOCAL_CONFIG_KEYS`), senza doppioni; parte anche se il mittente è un superadmin. Uno per messaggio ricevuto e uno per ogni attesa risolta. Al mittente ammesso una conferma breve per messaggio: nome file ed esito, struttura solo per i file importati; mai motivo, anomalie, dati estratti o nomi di altre strutture. Link come percorso (`/import/<id>/preview`): non esiste un URL pubblico in configurazione (stessa scelta di `stato_sistema.componi_mail`).
- Attore delle azioni automatiche (`created_by`, `imported_by`, `log_attivita`) = mittente riconosciuto. Azioni di registro nuove: `import_automatico`, `email_mittente_rifiutato`, `import_annullato`, `import_assegnato`.
- Costi IA: un solo `UsoIA` per file. Se l'analisi gira subito sul provider principale, riconoscimento e analisi finiscono in **una** riga `uso_ia_principale` (origine `'email'`, provider/modello dell'analisi). Altrimenti il riconoscimento ha la sua riga (provider di sistema) sulla struttura indicata dall'IA se valida, e senza struttura valida va solo nel log applicativo. `ia_principale_consentita = 0` senza provider proprio ⇒ import fermo prima dell'analisi con `MESSAGGIO_PRINCIPALE_NON_CONSENTITO`.
- Quote: ogni analisi passa da `coda_import.prenota/rilascia` (o `avvia`), prenotata **prima** di scrivere file e record. Coda piena a metà messaggio ⇒ messaggio lasciato non letto, riepilogo parziale con voce "rimandato"; al giro dopo i file già fatti risultano "già ricevuto".
- Scheduler: nessun task nuovo; `_check_emails` (intervallo `email_check_interval_minutes`, 15) chiama `check_all_emails` e poi, sempre, `import_email.controlla_attese`.
- Annulla import: solo `conferma_automatica = 1`, entro `FINESTRA_GIORNI = 7` da `completed_at`, superadmin o admin di quella struttura, pagina di conferma + POST con CSRF + `log_attivita`. Cancella solo le righe con `import_id` = quell'import; bloccato con l'elenco dei motivi se sulle righe ci sono manutenzioni, documenti, accessori o verifiche di altri import, o modifiche (apparecchio con `updated_by` valorizzato, verifica con `log_attivita` `modifica`). Gli aggiornamenti ad apparecchi esistenti non si annullano.
- Struttura nuova: mai creata in automatico; solo dal form `/strutture/nuova?da_import=<id>` precompilato, da superadmin.
- Fuori ambito 3.0.0: codice segreto nell'oggetto (non implementato, nessuna chiave di configurazione); annullamento dei verbali email del vecchio flusso; `importa_installazione.py` non copia le colonne nuove (restano NULL: la deriva viene già segnalata da sé).
- Isolamento tenant come da CLAUDE.md; `import_history.struttura_id` resta la colonna autorevole. SQL con `?`. Ogni form POST con `{{ csrf_token() }}`. Testi UI, nomi, commenti e nomi dei test in italiano. Chiavi API mai in log, mail o messaggi.
- `riconoscimento_struttura.py`, `riepilogo_import_email.py`, `annulla_import.py`, `schema_import_email.py` senza Flask (lavorano su `sqlite3.Connection` / dict di config).
- File nuovi oltre ~200 righe: scritti da un subagent (CLAUDE.md, "Context discipline").
- `esempifile/` mai letto, copiato o citato; nei test solo documenti sintetici (CSV scritti nel test, fixture `pdf_verifiche_sintetico`).
- Test mirati per task (`python -m pytest tests/<file>.py -q`); la suite completa (~12 min) solo nel Task 12.
- Ogni commit termina con `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` ed è seguito da `git push`.

## Review Focus

1. **L'IA restituisce id "quasi giusti"**: `"3"`, `3.0`, `true`, una lista, o una divisione esistente ma di un'altra struttura del perimetro. `True` è un `int` in Python: va rifiutato esplicitamente; stringhe di sole cifre accettate; tutto il resto ⇒ `bassa`. Test: Task 2 `test_id_booleano_o_lista_rifiutato`, `test_id_stringa_numerica_accettato`, `test_divisione_di_altra_struttura_rifiutata`.
2. **`From` con nome visualizzato e maiuscole** (`"Mario Rossi" <Tecnico@Ditta.IT>`) o con due indirizzi: si usa solo l'indirizzo di `parseaddr`, minuscolo; un `From` illeggibile è un mittente sconosciuto. Test: Task 2 `test_mittente_con_nome_e_maiuscole`, `test_from_illeggibile_e_sconosciuto`.
3. **Loghi della firma** (PNG inline): non contano nei 10 allegati e non producono voci "ignorato" nel riepilogo. Test: Task 8 `test_immagini_della_firma_non_contano`.
4. **Messaggio ripreso dopo un'interruzione** (coda piena, crash fra un allegato e l'altro): resta `UNSEEN`, al giro dopo nessun doppione. Test: Task 8 `test_coda_piena_lascia_il_messaggio_non_letto`, `test_messaggio_ripreso_non_duplica`.
5. **Annullare un inventario i cui apparecchi sono già abbinati da verifiche in attesa**: `import_preview.apparecchio_match_id` non ha `ON DELETE`, la DELETE fallirebbe per FK. Gli abbinamenti vanno azzerati nella stessa transazione e le verifiche tornano "non abbinate". Test: Task 10 `test_annulla_con_verifiche_in_attesa_abbinate`.

---

### Task 1: Schema 3.0.0

**Files:**
- Create: `schema_import_email.py`
- Modify: `schema.sql` (colonne nelle `CREATE TABLE` di `apparecchi`, `manutenzioni`, `verifiche`, `import_history`, ciascuna **su una riga sua prima delle righe `FOREIGN KEY`**, nessun indice), `schema_ia.py:38` (`SCHEMA_VERSION_CORRENTE`), `models.py:482-955` (`apply_schema_updates`: chiamata DDL + terza soglia), `migrate.py` (funzioni `_applied_v3_0_0`/`_apply_v3_0_0`, voce in `MIGRATIONS`)
- Test: `tests/test_schema_import_email.py` (nuovo); aggiornare `tests/test_uso_ia_registro.py:132-187` (le asserzioni sulla versione **finale** diventano `SCHEMA_VERSION_CORRENTE`; quelle su `SCHEMA_VERSION_IA == 291` restano)

**Interfaces:**
- Produces (in `schema_import_email.py`, importa solo `sqlite3`):
  - `SCHEMA_VERSION_IMPORT_EMAIL = 300`
  - `COLONNE_IMPORT_EMAIL: tuple[tuple[str, str, str], ...]` — `(tabella, colonna, definizione)`, valori in Global Constraints.
  - `DDL_INDICI_IMPORT_EMAIL: list[str]` — `idx_apparecchi_import(import_id)`, `idx_verifiche_import(import_id)`, `idx_manutenzioni_import(import_id)`, `idx_import_history_hash(hash_sha256)`, `idx_import_history_attesa(attesa_inventario_fino)`; tutti `IF NOT EXISTS`.
  - `crea_colonne_import_email(conn) -> None` — idempotente, nessun commit.
  - `colonne_import_email_presenti(conn) -> bool`
- `schema_ia.SCHEMA_VERSION_CORRENTE = max(SCHEMA_VERSION_IMPIANTI, SCHEMA_VERSION_IA, SCHEMA_VERSION_IMPORT_EMAIL)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_schema_import_email.py`

Helper `_schema_2_9_3(percorso)`: legge `schema.sql`, toglie le righe che contengono una colonna di `COLONNE_IMPORT_EMAIL` (regex su `^\s*<colonna>\s`), `executescript` su un DB nuovo, `PRAGMA user_version = 291`. Simula un'installazione 2.9.3 senza dipendere da git.

```python
def test_colonne_presenti_su_installazione_nuova(conn):
    for tabella, colonna, _ in COLONNE_IMPORT_EMAIL:
        assert colonna in {r[1] for r in conn.execute(f"PRAGMA table_info({tabella})")}
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 300

def test_database_2_9_3_parte_e_migra(tmp_path, monkeypatch):
    # create_app() su un DB costruito da _schema_2_9_3: nessun RuntimeError di init_db
    assert colonne_import_email_presenti(c) and user_version == 300
    assert 'idx_apparecchi_import' in indici

def test_versione_resta_291_se_mancano_le_colonne(app, monkeypatch):
    monkeypatch.setattr(models, 'colonne_import_email_presenti', lambda c: False)
    # PRAGMA user_version = 291, apply_schema_updates() -> resta 291

def test_migrate_porta_a_300(tmp_path):
    # come test_uso_ia_registro.test_migrate_porta_a_291, partendo da _schema_2_9_3
    assert get_user_version(c) == 300 and colonne_import_email_presenti(c)

def test_cancellare_l_import_lascia_le_righe(conn, scenario_base):
    # import_history + apparecchio con import_id; DELETE import_history
    assert conn.execute('SELECT import_id FROM apparecchi WHERE id=?', (aid,)).fetchone()[0] is None

def test_tetto_dei_backup_e_300():
    from schema_ia import SCHEMA_VERSION_CORRENTE
    assert SCHEMA_VERSION_CORRENTE == 300
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_schema_import_email.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'schema_import_email'`.

- [ ] **Step 3: Implement**

`schema_import_email.py` sul modello di `schema_ia.py` (docstring che spiega perché gli indici non stanno in `schema.sql`). In `models.apply_schema_updates()`, accanto a `crea_tabelle_ia(db)`, chiamare `crea_colonne_import_email(db)` + commit; aggiungere a `soglie` la voce `(SCHEMA_VERSION_IMPORT_EMAIL, lambda: tabelle_impianti_presenti(db) and tabelle_ia_presenti(db) and colonne_import_email_presenti(db))`, importando la funzione **nel namespace di `models`** (il test la sostituisce lì). `migrate.py`: `Migration('v3.0.0', SCHEMA_VERSION_IMPORT_EMAIL, 'Import automatico via email: import_id sulle righe, hash, conferma automatica, attesa, annullamento', _applied_v3_0_0, _apply_v3_0_0)`, `_apply` = `crea_colonne_import_email(conn)` + `PRAGMA user_version = 300` + commit.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_schema_import_email.py tests/test_uso_ia_registro.py tests/test_migrazioni.py tests/test_versione_schema.py tests/test_schema_impianti_sync.py -q`
Expected: PASS (in `test_versione_schema.py` il solo `test_2_9_3_non_cambia_lo_schema` fallisce: rinominarlo ora in `test_3_0_0_alza_lo_schema_a_300` con `SCHEMA_VERSION_CORRENTE == 300`).

- [ ] **Step 5: Commit**

```bash
git add schema_import_email.py schema.sql schema_ia.py models.py migrate.py tests/test_schema_import_email.py tests/test_uso_ia_registro.py tests/test_versione_schema.py
git commit -m "feat(schema): colonne 3.0.0 per l'import automatico via email

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 2: Riconoscimento di mittente, struttura e divisione

**Files:**
- Create: `riconoscimento_struttura.py`
- Test: `tests/test_riconoscimento_struttura.py` (nuovo)

**Interfaces:**
- Produces (in `riconoscimento_struttura.py`, senza Flask):
  - `SICUREZZE = ('alta', 'media', 'bassa')`, `TIPI = ('inventario', 'verbale_manutenzione', 'verifica_elettrica')`, `RUOLI_AMMESSI = ('tecnico', 'admin', 'superadmin')`
  - `@dataclass(frozen=True) class Mittente`: `id: int, email: str, ruolo: str, struttura_id: int | None, nome: str`
  - `@dataclass(frozen=True) class StrutturaCandidata`: `id: int, nome: str, indirizzo: str | None, partita_iva: str | None, divisioni: tuple[tuple[int, str], ...]`
  - `@dataclass class Riconoscimento`: `struttura_id: int | None, divisione_id: int | None, sicurezza_struttura: str, sicurezza_divisione: str, tipo: str | None, motivo: str, dati_letti: dict`; metodi `struttura_alta() -> bool`, `tutto_alto() -> bool`, `in_json() -> str`, `@classmethod da_json(testo: str | None) -> Riconoscimento` (testo vuoto/illeggibile ⇒ tutto `bassa`), `@classmethod basso(motivo: str) -> Riconoscimento`.
  - `SISTEMA_RICONOSCIMENTO: str` — prompt di sistema: chiede **solo** il JSON con le chiavi di Global Constraints, di scegliere solo fra gli id elencati, `null` se nessuna corrisponde, `alta` solo se denominazione o P.IVA del documento/nome file coincidono senza ambiguità.
  - `indirizzo_mittente(intestazione_from: str) -> str` — `parseaddr`, minuscolo; `''` se non contiene `@`.
  - `trova_mittente(conn, indirizzo: str) -> Mittente | None` — solo `RUOLI_AMMESSI`, attivo, non eliminato.
  - `perimetro(conn, mittente: Mittente, struttura_fissa: int | None = None) -> list[StrutturaCandidata]`
  - `componi_richiesta(nome_file: str, oggetto: str, intestazione: str, perimetro: list[StrutturaCandidata]) -> str` — intestazione tagliata a 3000 caratteri; elenco "id, nome, indirizzo, P.IVA, divisioni (id: nome)".
  - `interpreta_risposta(testo: str, perimetro: list[StrutturaCandidata], struttura_fissa: int | None = None) -> Riconoscimento`
  - `riconosci(nome_file, oggetto, intestazione, perimetro, chiama: Callable[[str, str], str], struttura_fissa: int | None = None) -> Riconoscimento` — `chiama(sistema, testo_utente)` restituisce il testo del modello; qualunque eccezione ⇒ `Riconoscimento.basso("Riconoscimento non riuscito: <tipo eccezione>")` (mai il messaggio grezzo, che può contenere URL o chiavi). Perimetro vuoto ⇒ nessuna chiamata, `basso`.

- [ ] **Step 1: Write the failing tests** in `tests/test_riconoscimento_struttura.py`

Fixture `conn` + helper che crea: strutture Alfa (2 divisioni), Beta (1 divisione), Gamma (inattiva); utenti superadmin, admin di Alfa, tecnico assegnato ad Alfa e Gamma, utente semplice, tecnico disattivato. `chiama_finta(risposta)` restituisce sempre quel testo e registra le chiamate.

```python
def test_mittente_con_nome_e_maiuscole(conn):
    assert indirizzo_mittente('"Mario Rossi" <Tecnico@Ditta.IT>') == 'tecnico@ditta.it'
    assert trova_mittente(conn, 'tecnico@ditta.it').ruolo == 'tecnico'

def test_from_illeggibile_e_sconosciuto():
    assert indirizzo_mittente('nessun indirizzo') == ''

def test_ruolo_utente_e_disattivato_non_ammessi(conn):
    assert trova_mittente(conn, 'utente@x.it') is None
    assert trova_mittente(conn, 'spento@x.it') is None

def test_perimetro_per_ruolo(conn):
    # tecnico -> solo Alfa (Gamma inattiva); admin -> Alfa; superadmin -> Alfa, Beta
    assert [s.nome for s in perimetro(conn, tecnico)] == ['Alfa']

def test_perimetro_struttura_fissa(conn):
    assert [s.id for s in perimetro(conn, tecnico, struttura_fissa=beta)] == [beta]

def test_risposta_valida_alta():
    r = interpreta_risposta(json.dumps({'struttura_id': alfa, 'divisione_id': d1, 'sicurezza': 'alta',
                                        'motivo': 'nome file', 'tipo': 'inventario', 'dati_letti': {}}), per)
    assert r.tutto_alto() and r.tipo == 'inventario'

def test_struttura_fuori_perimetro_diventa_bassa():
    r = interpreta_risposta('{"struttura_id": <beta>, "sicurezza": "alta", ...}', perimetro_del_tecnico)
    assert r.struttura_id is None and r.sicurezza_struttura == 'bassa' and 'perimetro' in r.motivo

def test_divisione_di_altra_struttura_rifiutata():
    assert (r.struttura_id, r.divisione_id, r.sicurezza_divisione) == (alfa, None, 'bassa')

def test_struttura_con_una_sola_divisione_la_sceglie_d_ufficio():
    # Beta, divisione_id null, sicurezza alta -> divisione unica, alta
    assert r.divisione_id == div_beta and r.sicurezza_divisione == 'alta'

def test_id_booleano_o_lista_rifiutato():
    for valore in (True, [alfa], {'id': alfa}, 3.5):
        assert interpreta_risposta(json.dumps({'struttura_id': valore, 'sicurezza': 'alta'}), per).struttura_id is None

def test_id_stringa_numerica_accettato():
    assert interpreta_risposta(json.dumps({'struttura_id': str(alfa), 'sicurezza': 'alta', 'divisione_id': d1}), per).struttura_id == alfa

def test_sicurezza_e_tipo_sconosciuti():
    r = interpreta_risposta('{"struttura_id": <alfa>, "sicurezza": "certissima", "tipo": "fattura"}', per)
    assert r.sicurezza_struttura == 'bassa' and r.tipo is None

def test_risposta_non_json_e_bassa():
    assert interpreta_risposta('Non lo so', per).sicurezza_struttura == 'bassa'

def test_json_dentro_blocco_markdown_accettato():
    assert interpreta_risposta('```json\n{...alta...}\n```', per).struttura_id == alfa

def test_nessuna_corrispondenza_conserva_i_dati_letti():
    r = interpreta_risposta('{"struttura_id": null, "sicurezza": "bassa", "dati_letti": {"denominazione": "Studio Nuovo", "partita_iva": "01234567890"}}', per)
    assert r.struttura_id is None and r.dati_letti['partita_iva'] == '01234567890'

def test_struttura_fissa_ignora_la_risposta_sulla_struttura():
    r = interpreta_risposta('{"struttura_id": 999, "divisione_id": <d_beta>, "sicurezza": "media"}', per_beta, struttura_fissa=beta)
    assert (r.struttura_id, r.sicurezza_struttura) == (beta, 'alta')

def test_errore_del_modello_diventa_bassa_senza_dettagli():
    def esplode(s, t): raise RuntimeError('https://api?key=SEGRETA')
    r = riconosci('f.csv', 'ogg', 'testo', per, esplode)
    assert r.sicurezza_struttura == 'bassa' and 'SEGRETA' not in r.motivo

def test_perimetro_vuoto_non_chiama_il_modello():
    assert riconosci('f.csv', '', '', [], chiama).sicurezza_struttura == 'bassa' and chiama.chiamate == []

def test_richiesta_contiene_solo_il_perimetro():
    testo = componi_richiesta('Studio Alfa.xlsx', 'Verifiche', 'intestazione', perimetro_del_tecnico)
    assert 'Alfa' in testo and 'Beta' not in testo

def test_andata_e_ritorno_json():
    assert Riconoscimento.da_json(r.in_json()) == r
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_riconoscimento_struttura.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'riconoscimento_struttura'`.

- [ ] **Step 3: Implement `riconoscimento_struttura.py`**

Estrazione del JSON: stessa tecnica di `ai_service._parse_json_response(array=False)` riscritta qui (il modulo non importa `ai_service`, che porta con sé httpx e la configurazione). Conversione id: `bool` rifiutato prima di `int`; `int` o `str.isdigit()` accettati; il resto `None`. `motivo` tagliato a 300 caratteri.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_riconoscimento_struttura.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add riconoscimento_struttura.py tests/test_riconoscimento_struttura.py
git commit -m "feat(email): riconoscimento di mittente, struttura e divisione

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 3: Esecuzione dell'import fuori dalla richiesta

**Files:**
- Create: `import_esecuzione.py`
- Modify: `models.py:994-1054` (`apparecchio_accessibile`, `divisione_accessibile` delegano alle nuove funzioni), `import_bp.py:862-1290` (`esegui` usa il servizio; `_execute_inventario`, `_execute_verbali`, `_execute_verifiche`, `_rimuovi_file_copiati` spostati), `import_bp.py:1437-1550` (`email_conferma`: `import_id` sulla manutenzione inserita)
- Test: `tests/test_import_esecuzione.py` (nuovo)

**Interfaces:**
- Produces in `models.py`:
  - `apparecchio_nel_perimetro(apparecchio_id: int, struttura_id: int | None, ruolo: str, divisioni_ids: Iterable[int]) -> dict | None`
  - `divisione_nel_perimetro(divisione_id: int, struttura_id: int | None, ruolo: str, divisioni_ids: Iterable[int]) -> dict | None`
  — stessa semantica di oggi (`struttura_id None` ⇒ tutto solo per `superadmin`; il controllo per divisione solo per i ruoli fuori da `admin|superadmin|tecnico`). `apparecchio_accessibile(id)` / `divisione_accessibile(id)` restano con la stessa firma e chiamano queste con i valori di `g`.
- Produces in `import_esecuzione.py` (richiede contesto applicativo, mai `g`/`request`):
  - `@dataclass(frozen=True) class Esecutore`: `utente_id: int, ruolo: str, struttura_id: int | None, divisioni_ids: tuple[int, ...] = (), ip: str | None = None`
  - `@dataclass class Scelte`: `apparecchio: dict[int, int]` (riga → apparecchio scelto a mano), `crea_nuovo: dict[int, dict]` (riga → `{'marca','modello','matricola','descrizione','divisione_id'}`)
  - `@dataclass class EsitoEsecuzione`: `importate: int = 0, errori: int = 0, apparecchi_inseriti: list[int], apparecchi_aggiornati: list[int], apparecchi_invariati: list[int], verifiche_inserite: list[int], manutenzioni_inserite: list[int]` (liste con `default_factory=list`)
  - `esegui_import(import_rec: dict, righe_ids: list[int], esecutore: Esecutore, scelte: Scelte | None = None, *, uploads_path: str) -> EsitoEsecuzione` — `ValueError` per un `tipo_import` sconosciuto.
  - `chiudi_import(import_rec: dict, esito: EsitoEsecuzione, esecutore: Esecutore, *, automatica: bool = False) -> None` — in una `transazione()`: `stato='completed'`, `righe_importate`, `righe_errori`, `completed_at=datetime('now')`, `attesa_inventario_fino=NULL`, `conferma_automatica = 1 if automatica else 0`; `log_attivita(esecutore.utente_id, 'import_automatico' if automatica else 'import_esecuzione', 'import_history', id, ..., esecutore.ip, struttura_id=import_rec['struttura_id'])`.
- Produces in `import_bp.py`: `_esecutore_da_richiesta() -> Esecutore`, `_scelte_da_form(form, righe_ids: list[int]) -> Scelte` (chiavi di oggi: `apparecchio_id_<id>`, `crea_nuovo_<id>`, `nuovo_*_<id>`).

- [ ] **Step 1: Write the failing tests** in `tests/test_import_esecuzione.py`

Fixture: struttura con due divisioni, un apparecchio esistente, un admin; helper `_import_con_righe(tipo, righe)` che scrive `import_history` (stato `completed`, `completed_at NULL`) e `import_preview`.

```python
def test_esecuzione_senza_richiesta(app):
    with app.app_context():                      # nessun test_request_context
        esito = esegui_import(rec, ids, Esecutore(admin, 'admin', sid), uploads_path=...)
    assert esito.importate == 2 and len(esito.apparecchi_inseriti) == 2
    assert created_by delle schede == admin

def test_import_id_sulle_righe_inserite(app):
    # inventario -> apparecchi.import_id; verifiche (con crea_nuovo) -> verifiche.import_id
    # e apparecchi.import_id; verbali -> manutenzioni.import_id
    assert {r['import_id'] for r in nuove_righe} == {import_id}

def test_apparecchio_invariato_non_aggiornato(app):
    # riga abbinata con valori gia' presenti sulla scheda
    assert esito.apparecchi_invariati == [aid] and scheda['updated_by'] is None

def test_apparecchio_aggiornato_elencato(app):
    assert esito.apparecchi_aggiornati == [aid] and scheda['updated_by'] == admin

def test_esecutore_di_altra_struttura_non_tocca_l_apparecchio(app):
    esito = esegui_import(rec_verifiche, ids, Esecutore(admin_b, 'admin', sid_b), uploads_path=...)
    assert esito.importate == 0 and nessuna verifica inserita

def test_chiudi_import_automatico(app):
    chiudi_import(rec, esito, Esecutore(tecnico, 'tecnico', sid), automatica=True)
    assert (conferma_automatica, attesa_inventario_fino) == (1, None) and completed_at
    assert log_attivita ultima azione == 'import_automatico' and struttura_id == sid

def test_rotta_esegui_invariata(client, app):
    # POST /import/<id>/esegui come admin: stesso redirect e flash di oggi, import_id scritto
    assert 'Import completato: 2 importati, 0 errori.' in pagina

def test_conferma_email_scrive_import_id(client, app):
    # POST /import/email/<id>/conferma su un verbale_email in coda
    assert manutenzione['import_id'] == import_id
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_import_esecuzione.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'import_esecuzione'`.

- [ ] **Step 3: Implement**

Spostare i tre `_execute_*` in `import_esecuzione.py` come `_esegui_inventario`, `_esegui_verbali`, `_esegui_verifiche` con queste sole sostituzioni: `g.user['id']` → `esecutore.utente_id`; `request.form.get(...)` → `scelte`; `request.remote_addr` → `esecutore.ip`; `current_app.config['UPLOADS_PATH']` → `uploads_path`; `apparecchio_accessibile(x)` → `apparecchio_nel_perimetro(x, esecutore.struttura_id, esecutore.ruolo, esecutore.divisioni_ids)` (idem per le divisioni); `getattr(g, 'struttura_id', None) or div_row['struttura_id']` → `esecutore.struttura_id or div_row['struttura_id']`; `import_id` in ogni `INSERT`. Nel ramo "abbinato" dell'inventario: si legge la scheda, si calcolano i valori dopo i `COALESCE` in Python e, se nessuna colonna cambia, niente `UPDATE` e id in `apparecchi_invariati`. Commenti M03/M14 conservati. `esegui()` in `import_bp` diventa: `esito = esegui_import(...)`, `chiudi_import(...)`, stesso flash e redirect. `_rimuovi_file_copiati` usa il logger del modulo.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_import_esecuzione.py tests/test_import_isolamento.py tests/test_validazione_import.py tests/test_matricola_ambigua.py tests/test_scope_divisione.py tests/test_import_email_righe.py tests/test_transazioni.py tests/test_isolamento.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add import_esecuzione.py models.py import_bp.py tests/test_import_esecuzione.py
git commit -m "refactor(import): esecuzione con esecutore esplicito e import_id sulle righe

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 4: Pipeline di analisi riusabile dalla posta

**Files:**
- Modify: `import_bp.py:373-526` (`_run_import_async`, `_classifica_e_analizza`, `_analizza_estratto`, `_registra_uso_import`), `import_bp.py:717-758` (dopo `_match_apparecchi`), `ai_service.py` (sezione classificazione, ~1278-1410)
- Test: `tests/test_pipeline_email.py` (nuovo)

**Interfaces:**
- Produces in `import_bp.py`:
  - `analizza_import(import_id, filepath, ext, orig_name, safe_name, divisione_id, cfg_ia, timestamp, user_id, remote_addr, uploads_path, struttura_id, uso, tipo_noto: str | None = None) -> None` — è `_classifica_e_analizza` rinominata e pubblica (alias `_classifica_e_analizza = analizza_import` per i test esistenti); `tipo_noto` in `TIPI` salta la sola chiamata di classificazione in `_analizza_estratto` (il controllo `capacita_pdf` sui PDF scansionati resta).
  - `_run_import_async(..., struttura_id=None, uso=None, origine='import', tipo_noto=None)` — passa `tipo_noto` e `origine` avanti.
  - `_registra_uso_import(cfg_ia, uso, import_id, filepath, ext, struttura_id, divisione_id, user_id, origine='import')`
  - `riabbina_anteprima(import_id: int, struttura_id: int) -> int` — rilegge le righe `pending` di `import_preview`, rifà `_match_apparecchi`, aggiorna `apparecchio_match_id`/`match_confidence` e `dati_estratti` (`_match_ambiguo`); restituisce le righe senza `_errore` ancora non abbinate.
- Produces in `ai_service.py`:
  - `riconosci_documento(cfg_ia: dict, sistema: str, testo_utente: str, *, uso: UsoIA | None = None, pdf_path: str | None = None) -> str` — modello `cfg_ia['model_email']`, budget `budget_classificazione`, `_chiama_con_pdf` se `pdf_path`; risposta troncata ⇒ testo parziale (come `_testo_classificazione`).
  - `intestazione_documento(filepath: str, ext: str, max_caratteri: int = 3000) -> str` — PDF: testo della prima pagina (`extract_text_from_pdf_page(filepath, 0)`, `''` se illeggibile); xlsx/xls/csv: le prime 40 righe di `extract_text_from_file`.
  - `prima_pagina_pdf(filepath: str, destinazione: str) -> str` — scrive solo la prima pagina con `pypdf`, restituisce il percorso.

- [ ] **Step 1: Write the failing tests** in `tests/test_pipeline_email.py`

```python
def test_tipo_noto_salta_la_classificazione(app, tmp_path, monkeypatch):
    monkeypatch.setattr(ai_service, 'classify_document_type', _esplode)
    monkeypatch.setattr(ai_service, 'analyze_inventory_with_ai', lambda *a, **k: (righe, '[]'))
    import_bp.analizza_import(..., tipo_noto='inventario')
    assert rec['tipo_import'] == 'inventario' and rec['stato'] == 'completed' and n_preview == 2

def test_tipo_noto_assente_classifica_come_oggi(app, tmp_path, monkeypatch):
    # classify_document_type chiamato una volta
    assert chiamate == 1

def test_registro_uso_con_origine_email(app, monkeypatch):
    import_bp._registra_uso_import(cfg_principale, uso_con_token, iid, f, 'csv', sid, did, uid, origine='email')
    assert riga['origine'] == 'email'

def test_riabbina_anteprima_aggancia_apparecchi_nuovi(app):
    # preview di verifiche con matricola X non abbinata; poi INSERT apparecchio X
    assert import_bp.riabbina_anteprima(iid, sid) == 0 and riga['apparecchio_match_id'] == nuovo

def test_riabbina_ignora_le_righe_con_errore(app):
    assert import_bp.riabbina_anteprima(iid, sid) == 1   # una non abbinata, una _errore

def test_intestazione_csv_prime_righe(tmp_path):
    # CSV di 100 righe
    assert 'riga 39' in testo and 'riga 41' not in testo

def test_intestazione_pdf_prima_pagina(pdf_verifiche_sintetico):
    assert ai_service.intestazione_documento(str(pdf_verifiche_sintetico), 'pdf')
    # contiene solo il testo della pagina 1

def test_prima_pagina_pdf_scrive_una_pagina(pdf_verifiche_sintetico, tmp_path):
    assert ai_service.get_pdf_page_count(ai_service.prima_pagina_pdf(str(pdf_verifiche_sintetico), str(tmp_path))) == 1

def test_riconosci_documento_usa_model_email_e_conta_uso(monkeypatch):
    # _chiama_ia finto: verifica modello == cfg['model_email'], restituisce RispostaIA con token
    assert testo == '{"x": 1}' and uso.chiamate == 1 and uso.token_input == 10
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_pipeline_email.py -q`
Expected: FAIL, `AttributeError: module 'import_bp' has no attribute 'analizza_import'`.

- [ ] **Step 3: Implement** le firme sopra; `_analizza_estratto` riceve `tipo_noto` e, se valido, imposta `doc_type = tipo_noto` dopo il blocco `capacita_pdf`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_pipeline_email.py tests/test_ai_pipeline.py tests/test_ia_principale.py tests/test_uso_ia_registro.py tests/test_capacita_modello.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add import_bp.py ai_service.py tests/test_pipeline_email.py
git commit -m "feat(import): analisi con tipo gia' noto, riabbinamento e intestazione del documento

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 5: Anomalie bloccanti e conferma automatica

**Files:**
- Create: `conferma_automatica.py`
- Test: `tests/test_conferma_automatica.py` (nuovo)

**Interfaces:**
- Consumes: Task 2 `Riconoscimento`; Task 3 `Esecutore`, `EsitoEsecuzione`, `esegui_import`, `chiudi_import`.
- Produces (richiede contesto applicativo):
  - `SOGLIA_NON_ABBINATE = 0`
  - `@dataclass(frozen=True) class Anomalia`: `codice: str, testo: str` — codici: `sicurezza_struttura`, `sicurezza_divisione`, `nessuna_riga`, `errori_analisi`, `righe_non_valide`, `pdf_non_verificato`, `matricole_non_abbinate`, `apparecchio_altra_divisione`, `abbinamento_incerto`.
  - `anomalie_bloccanti(import_rec: dict, riconoscimento: Riconoscimento, *, pdf_non_verificato: bool = False) -> list[Anomalia]` — legge le righe `pending` di `import_preview`; per `matricole_non_abbinate` il testo elenca le matricole (al massimo 20, poi "e altre N").
  - `solo_matricole_mancanti(anomalie: list[Anomalia]) -> bool`
  - `conferma(import_rec: dict, esecutore: Esecutore, *, uploads_path: str) -> EsitoEsecuzione` — `esegui_import` su tutte le righe `pending` (nessuna `Scelte`), poi `chiudi_import(..., automatica=True)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_conferma_automatica.py`

Helper `_anteprima(tipo, righe, divisione_id)` che scrive record + `import_preview` come `_salva_anteprima`/`_run_inventario`; `R_ALTA = Riconoscimento(sid, did, 'alta', 'alta', tipo, 'ok', {})`.

```python
def test_nessuna_anomalia_con_sicurezza_alta(app):
    assert anomalie_bloccanti(rec, R_ALTA) == []

def test_sicurezza_non_alta_blocca(app):
    assert {a.codice for a in anomalie_bloccanti(rec, replace(R_ALTA, sicurezza_divisione='media'))} == {'sicurezza_divisione'}

def test_matricole_non_abbinate_sono_l_unica_anomalia(app):
    a = anomalie_bloccanti(rec_verifiche_una_non_abbinata, R_ALTA)
    assert solo_matricole_mancanti(a) and 'MAT-X' in a[0].testo

def test_riga_con_errore_di_pagina_blocca(app):            # dati con '_errore': True
    assert 'errori_analisi' in codici

def test_riga_non_valida_blocca(app):                      # inventario senza marca
    assert 'righe_non_valide' in codici

def test_pdf_non_verificato_blocca(app):
    assert 'pdf_non_verificato' in codici(anomalie_bloccanti(rec, R_ALTA, pdf_non_verificato=True))

def test_apparecchio_di_altra_divisione_blocca(app):       # match su scheda della divisione 2
    assert 'apparecchio_altra_divisione' in codici

def test_abbinamento_per_descrizione_o_ambiguo_blocca(app):  # match_confidence 0.5; _match_ambiguo
    assert 'abbinamento_incerto' in codici

def test_nessuna_riga_blocca(app):
    assert codici == {'nessuna_riga'}

def test_conferma_inserisce_tutte_le_righe_e_chiude(app):
    esito = conferma(rec, Esecutore(tecnico, 'tecnico', sid), uploads_path=...)
    assert esito.importate == 2 and rec_dopo['conferma_automatica'] == 1 and rec_dopo['completed_at']
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_conferma_automatica.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'conferma_automatica'`.

- [ ] **Step 3: Implement `conferma_automatica.py`** — validazione con `valida_apparecchio`/`valida_verifica` (`validazione_dominio`), nessuna scrittura in `anomalie_bloccanti`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_conferma_automatica.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add conferma_automatica.py tests/test_conferma_automatica.py
git commit -m "feat(import): anomalie bloccanti e conferma automatica

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 6: Riepilogo al superadmin e conferma al mittente

**Files:**
- Create: `riepilogo_import_email.py`
- Modify: `app.py:76-96` (`LOCAL_CONFIG_KEYS` + `'email_import_notifiche'`), `config.local.example.json` (`"email_import_notifiche": ""` dopo `alert_email_to`), `admin.py:~788` (salvataggio del campo), `templates/admin/configurazione.html:~247` (campo "Indirizzo aggiuntivo per i riepiloghi degli import via email", `type="email"`)
- Test: `tests/test_riepilogo_import_email.py` (nuovo)

**Interfaces:**
- Produces (senza Flask):
  - `ESITI = ('importato', 'da_confermare', 'in_attesa', 'gia_ricevuto', 'scartato', 'ignorato', 'fallito', 'rimandato')`
  - `@dataclass class VoceFile`: `filename: str, esito: str, import_id: int | None = None, tipo: str | None = None, struttura_nome: str | None = None, divisione_nome: str | None = None, motivo: str = '', conteggi: dict = {}, aggiornati: list[str] = [], anomalie: list[str] = [], nota: str | None = None` (factory per i mutabili). `conteggi` chiavi: `inseriti`, `aggiornati`, `gia_presenti`, `verifiche`, `manutenzioni`.
  - `@dataclass class RiepilogoMessaggio`: `mittente: str, mittente_nome: str | None, oggetto: str, ricevuto_il: str, voci: list[VoceFile], rifiutato: bool = False`
  - `componi_riepilogo(r: RiepilogoMessaggio) -> tuple[str, str]` — oggetto `"[Custode] Import da email: <n> importati, <m> da confermare"`, oppure `"[Custode] Mail rifiutata da <indirizzo>"` se `rifiutato`; corpo con mittente, quando, e per ogni voce: file, tipo, struttura/divisione e motivo, conteggi, apparecchi aggiornati (non annullabili), anomalie, `Apri: /import/<id>/preview`; per `in_attesa` la scadenza.
  - `componi_conferma_mittente(r: RiepilogoMessaggio) -> tuple[str, str]` — oggetto `"Custode: ricevuti <n> file"`; per voce solo `filename` + "importato in <struttura_nome>" / "in attesa di revisione" / "già ricevuto" / "non elaborato".
  - `destinatari_riepilogo(conn, config: dict) -> list[str]` — `stato_sistema.destinatari(conn, bool(config.get('single_struttura')))` + `config.get('email_import_notifiche')`, minuscoli, senza doppioni, ordine stabile.
  - `invia_riepiloghi(config: dict, conn, r: RiepilogoMessaggio, indirizzo_mittente: str | None) -> None` — un `MIMEText` nuovo per indirizzo (come la diagnosi notturna), via `posta.invia`; conferma al mittente solo se `not r.rifiutato` e `indirizzo_mittente`. Non solleva.

- [ ] **Step 1: Write the failing tests** in `tests/test_riepilogo_import_email.py`

```python
def test_riepilogo_elenca_file_struttura_motivo_conteggi_e_link():
    oggetto, testo = componi_riepilogo(r_con_una_voce_importata)
    assert 'inventario_alfa.xlsx' in testo and 'Alfa' in testo and 'nome del file' in testo
    assert '/import/12/preview' in testo and '3 inseriti' in testo

def test_oggetto_conta_importati_e_da_confermare():
    assert oggetto == '[Custode] Import da email: 1 importati, 1 da confermare'

def test_attesa_mostra_la_scadenza():
    assert '2026-12-03 10:00' in testo

def test_conferma_mittente_senza_motivo_ne_anomalie():
    _, testo = componi_conferma_mittente(r)
    assert 'importato in Alfa' in testo and 'in attesa di revisione' in testo
    assert 'nome del file' not in testo and 'MAT-X' not in testo and 'Beta' not in testo

def test_destinatari_superadmin_piu_indirizzo_di_sistema_senza_doppioni(conn):
    assert destinatari_riepilogo(conn, {'email_import_notifiche': 'SA@x.it'}) == ['sa@x.it']
    assert destinatari_riepilogo(conn, {'email_import_notifiche': 'ufficio@x.it'}) == ['sa@x.it', 'ufficio@x.it']

def test_mittente_rifiutato_nessuna_risposta(conn, monkeypatch):
    invii = []; monkeypatch.setattr(posta, 'invia', lambda cfg, a, m: invii.append(a) or True)
    invia_riepiloghi(cfg, conn, replace(r, rifiutato=True), 'estraneo@x.it')
    assert 'estraneo@x.it' not in invii and invii

def test_chiave_di_sistema(client):
    import app
    assert 'email_import_notifiche' in app.LOCAL_CONFIG_KEYS
    # POST di /admin/configurazione come superadmin -> APP_CONFIG['email_import_notifiche'] salvato
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_riepilogo_import_email.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'riepilogo_import_email'`.

- [ ] **Step 3: Implement** il modulo e il campo di configurazione (solo nella pagina globale, già dietro `@operazione_globale_required`; non va in `strutture_config`).

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_riepilogo_import_email.py tests/test_posta.py tests/test_config_ai_unificata.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add riepilogo_import_email.py app.py config.local.example.json admin.py templates/admin/configurazione.html tests/test_riepilogo_import_email.py
git commit -m "feat(email): riepilogo degli import al superadmin e conferma al mittente

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 7: Import di un singolo allegato

**Files:**
- Create: `import_email.py`
- Modify: `email_monitor.py:177-541` (estrarre il ramo verbali e il salvataggio, senza cambiarne il comportamento)
- Test: `tests/test_import_email_file.py` (nuovo)

**Interfaces:**
- Consumes: Task 2 (`Mittente`, `StrutturaCandidata`, `Riconoscimento`, `riconosci`, `componi_richiesta`, `SISTEMA_RICONOSCIMENTO`), Task 3 (`Esecutore`), Task 4 (`analizza_import`, `_registra_uso_import`, `ai_service.riconosci_documento`, `intestazione_documento`, `prima_pagina_pdf`), Task 5 (`anomalie_bloccanti`, `solo_matricole_mancanti`, `conferma`), Task 6 (`VoceFile`).
- Produces in `email_monitor.py`:
  - `_scarica_messaggio(mail, msg_id) -> email.message.Message` — le righe 187-197 di oggi (solleva sugli stessi errori); `_process_email` la usa.
  - `_inserisci_verbale_pdf(pdf_path, safe_base, pdf_text, scanned_pdf, cfg_ia, ai_model, uso, divisione_id, struttura_id, db_path, app_config, *, inserisci: bool = True) -> tuple[list, str, list, int, int | None]` — `(parsed_items, ai_response, righe_preview, importati, ultimo_apparecchio_id)`; il ramo `else` di oggi (righe 409-498). Con `inserisci=False` ogni riga abbinata diventa `pending` con nota `"In attesa di conferma: struttura non riconosciuta con certezza"`.
  - `_save_email_import(..., imported_by=None, hash_sha256=None, riconoscimento=None)` — parametri nuovi in coda, default invariati.
- Produces in `import_email.py` (richiede contesto applicativo):
  - `MAX_ALLEGATI = 10`, `MAX_BYTE_ALLEGATO = 32 * 1024 * 1024`, `ATTESA_INVENTARIO = timedelta(hours=24)`, `CARTELLA_SENZA_STRUTTURA = 'email_senza_struttura'`
  - `@dataclass class AllegatoEmail`: `filename: str, dati: bytes, ext: str, hash_sha256: str`
  - `@dataclass class ContestoMessaggio`: `mittente: Mittente, perimetro: list[StrutturaCandidata], oggetto: str, indirizzo: str, app_config: dict, cfg_sistema: dict, struttura_fissa: int | None, uploads_path: str, db_path: str`
  - `@dataclass class FileRiconosciuto`: `allegato: AllegatoEmail, percorso_tmp: str, riconoscimento: Riconoscimento, uso: UsoIA, scansionato: bool`
  - `class CodaPiena(Exception)`
  - `riconosci_file(allegato: AllegatoEmail, ctx: ContestoMessaggio) -> FileRiconosciuto` — salva in una cartella `tempfile.mkdtemp()`, `intestazione_documento`, riconoscimento con `chiama = lambda s, t: ai_service.riconosci_documento(ctx.cfg_sistema, s, t, uso=uso, pdf_path=...)`; PDF senza testo ⇒ `prima_pagina_pdf`, ma se `capacita_pdf(ctx.cfg_sistema, model_email)` è `SOLO_TESTO` nessuna chiamata e `Riconoscimento.basso('PDF scansionato: il modello di sistema non legge i PDF')`.
  - `importa_file(fr: FileRiconosciuto, ctx: ContestoMessaggio, inventari_confermati: set[tuple[int, int]]) -> VoceFile` — percorso deciso (in ordine):
    1. `not riconoscimento.struttura_alta()` ⇒ file in `uploads/email_senza_struttura/<nome_file_unico>`, record `pending`, `struttura_id NULL`, `divisione_id NULL`, nessuna analisi; voce `da_confermare`, nota "struttura da assegnare".
    2. `cfg = get_ai_config(sid, config)`; `check_ai_configured(cfg_ia=cfg, uso='import')` fallisce ⇒ record `pending` con il messaggio in `errori_dettaglio`, nessuna riga; voce `da_confermare`.
    3. `tipo == 'verbale_manutenzione'` ed `ext == 'pdf'` ⇒ `_inserisci_verbale_pdf(..., inserisci=True)` (la struttura qui è sempre `alta`) + `_save_email_import(...)`; voce `importato` se tutte le righe sono entrate, altrimenti `da_confermare`.
    4. altrimenti `coda_import.prenota(sid, config)` (False ⇒ `CodaPiena`, nulla scritto); file in `upload_subdir('import', sid)`, `INSERT import_history` (`processing`, `email_from`, `email_subject`, `imported_by = mittente.id`, `hash_sha256`, `riconoscimento`, `tipo_documento = ext`); `analizza_import(..., tipo_noto=riconoscimento.tipo)` in `try/finally: coda_import.rilascia(sid)`; record `failed` ⇒ voce `fallito` con `errori_dettaglio`.
    5. `anomalie_bloccanti(rec, ric, pdf_non_verificato=...)`: vuota e `tutto_alto()` ⇒ `conferma(rec, Esecutore(mittente.id, mittente.ruolo, sid), ...)`, voce `importato` con conteggi da `EsitoEsecuzione` (`gia_presenti` = `apparecchi_invariati`); se tipo inventario, `(sid, did)` aggiunto a `inventari_confermati`.
    6. `tipo_import == 'verifica_elettrica'`, `solo_matricole_mancanti(...)`, `(sid, did) not in inventari_confermati` ⇒ `stato='pending'`, `attesa_inventario_fino = adesso + ATTESA_INVENTARIO`, `errori_dettaglio = "In attesa dell'inventario di <struttura>/<divisione> fino al <data>"`; voce `in_attesa`.
    7. altrimenti resta in anteprima; voce `da_confermare` con le anomalie.
    Registro d'uso: regola di Global Constraints (un `UsoIA` per file; `_registra_uso_import(..., origine='email')` con la cfg dell'analisi se principale; altrimenti `registra_uso_principale` col provider di sistema sulla struttura valida, o solo `logger.info`). Nessuna mail qui.

- [ ] **Step 1: Write the failing tests** in `tests/test_import_email_file.py`

Fixture: strutture Alfa (divisioni A1, A2) e Beta; tecnico assegnato a entrambe; CSV sintetico scritto nel test; `ai_service.riconosci_documento` sostituito da una risposta JSON fissa; `analyze_inventory_with_ai`/`analyze_verifiche_with_ai` da elenchi fissi; config di sistema anthropic con chiave finta. `_ctx(...)` costruisce `ContestoMessaggio`.

```python
def test_inventario_con_sicurezza_alta_si_conferma_da_solo(app):
    voce = importa_file(riconosci_file(csv_inventario, ctx), ctx, set())
    assert voce.esito == 'importato' and voce.conteggi['inseriti'] == 2
    assert rec['conferma_automatica'] == 1 and rec['imported_by'] == tecnico and rec['hash_sha256']
    assert {a['import_id'] for a in nuovi} == {rec['id']} and {a['created_by'] for a in nuovi} == {tecnico}
    assert ultima azione log_attivita == 'import_automatico'

def test_struttura_media_nasce_senza_struttura_e_non_analizza(app, monkeypatch):
    monkeypatch.setattr(ai_service, 'analyze_inventory_with_ai', _esplode)
    assert voce.esito == 'da_confermare' and rec['struttura_id'] is None
    assert rec['filepath'].startswith('email_senza_struttura/') and n_preview == 0

def test_divisione_incerta_resta_in_anteprima(app):
    assert (rec['stato'], rec['completed_at'], rec['divisione_id']) == ('completed', None, None)
    assert voce.esito == 'da_confermare' and n_apparecchi_nuovi == 0

def test_apparecchio_di_altra_divisione_resta_in_anteprima(app):
    assert 'apparecchio_altra_divisione' in testo anomalie della voce

def test_verifiche_con_matricole_mancanti_aspettano(app):
    assert voce.esito == 'in_attesa' and rec['stato'] == 'pending' and rec['attesa_inventario_fino']

def test_verifiche_dopo_inventario_confermato_non_aspettano(app):
    voce = importa_file(fr_verifiche, ctx, {(alfa, a1)})
    assert voce.esito == 'da_confermare' and rec['attesa_inventario_fino'] is None

def test_ia_principale_non_consentita_si_ferma_con_il_messaggio(app):
    assert (rec['stato'], rec['errori_dettaglio']) == ('pending', MESSAGGIO_PRINCIPALE_NON_CONSENTITO)
    assert una riga uso_ia_principale origine 'email' su Alfa (il riconoscimento)

def test_un_solo_registro_d_uso_per_file_sul_principale(app):
    assert righe uso con import_id == 1 and token_input == ric + analisi

def test_costo_senza_struttura_solo_nel_log(app, caplog):
    assert n uso_ia_principale == 0 and 'riconoscimento' in caplog.text

def test_verbale_pdf_usa_la_logica_di_oggi(app, pdf_verifiche_sintetico, monkeypatch):
    # riconoscimento tipo verbale_manutenzione; parse_verbale_with_ai finto con matricola nota
    assert rec['tipo_import'] == 'verbale_email' and manutenzione['verbale_path'] and rec['imported_by'] == tecnico

def test_coda_piena_solleva_senza_scrivere_nulla(app, monkeypatch):
    monkeypatch.setattr(coda_import, 'prenota', lambda *a: False)
    with pytest.raises(CodaPiena): importa_file(fr, ctx, set())
    assert n_import_history == 0 and nessun file in uploads/strutture

def test_pdf_scansionato_e_modello_solo_testo_non_chiama(app, monkeypatch):
    assert fr.riconoscimento.sicurezza_struttura == 'bassa' and chiamate_ia == 0

def test_vecchio_flusso_verbali_invariato(app, scenario, monkeypatch):
    # gli scenari di tests/test_import_email_righe.py restano verdi: eseguirli nello Step 4
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_import_email_file.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'import_email'`.

- [ ] **Step 3: Implement** le estrazioni in `email_monitor.py` (spostare codice, non riscriverlo) e `import_email.py` fino a `importa_file`. La cartella temporanea si cancella in un `finally` di `importa_file` (anche su `CodaPiena`, dopo aver copiato il file dove serve).

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_import_email_file.py tests/test_import_email_righe.py tests/test_ia_principale.py tests/test_uso_ia_registro.py tests/test_hardening_audit.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add import_email.py email_monitor.py tests/test_import_email_file.py
git commit -m "feat(email): import di un allegato con riconoscimento, conferma o attesa

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 8: Messaggio, mittenti e posta multi-struttura

**Files:**
- Modify: `import_email.py`, `email_monitor.py:62-167` (ciclo dei messaggi) e `:709-766` (`check_all_emails` non si sospende più), `tests/test_ia_principale.py:282-302` (`_ImapFinto.fetch` restituisce un messaggio di mittente sconosciuto: così il vecchio flusso resta quello sotto test; asserzioni invariate)
- Test: `tests/test_import_email_messaggio.py` (nuovo)

**Interfaces:**
- Consumes: Task 7 (`riconosci_file`, `importa_file`, `CodaPiena`), Task 6 (`RiepilogoMessaggio`, `VoceFile`, `invia_riepiloghi`), Task 2 (`indirizzo_mittente`, `trova_mittente`, `perimetro`).
- Produces in `import_email.py`:
  - `VECCHIO_FLUSSO, FATTO, RIPROVA = 'vecchio_flusso', 'fatto', 'riprova'`
  - `prepara_allegati(msg: email.message.Message) -> tuple[list[AllegatoEmail], list[VoceFile]]` — parti con filename; `image/*` saltate in silenzio; formato non ammesso ⇒ voce `ignorato` "formato non supportato"; oltre `MAX_BYTE_ALLEGATO` o `allegati.verifica` non `None` ⇒ voce `scartato` col messaggio; oltre il decimo ammesso ⇒ voce `ignorato` "oltre i 10 allegati per mail".
  - `gia_ricevuto(hash_sha256: str, mittente: Mittente, struttura_ids: list[int]) -> bool` — regola di Global Constraints.
  - `elabora_messaggio(mail, msg_id, app_config: dict, struttura_fissa: int | None = None) -> str` — `_scarica_messaggio`; mittente; struttura singola + mittente non ammesso ⇒ `VECCHIO_FLUSSO`; multi + non ammesso ⇒ `log_attivita(None, 'email_mittente_rifiutato', 'email', None, "<indirizzo>: <oggetto>", struttura_id=None)`, riepilogo `rifiutato=True`, `FATTO`; `check_ai_configured(cfg_sistema, uso='email')` fallito ⇒ `RIPROVA`; poi allegati → doppioni → `riconosci_file` per tutti → ordinamento → `importa_file`; su `CodaPiena` le voci restanti diventano `rimandato`, riepilogo parziale, `RIPROVA`; in fondo `invia_riepiloghi(config, conn, r, mittente.email)` (all'indirizzo dell'utente in anagrafica, non al `From`) e `FATTO`. Messaggio senza allegati utili da mittente ammesso: riepilogo con le sole voci ignorate/scartate, se ce ne sono; altrimenti nessuna mail.
- `email_monitor.check_emails_for_division`: per ogni messaggio `esito = import_email.elabora_messaggio(mail, msg_id, app_config, struttura_fissa=struttura_id)`; `VECCHIO_FLUSSO` ⇒ la chiamata `_process_email(...)` di oggi, che resta l'unico punto del vecchio flusso; `RIPROVA` ⇒ niente `_segna_letta`. Il controllo `check_ai_configured` di oggi resta in testa (su `struttura_id=None` è la configurazione di sistema).
- `email_monitor.check_all_emails`: niente più `return` con più strutture; `struttura_id = _struttura_unica(db_path)` passato com'è (None = multi).

- [ ] **Step 1: Write the failing tests** in `tests/test_import_email_messaggio.py`

`CasellaFinta(messaggi: dict[bytes, bytes])` con `fetch`, `store` (registra i `\Seen`), `search`, `select`, `login`, `close`, `logout`; `_messaggio(da, allegati)` costruisce un `EmailMessage`; `posta.invia` sostituito da un registro; riconoscimento e analisi finti come nel Task 7.

```python
def test_mittente_sconosciuto_rifiutato_senza_risposta(app):
    assert elabora_messaggio(casella, b'1', cfg) == FATTO
    assert n_import_history == 0 and log 'email_mittente_rifiutato' con struttura_id NULL
    assert invii == ['sa@x.it']                              # nessuna mail all'estraneo

def test_ruolo_utente_rifiutato(app): ...

def test_undici_allegati_ne_elabora_dieci(app):
    assert n_import_history == 10 and voce 'ignorato' per l'undicesimo nel riepilogo

def test_immagini_della_firma_non_contano(app):
    # 10 CSV + 2 PNG inline
    assert n_import_history == 10 and 'png' not in testo del riepilogo

def test_allegato_non_coerente_scartato(app):                # .pdf che non e' un PDF
    assert voce 'scartato' and n_import_history == 0

def test_stesso_file_due_volte_gia_ricevuto(app):
    # secondo messaggio con lo stesso CSV
    assert n_import_history == 1 and chiamate_riconoscimento == 1 and 'già ricevuto' in riepilogo

def test_inventario_prima_delle_verifiche(app):
    # allegati in ordine: verifiche.csv, inventario.csv; matricole delle verifiche solo nell'inventario
    assert ordine delle analisi == ['inventario', 'verifica_elettrica']
    assert entrambi conferma_automatica == 1 and verifiche agganciate agli apparecchi nuovi

def test_coda_piena_lascia_il_messaggio_non_letto(app, monkeypatch):
    # prenota: True la prima volta, poi False
    assert elabora_messaggio(...) == RIPROVA and 'rimandato' in riepilogo

def test_messaggio_ripreso_non_duplica(app):
    # seconda passata dello stesso messaggio con coda libera
    assert n_import_history == 2 and voce 'gia_ricevuto' per il primo file

def test_conferma_al_mittente_va_all_indirizzo_in_anagrafica(app):
    # From: '"T" <TECNICO@DITTA.IT>' -> invio a 'tecnico@ditta.it'

def test_multi_struttura_non_piu_sospesa(app, monkeypatch):
    # check_all_emails con due strutture attive, IMAP finto, mittente tecnico -> import creato, \Seen
    assert n_import_history == 1 and casella.letti == [b'1']

def test_single_struttura_mittente_sconosciuto_usa_il_vecchio_flusso(app, monkeypatch):
    # una sola struttura attiva, _process_email registrato
    assert chiamate_process_email == 1

def test_single_struttura_mittente_ammesso_salta_il_riconoscimento_della_struttura(app):
    # risposta IA con struttura_id di un'altra struttura: ignorata, import sulla struttura unica
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_import_email_messaggio.py -q`
Expected: FAIL, `AttributeError: module 'import_email' has no attribute 'elabora_messaggio'`.

- [ ] **Step 3: Implement** — ordinamento con chiave `{'inventario': 0, 'verifica_elettrica': 2}.get(tipo, 1)`, stabile.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_import_email_messaggio.py tests/test_import_email_file.py tests/test_import_email_righe.py tests/test_ia_principale.py tests/test_hardening_audit.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add import_email.py email_monitor.py tests/test_import_email_messaggio.py tests/test_ia_principale.py
git commit -m "feat(email): posta attiva in multi-struttura con mittenti ammessi e riepilogo

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 9: Verifiche in attesa dell'inventario

**Files:**
- Modify: `import_email.py`, `scheduler.py:147-153` (`_check_emails`)
- Test: `tests/test_attesa_inventario.py` (nuovo)

**Interfaces:**
- Consumes: Task 4 `riabbina_anteprima`, Task 5 `anomalie_bloccanti`/`conferma`, Task 6 `RiepilogoMessaggio`/`invia_riepiloghi`, Task 2 `Riconoscimento.da_json`.
- Produces: `controlla_attese(app_config: dict, adesso: datetime | None = None) -> list[RiepilogoMessaggio]` — `adesso` UTC naive. Per ogni import `stato='pending' AND attesa_inventario_fino IS NOT NULL AND completed_at IS NULL`:
  1. se esiste un `inventario` della stessa struttura **e** divisione con `completed_at >= created_at` dell'attesa, `annullato_il IS NULL`, `righe_importate > 0` ⇒ `riabbina_anteprima`;
  2. mittente (`imported_by`) ancora ammesso e struttura ancora nel suo perimetro, e anomalie vuote ⇒ `conferma(...)` con quel mittente, voce `importato`;
  3. altrimenti, se `adesso >= attesa_inventario_fino` ⇒ `stato='completed'`, `attesa_inventario_fino=NULL`, `errori_dettaglio = "Inventario non arrivato entro 24 ore: da confermare"` (oppure il motivo del mittente non più ammesso), voce `da_confermare`;
  4. altrimenti resta in attesa, nessuna mail.
  Per ogni import risolto un `RiepilogoMessaggio` (oggetto e mittente dal record), inviato con `invia_riepiloghi` senza conferma al mittente.
- `scheduler._check_emails`: dopo `check_all_emails(self.app)`, sempre, `with self.app.app_context(): import_email.controlla_attese(config)` nel proprio `try` (anche con IMAP spento: le attese vanno chiuse).
- `import_esecuzione.chiudi_import` azzera già `attesa_inventario_fino` (Task 3): una conferma a mano durante l'attesa toglie l'import dal giro.

- [ ] **Step 1: Write the failing tests** in `tests/test_attesa_inventario.py`

```python
def test_inventario_confermato_dopo_sblocca_le_verifiche(app):
    # attesa creata; poi inventario della stessa coppia confermato con l'apparecchio mancante
    riepiloghi = controlla_attese(cfg, adesso=creato + timedelta(hours=1))
    assert rec['conferma_automatica'] == 1 and n_verifiche == 2 and riepiloghi[0].voci[0].esito == 'importato'

def test_conferma_manuale_dell_inventario_sblocca_le_verifiche(client, app):
    # POST /import/<inv>/esegui come admin, poi controlla_attese
    assert rec_verifiche['conferma_automatica'] == 1

def test_inventario_di_altra_divisione_non_sblocca(app):
    assert rec['stato'] == 'pending' and riepiloghi == []

def test_attesa_scaduta_va_in_anteprima(app):
    controlla_attese(cfg, adesso=creato + timedelta(hours=25))
    assert (rec['stato'], rec['completed_at'], rec['attesa_inventario_fino']) == ('completed', None, None)
    assert '24 ore' in rec['errori_dettaglio'] and invii

def test_mittente_disattivato_durante_attesa_va_in_anteprima(app):
    # inventario arrivato, ma tecnico con attivo = 0
    assert rec['conferma_automatica'] == 0 and rec['stato'] == 'completed'

def test_inventario_annullato_non_sblocca(app):
    assert rec['stato'] == 'pending'

def test_conferma_manuale_durante_attesa_esce_dal_giro(client, app):
    # POST /import/<verifiche>/esegui; controlla_attese non lo tocca piu'
    assert controlla_attese(cfg, adesso=+25h) == []

def test_lo_scheduler_controlla_le_attese_anche_con_imap_spento(app, monkeypatch):
    chiamate = []; monkeypatch.setattr(import_email, 'controlla_attese', lambda *a, **k: chiamate.append(1))
    Scheduler(app)._check_emails()
    assert chiamate == [1]
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_attesa_inventario.py -q`
Expected: FAIL, `AttributeError: ... 'controlla_attese'`.

- [ ] **Step 3: Implement** `controlla_attese` e la chiamata nello scheduler.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_attesa_inventario.py tests/test_report_scheduler.py tests/test_diagnosi_notturna.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add import_email.py scheduler.py tests/test_attesa_inventario.py
git commit -m "feat(email): verifiche in attesa dell'inventario per 24 ore

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 10: Annulla import

**Files:**
- Create: `annulla_import.py`, `templates/import/annulla.html`
- Modify: `import_bp.py` (rotte), `templates/import/storico.html` (badge "Automatico" / "Annullato", pulsante "Annulla" quando annullabile e ruolo admin/superadmin), `templates/import/preview.html:1-27` (stessi badge in testa; per `email_from` valorizzato: mittente e motivo del riconoscimento)
- Test: `tests/test_annulla_import.py` (nuovo)

**Interfaces:**
- Produces in `annulla_import.py` (senza Flask, su `sqlite3.Connection` con `row_factory = sqlite3.Row`):
  - `FINESTRA_GIORNI = 7`
  - `@dataclass class Valutazione`: `annullabile: bool, motivi: list[str], apparecchi: list[dict], verifiche: list[dict], manutenzioni: list[dict], aggiornati: list[dict]` (`aggiornati` = righe `imported` di `import_preview` con `apparecchio_match_id`: mostrati, non toccati).
  - `class AnnullamentoRifiutato(Exception)` con attributo `motivi: list[str]`.
  - `valuta(conn, import_id: int, adesso: datetime) -> Valutazione` — motivi: non automatico; già annullato; oltre 7 giorni da `completed_at`; per apparecchio inserito: manutenzioni, documenti, accessori o verifiche con `import_id IS NULL OR import_id != ?`; apparecchio con `updated_by IS NOT NULL`; verifica dell'import con riga `log_attivita` `azione='modifica' AND entita='verifiche'`. Ogni motivo nomina la scheda (marca, modello, matricola).
  - `annulla(conn, import_id: int, adesso: datetime) -> tuple[Valutazione, list[str]]` — rivaluta; se non annullabile `AnnullamentoRifiutato`; altrimenti, senza commit: `UPDATE import_preview SET apparecchio_match_id = NULL WHERE apparecchio_match_id IN (<apparecchi dell'import>)`, `DELETE` verifiche e manutenzioni con `import_id = ?`, `DELETE` apparecchi con `import_id = ?`, `UPDATE import_history SET annullato_il = datetime('now')`. Restituisce i percorsi relativi (`documento_path`, `verbale_path`) da rimuovere dopo il commit.
- Rotte in `import_bp.py`: `GET /import/<int:id>/annulla` → `import.annulla_conferma` (pagina con righe da cancellare, aggiornati non annullabili, motivi di blocco); `POST /import/<int:id>/annulla` → `import.annulla_esegui`: `get_import_in_scope(id)` + ruolo in `('superadmin', 'admin')`, altrimenti flash "Import non trovato." come oggi; `with transazione(): annulla(get_db(), ...)` + `log_attivita(g.user['id'], 'import_annullato', 'import_history', id, "<n> apparecchi, <m> verifiche cancellati", request.remote_addr, struttura_id=rec['struttura_id'])`; file rimossi dopo il commit (sotto `UPLOADS_PATH`, errori solo nel log).

- [ ] **Step 1: Write the failing tests** in `tests/test_annulla_import.py`

Helper `_import_automatico(app)` che usa `conferma_automatica.conferma` su un inventario (2 nuovi + 1 esistente aggiornato) e uno di verifiche; `ADESSO` = `completed_at` + 1 giorno.

```python
def test_annulla_cancella_solo_le_righe_inserite(conn):
    v, file = annulla(conn, iid, ADESSO); conn.commit()
    assert n_apparecchi_nuovi == 0 and esistente ancora presente con i valori aggiornati
    assert annullato_il and len(v.aggiornati) == 1

def test_rifiutato_dopo_sette_giorni(conn):
    assert '7 giorni' in ' '.join(valuta(conn, iid, completato + timedelta(days=8)).motivi)

def test_rifiutato_se_non_automatico(conn): ...
def test_rifiutato_se_gia_annullato(conn): ...

def test_rifiutato_con_manutenzione_aggiunta_dopo(conn):
    assert any('manutenz' in m and 'MAT-1' in m for m in valuta(conn, iid, ADESSO).motivi)

def test_rifiutato_con_documento_accessorio_o_verifica_di_altro_import(conn): ...
def test_rifiutato_se_apparecchio_modificato(conn):            # updated_by valorizzato
def test_rifiutato_se_verifica_modificata(conn):               # log_attivita 'modifica' 'verifiche'

def test_annulla_con_verifiche_in_attesa_abbinate(conn):
    # import in attesa con preview abbinata a un apparecchio dell'inventario
    annulla(conn, iid, ADESSO); conn.commit()
    assert riga_preview['apparecchio_match_id'] is None

def test_rotta_get_mostra_conferma_senza_cancellare(client, app):
    assert 'Conferma annullamento' in pagina and n_apparecchi invariato

def test_admin_della_struttura_annulla_e_registra(client, app):
    # POST come admin di Alfa
    assert annullato_il and log 'import_annullato' con struttura_id Alfa and file della verifica rimosso

def test_admin_di_altra_struttura_e_tecnico_respinti(client, app):
    assert 'Import non trovato.' in pagina and annullato_il is None

def test_storico_mostra_badge_e_pulsante(client, app):
    assert 'Automatico' in pagina and f'/import/{iid}/annulla' in pagina
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_annulla_import.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'annulla_import'`.

- [ ] **Step 3: Implement** modulo, rotte e template (form POST con `{{ csrf_token() }}`, pulsante "Annulla import" rosso, elenco motivi quando bloccato; docstring: eccezione esplicita al soft delete, i dati di un import annullato non sono mai stati validi).

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_annulla_import.py tests/test_import_isolamento.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add annulla_import.py templates/import/annulla.html templates/import/storico.html templates/import/preview.html import_bp.py tests/test_annulla_import.py
git commit -m "feat(import): annullamento degli import confermati automaticamente

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 11: Struttura da assegnare, struttura nuova e divisione da scegliere

**Files:**
- Modify: `import_email.py`, `import_bp.py` (tre rotte POST), `templates/import/preview.html` (riquadri), `strutture_bp.py:225-283` (`nuova`), `templates/strutture/form.html` (campo nascosto `da_import`)
- Test: `tests/test_import_email_assegnazione.py` (nuovo)

**Interfaces:**
- Consumes: Task 2 `Riconoscimento.da_json`, Task 4 `_run_import_async(..., origine, tipo_noto)`.
- Produces in `import_email.py`:
  - `assegna_struttura(import_id: int, struttura_id: int, divisione_id: int | None, attore_id: int) -> None` — solo import con `struttura_id IS NULL`; sposta il file da `email_senza_struttura/` in `upload_subdir('import', struttura_id)`, aggiorna `struttura_id`, `divisione_id`, `filepath`; `log_attivita(attore_id, 'import_assegnato', 'import_history', id, ..., struttura_id=struttura_id)`.
  - `avvia_analisi_email(app, import_id: int) -> bool` — solo import email (`email_from` valorizzato) `pending` senza righe e con struttura; `cfg = get_ai_config(...)`, `check_ai_configured` fallito ⇒ aggiorna `errori_dettaglio`, False; `coda_import.prenota` False ⇒ `errori_dettaglio = "Analisi non avviata: troppe analisi in corso. Riprova."`, False; altrimenti `stato='processing'` e `coda_import.avvia(sid, import_bp._run_import_async, args=(..., origine='email', tipo_noto=ric.tipo))`, True. Esito sempre in anteprima: nessuna conferma automatica dopo un intervento umano.
- Rotte in `import_bp.py`:
  - `POST /import/<int:id>/assegna-struttura` (`@superadmin_required`): `struttura_id`, `divisione_id` dal form, divisione della struttura scelta e attiva; poi `avvia_analisi_email`; redirect a `import.attendi` o a `import.preview` con il flash del motivo.
  - `POST /import/<int:id>/divisione` (`@login_required`, `get_import_in_scope`, ruolo `admin|tecnico|superadmin`, `divisione_accessibile` e `divisione.struttura_id == rec.struttura_id`): imposta `divisione_id` di un import con `divisione_id IS NULL`.
  - `POST /import/<int:id>/avvia-analisi` (`@login_required`, scope, ruolo `admin|tecnico|superadmin`): `avvia_analisi_email`.
- `preview.html`: import senza struttura (solo superadmin lo vede) ⇒ riquadro "Struttura da assegnare" con proposta dell'IA e motivo, `select` delle strutture attive con le divisioni, link "Crea struttura" a `url_for('strutture.nuova', da_import=id)` quando l'IA non ha indicato una struttura; inventario con `divisione_id` nullo ⇒ `select` della divisione; import `pending` senza righe ⇒ motivo + pulsante "Avvia analisi". Tutti form POST con `{{ csrf_token() }}`.
- `strutture_bp.nuova`: `GET ?da_import=<id>` e utente `superadmin` e import con `struttura_id IS NULL` ⇒ `struttura` precompilata da `dati_letti` (`nome` ← `denominazione`, `indirizzo` ← `indirizzo` + `citta`, `partita_iva`); per gli altri ruoli il parametro è ignorato. `POST` con `da_import` valido (stesse condizioni) ⇒ dopo il commit `assegna_struttura(id, struttura_id, divisione_predefinita, g.user['id'])` + `avvia_analisi_email`, redirect a `import.attendi` (o `import.preview` se non è partita).

- [ ] **Step 1: Write the failing tests** in `tests/test_import_email_assegnazione.py`

`coda_import.avvia` sostituito da un'esecuzione sincrona del target; analisi IA finte.

```python
def test_admin_non_vede_import_senza_struttura(client, app):
    assert 'Import non trovato.' in get(f'/import/{iid}/preview', follow_redirects=True)

def test_superadmin_assegna_struttura_esistente_e_parte_l_analisi(client, app):
    assert rec['struttura_id'] == alfa and rec['filepath'].startswith(f'strutture/{alfa}/import/')
    assert rec['stato'] == 'completed' and rec['completed_at'] is None and rec['conferma_automatica'] == 0
    assert riga uso origine 'email'

def test_assegna_divisione_di_altra_struttura_rifiutata(client, app): ...

def test_form_nuova_struttura_precompilato(client, app):
    pagina = get(f'/strutture/nuova?da_import={iid}')
    assert 'Studio Nuovo' in pagina and '01234567890' in pagina and f'value="{iid}"' in pagina

def test_tecnico_non_usa_da_import(client, app):
    assert 'Studio Nuovo' not in get(f'/strutture/nuova?da_import={iid}')

def test_creazione_struttura_da_import_prosegue(client, app):
    post('/strutture/nuova', data={'nome': 'Studio Nuovo', 'da_import': iid, ...})
    assert rec['struttura_id'] == nuova and rec['divisione_id'] == divisione_predefinita and n_preview > 0

def test_scelta_divisione_per_inventario_senza_divisione(client, app):
    assert rec['divisione_id'] == a1
    # divisione di Beta -> rifiutata, divisione_id resta NULL

def test_avvia_analisi_con_coda_piena_avvisa(client, app, monkeypatch):
    assert 'troppe analisi' in pagina and rec['stato'] == 'pending'

def test_avvia_analisi_dopo_riaccensione_ia(client, app):
    # import fermo con MESSAGGIO_PRINCIPALE_NON_CONSENTITO; superadmin riaccende; POST avvia-analisi
    assert rec['stato'] == 'completed' and n_preview > 0
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_import_email_assegnazione.py -q`
Expected: FAIL (`404` sulle rotte nuove).

- [ ] **Step 3: Implement** funzioni, rotte, template e precompilazione.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_import_email_assegnazione.py tests/test_strutture_routes.py tests/test_import_isolamento.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add import_email.py import_bp.py templates/import/preview.html strutture_bp.py templates/strutture/form.html tests/test_import_email_assegnazione.py
git commit -m "feat(email): struttura da assegnare o da creare, divisione da scegliere

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 12: Rilascio 3.0.0

**Files:**
- Modify: `app.py:37` (`APP_VERSION = "3.0.0"`), `config.example.json` (`version` 3.0.0), `tests/test_versione_schema.py`, `CHANGELOG.md`, `CLAUDE.md`, `AGENTS.md`, `DOCUMENTAZIONE.md`, `README.md` (solo se cita la posta come "solo struttura singola")
- Test: suite completa

**Interfaces:**
- Consumes: Task 1-11. Nessuno script rigenera `AGENTS.md`: stesso testo di `CLAUDE.md`, aggiornati insieme a mano.

- [ ] **Step 1: Write the failing test** in `tests/test_versione_schema.py`

```python
def test_versione_3_0_0():
    with open('config.example.json', encoding='utf-8') as f:
        assert json.load(f)['version'] == '3.0.0'
    import app
    assert app.APP_VERSION == '3.0.0'
```
(sostituisce `test_versione_2_9_3`; `test_3_0_0_alza_lo_schema_a_300` c'è già dal Task 1).

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_versione_schema.py -q`
Expected: FAIL su `'2.9.3' == '3.0.0'`.

- [ ] **Step 3: Update versions and documentation**

- `CHANGELOG.md`: `## [3.0.0] - <data>`, schema 300. **Aggiunto**: import automatico via email (mittenti ammessi e perimetro, riconoscimento IA di struttura e divisione, conferma automatica e anomalie che la bloccano, verifiche in attesa dell'inventario per 24 h, riepilogo ai superadmin + `email_import_notifiche`, conferma breve al mittente, annullamento entro 7 giorni, struttura da assegnare o da creare dal form precompilato). **Cambiato**: la posta non è più sospesa con più strutture; in struttura singola il vecchio flusso resta per i mittenti non registrati; esecuzione dell'import in `import_esecuzione.py`; `import_id` sulle righe inserite. **Non incluso**: codice segreto nell'oggetto, Telegram.
- `CLAUDE.md` e `AGENTS.md`: versione 3.0.0; tabella Services + `riconoscimento_struttura.py`, `import_email.py`, `import_esecuzione.py`, `conferma_automatica.py`, `riepilogo_import_email.py`, `annulla_import.py`, `schema_import_email.py` (una riga ciascuno, segnando i Flask-free); riga `email_monitor.py` aggiornata; Configuration + `email_import_notifiche` (solo sistema); Database: colonne 3.0.0, stati di un import email (dal blocco Global Constraints), schema 300, "indici delle colonne nuove solo in `schema_import_email.py`"; AI Features punto 2 riscritto; "Importing another installation": le colonne 3.0.0 non vengono copiate.
- `DOCUMENTAZIONE.md`: capitolo import, sottosezione "Import automatico via email" (chi può mandare, cosa succede a ogni file, quando conferma da solo, attesa, riepilogo, annullamento, struttura da assegnare); piè di pagina `*Documentazione MedInventory v3.0.0*`.

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -q` (circa 12 minuti)
Expected: tutto verde.

- [ ] **Step 5: Commit**

```bash
git add app.py config.example.json tests/test_versione_schema.py CHANGELOG.md CLAUDE.md AGENTS.md DOCUMENTAZIONE.md README.md
git commit -m "chore(release): 3.0.0

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

Deploy non incluso: chiederlo all'utente. Prima di accendere la casella sulla VM di produzione (oggi sospesa, quindi con eventuali messaggi `UNSEEN` accumulati), verificare cosa c'è nella INBOX: al primo giro verrebbero elaborati tutti.
