# 3.1.0 Bot Telegram per inventari e verifiche — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Un tecnico collegato manda PDF/Excel/CSV al bot Telegram privato di Custode e li vede importati con lo stesso percorso dell'import da mail, con esito in chat e riepilogo ai superadmin.

**Architecture:** Dentro `custode-web` un thread di long polling (`httpx` diretto sulla Bot API) raccoglie gli aggiornamenti e li raggruppa in "invii"; un solo thread di lavoro li elabora in sequenza chiamando il cuore dell'import da mail, separato dal parsing del messaggio (`import_email.elabora_allegati`). L'offset di `getUpdates` si conferma solo fino all'aggiornamento aperto più vecchio, così un riavvio fa riconsegnare tutto ciò che non è concluso. Collegamento account con codice monouso dalla nuova pagina "Il mio account"; struttura/divisione incerte si risolvono con bottoni inline verificati contro il perimetro.

**Tech Stack:** Python 3, Flask 3, SQLite, httpx (già in `requirements.txt`), Jinja2, Bash/Podman Quadlet, pytest.

**Spec:** `docs/superpowers/specs/2026-12-03-bot-telegram-3.1.0-design.md`

## Global Constraints

- Nessuna libreria nuova: Bot API di Telegram con `httpx`. Niente webhook, gruppi, canali, foto, notifiche, `/scadenze`.
- Token solo dalla variabile `MEDINVENTORY_TELEGRAM_TOKEN`: mai in un file, nel volume, in un log, in un comando, in chat, in un messaggio d'errore, nella pagina di stato. Senza variabile nessun thread parte e Custode funziona come oggi.
- I logger `httpx` e `httpcore` stanno a `WARNING`: a `INFO` scrivono l'URL della richiesta, che contiene il token.
- Il bot parte e si ferma con lo scheduler (`init_scheduler` / `stop_scheduler`), quindi con la stessa condizione `deve_avviare_scheduler` (con il reloader solo nel figlio).
- Solo chat private (`chat.type == 'private'`); le altre si ignorano senza risposta.
- Ruoli ammessi = `riconoscimento_struttura.RUOLI_AMMESSI`; utente disattivato o eliminato = sconosciuto, anche se collegato. Perimetro = `riconoscimento_struttura.perimetro()`.
- File: `pdf`, `xlsx`, `xls`, `csv` (`import_bp.ALLOWED_IMPORT_EXT`), `allegati.verifica()`, massimo `20 * 1024 * 1024` byte per file, massimo 10 file per invio; invio = documenti dello stesso utente Telegram senza pause di oltre 5 secondi.
- Codice di collegamento: 8 cifre, valido 10 minuti, nel DB solo lo SHA-256; massimo 5 codici errati per utente Telegram all'ora (in memoria).
- `log_attivita` per utente Telegram non collegato che manda un file: al massimo una riga all'ora per utente Telegram.
- Schema: colonne in `schema_telegram.py` (Flask-free), applicate da `models.apply_schema_updates()` e da `migrate.py`, idempotenti; l'indice solo nel modulo, mai in `schema.sql`; `PRAGMA user_version` = **310** solo se le colonne esistono.
- `import_history` di un import Telegram: `canale = 'telegram'`, `email_from` = email dell'account collegato, `email_subject = 'Telegram'`. `uso_ia_principale.origine` resta `'email'`.
- La mail non cambia comportamento: i test 3.0.x restano verdi senza modifiche alle loro asserzioni.
- In chat: niente motivi, niente anomalie bloccanti, niente link, niente strutture fuori dal perimetro del mittente. Apparecchi indicati con marca, modello, matricola.
- Riepilogo ai superadmin con `invia_riepiloghi(..., indirizzo_mittente=None)` e oggetto `"[Custode] Import da Telegram: N importati, M da confermare"`; nessuna mail al mittente Telegram.
- `callback_data` ≤ 64 byte, solo id; ogni callback verificata (mittente collegato = `imported_by`, import ancora da scegliere, scelta nel perimetro). Qualsiasi controllo fallito ⇒ "Scelta non più valida."
- Testi, nomi, commenti in italiano; `log_attivita` per ogni azione significativa; moduli di servizio Flask-free dove indicato.
- Test: API Telegram sempre finta (nessuna rete). Ogni task esegue solo i test mirati; la suite completa (~15 min) solo nel task di rilascio.
- Ogni commit va pushato sul branch corrente (`git push`).

## Review Focus

- Long polling con aggiornamenti non confermati: `getUpdates` con un offset fermo li restituisce subito a ogni chiamata, il ciclo girerebbe a vuoto contro Telegram durante un'analisi lunga; atteso: con aggiornamenti aperti, `timeout=0` e pausa di 2 s fra i giri (test in Task 8).
- Token nei log o nei messaggi d'errore: `httpx` a `INFO` e le eccezioni di rete/HTTP portano l'URL con il token; atteso: nessuna traccia né nei log né in `ErroreTelegram` né nella pagina di stato (test in Task 5 e Task 10).
- Messaggio di chat oltre il limite di 4096 caratteri di Telegram (segnalazione 3.0.3 di una divisione grande): atteso spezzato in più messaggi, nessun invio rifiutato (test in Task 7 e Task 9).
- Variabile `MEDINVENTORY_TELEGRAM_TOKEN` impostata sulla macchina dello sviluppatore mentre gira la suite: atteso nessun bot reale avviato (fixture autouse in `conftest.py`, test in Task 8).
- Utente disattivato, eliminato o passato al ruolo `utente` fra l'arrivo dei file e l'elaborazione, o prima di premere un bottone: atteso trattato come sconosciuto, nessun file salvato, nessuna scelta applicata (test in Task 9).

---

## File structure

| File | Responsabilità |
|------|----------------|
| `schema_telegram.py` (nuovo) | DDL 3.1.0: colonne `utenti.telegram_*`, `import_history.canale`, indice UNIQUE parziale; Flask-free |
| `import_email.py` | Cuore condiviso `elabora_allegati`; scelta del mittente (`applica_scelta`, `divisioni_da_chiedere`) e `rianalizza` |
| `riepilogo_import_email.py` | `VoceFile`/`RiepilogoMessaggio` con i campi nuovi, oggetto per canale |
| `inventario_assenti.py` | `righe_testo(..., con_link=False)` per la chat |
| `telegram_api.py` (nuovo) | Client HTTP della Bot API, errori leggibili senza token; Flask-free |
| `telegram_collegamento.py` (nuovo) | Codice, collegamento, scollegamento, utente collegato su `sqlite3.Connection`; Flask-free |
| `telegram_logica.py` (nuovo) | Raccolta degli invii, registro dell'offset, limiti di frequenza, codifica delle callback, testi e tastiere; Flask-free |
| `telegram_bot.py` (nuovo) | Thread di polling e di lavoro, gestione aggiornamenti, stato del bot; usa il contesto app |
| `auth.py`, `templates/account.html` (nuovo), `templates/base.html` | Pagina "Il mio account" |
| `admin.py`, `templates/admin/utente_form.html`, `templates/admin/tecnico_form.html`, `templates/admin/stato_sistema.html` | Stato/scollegamento nelle schede, riga "Bot Telegram" |
| `manutenzione_lib/diagnosi.py` | `controllo_telegram` |
| `deploy/podman/configura.sh`, `deploy/podman/custode-web-telegram.conf` (nuovo) | Segreto e drop-in di `custode-web` |
| `tests/telegram_finta.py` (nuovo) | `FintaAPI`, `contesto()` e scenario condivisi dai test Telegram |

---

### Task 1: schema 3.1.0

**Files:**
- Create: `schema_telegram.py`
- Modify: `schema.sql` (colonne in `CREATE TABLE utenti` e `import_history`, nessun indice), `models.py` (import, chiamata dopo `crea_colonne_import_email`, soglia nuova in `soglie`), `migrate.py` (`_applied_v3_1_0`, `_apply_v3_1_0`, `Migration('v3.1.0', ...)`, `describe_version` → `'v3.1.0 (ultima)'`), `schema_ia.py` (`SCHEMA_VERSION_CORRENTE` include `SCHEMA_VERSION_TELEGRAM`)
- Test: `tests/test_schema_telegram.py` (nuovo); aggiornare `tests/test_schema_import_email.py` (le attese `== 300` su installazione nuova/migrata all'avvio → `SCHEMA_VERSION_CORRENTE`; `test_tetto_dei_backup_e_300` → `test_tetto_dei_backup_e_310`), `tests/test_versione_schema.py` (`test_3_0_0_alza_lo_schema_a_300` → `test_3_1_0_alza_lo_schema_a_310`), `tests/test_impianti.py:137` e `tests/test_uso_ia_registro.py:216` (`'v3.1.0 (ultima)'`)

**Interfaces:**
- Produces:
  - `SCHEMA_VERSION_TELEGRAM = 310`
  - `COLONNE_TELEGRAM = (('utenti', 'telegram_id', 'INTEGER'), ('utenti', 'telegram_collegato_il', 'TEXT'), ('utenti', 'telegram_codice_hash', 'TEXT'), ('utenti', 'telegram_codice_scade', 'TEXT'), ('import_history', 'canale', 'TEXT'))`
  - `DDL_INDICI_TELEGRAM = ["CREATE UNIQUE INDEX IF NOT EXISTS idx_utenti_telegram_id ON utenti(telegram_id) WHERE telegram_id IS NOT NULL"]`
  - `crea_colonne_telegram(conn) -> None` (idempotente, senza commit), `colonne_telegram_presenti(conn) -> bool`
  - Date in `telegram_collegato_il` e `telegram_codice_scade`: UTC `'%Y-%m-%d %H:%M:%S'`.

La soglia 310 in `models.apply_schema_updates()` richiede impianti, IA, colonne 3.0.0 **e** colonne 3.1.0, chiamando le funzioni dal namespace di `models` (i test le sostituiscono con `monkeypatch`).

- [ ] **Step 1: Test che falliscono** (`tests/test_schema_telegram.py`, stesso impianto di `tests/test_schema_import_email.py`: database 3.0.3 = `schema.sql` privato delle colonne 3.1.0, `user_version = 300`)

```python
def test_colonne_e_indice_su_installazione_nuova(conn):
    for tabella, colonna, _ in COLONNE_TELEGRAM:
        assert colonna in _colonne(conn, tabella)
    assert 'idx_utenti_telegram_id' in _indici(conn)
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 310

def test_telegram_id_unico_solo_se_valorizzato(conn):
    # due utenti con telegram_id NULL: ok; due con 555: IntegrityError
    with pytest.raises(sqlite3.IntegrityError): ...

def test_database_3_0_3_migra_all_avvio(db_3_0_3, app):
    # dopo create_app: colonne presenti, user_version 310, indice presente

def test_versione_resta_300_se_mancano_le_colonne(app, monkeypatch):
    monkeypatch.setattr(models, 'colonne_telegram_presenti', lambda c: False)
    # user_version 300 prima -> 300 dopo apply_schema_updates()

def test_migrate_porta_a_310(tmp_path):
    _, _, pendenti = migrate.analyze(conn)
    assert [m.id for m in pendenti] == ['v3.1.0']
    assert migrate.apply_all(conn, str(percorso), {}, pendenti)
    assert migrate.get_user_version(conn) == 310
    assert migrate.describe_version(conn)[0] == 'v3.1.0 (ultima)'

def test_crea_colonne_telegram_idempotente(tmp_path): ...  # due chiamate, nessun errore

def test_tetto_dei_backup_e_310():
    assert SCHEMA_VERSION_CORRENTE == 310
```

- [ ] **Step 2:** `python -m pytest tests/test_schema_telegram.py -q` → FAIL (modulo assente).
- [ ] **Step 3:** Implementare `schema_telegram.py` sul modello di `schema_import_email.py`, poi `schema.sql`, `models.py`, `migrate.py`, `schema_ia.py`; aggiornare le attese di versione nei quattro file di test elencati.
- [ ] **Step 4:** `python -m pytest tests/test_schema_telegram.py tests/test_schema_import_email.py tests/test_versione_schema.py tests/test_migrazioni.py tests/test_uso_ia_registro.py tests/test_schema_impianti_sync.py -q` e `python -m pytest tests/test_impianti.py -q -k "versione or migra"` → PASS.
- [ ] **Step 5:** commit `feat(schema): colonne 3.1.0 per il bot Telegram` e push.

### Task 2: cuore condiviso dell'import da mail

**Files:**
- Modify: `import_email.py` (`ContestoMessaggio`, `_nuovo_record`, `_importa`, `_elabora_allegati` → `elabora_allegati`)
- Modify: `riconoscimento_struttura.py` (`Riconoscimento.scelta_mittente`)
- Modify: `riepilogo_import_email.py` (solo campi di `VoceFile`)
- Create: `tests/telegram_finta.py` (helper `contesto()`), `tests/test_import_canale.py`

**Interfaces:**
- Produces:
  - `ContestoMessaggio` con due campi nuovi in fondo, con default: `canale: str | None = None`, `chiedi_divisione: bool = False`
  - `elabora_allegati(ammessi: list[AllegatoEmail], voci: list[VoceFile], ctx: ContestoMessaggio) -> tuple[list[VoceFile], str]` — esito `FATTO` o `RIPROVA`; è il corpo di oggi di `_elabora_allegati` da "doppioni" in poi. `_elabora_allegati(msg, ctx)` diventa `elabora_allegati(*prepara_allegati(msg), ctx)`.
  - `VoceFile.hash_sha256: str | None = None`, `VoceFile.scelta: str | None = None` (`'struttura'` | `'divisione'`), `VoceFile.scelta_mittente: bool = False`
  - `Riconoscimento.scelta_mittente: bool = False`; `in_json` lo scrive, `da_json` lo legge vero solo se il valore è esattamente `True`
  - `NOTA_ATTESA_DIVISIONE = "In attesa della divisione scelta dal mittente"`
  - `tests/telegram_finta.py`: `contesto(app, email: str, *, canale='telegram', chiedi_divisione=True) -> ContestoMessaggio` (perimetro, `cfg_sistema` come `email_monitor`, `oggetto='Telegram'`, `indirizzo=email`)

Regole:
- `_nuovo_record` scrive anche `canale = ctx.canale`.
- `elabora_allegati` mette `hash_sha256` su ogni voce che nasce da un `AllegatoEmail` (già ricevuto, riconoscimento fallito, esito di `importa_file`, rimandato, import fallito).
- Ramo "struttura incerta" di `_importa`: la voce ha `scelta='struttura'` (la mail la ignora).
- Ramo nuovo in `_importa`, dopo il controllo dell'IA della struttura (passo 2) e prima del verbale: se `ctx.chiedi_divisione` e `ric.tipo == 'inventario'` e non `ric.tutto_alto()` ⇒ copia in `import` della struttura (`_copia_in`), record `pending` con `divisione_id` NULL ed `errori_dettaglio = NOTA_ATTESA_DIVISIONE`, `_registra_riconoscimento`, voce `da_confermare` con `scelta='divisione'` e `nota=NOTA_ATTESA_DIVISIONE`. Nessuna analisi, nessuno slot prenotato.

- [ ] **Step 1: Test che falliscono** (`tests/test_import_canale.py`, fixture `amb`/`ia` costruite come in `tests/test_import_email_messaggio.py`, `IAFinta` importata da lì)

```python
def test_elabora_allegati_scrive_canale_e_account(app, amb, ia):
    # ctx = contesto(app, 'tecnico@ditta.it'), un CSV di inventario, IA alta
    rec = ...
    assert rec['canale'] == 'telegram' and rec['email_subject'] == 'Telegram'
    assert rec['email_from'] == 'tecnico@ditta.it'

def test_mail_lascia_canale_null(app, amb, ia, invii):   # via elabora_messaggio
    assert rec['canale'] is None

def test_ogni_voce_porta_l_hash(app, amb, ia):
    assert all(v.hash_sha256 == hashlib.sha256(dati).hexdigest() for v in voci_da_allegati)

def test_struttura_incerta_chiede_la_struttura(app, amb, ia):
    assert voce.scelta == 'struttura' and rec['struttura_id'] is None

def test_inventario_divisione_incerta_chiede_la_divisione_senza_analisi(app, amb, ia):
    # IA 'alta' su alfa con divisione_id null: alfa ha A1 e A2 -> divisione None, struttura alta
    assert voce.scelta == 'divisione' and ia.analisi == []
    assert rec['stato'] == 'pending' and rec['divisione_id'] is None
    assert rec['errori_dettaglio'] == NOTA_ATTESA_DIVISIONE
    assert rec['filepath'].startswith(f"strutture/{amb['alfa']}/import/")

def test_mail_con_divisione_incerta_analizza_come_oggi(app, amb, ia):
    # chiedi_divisione=False -> ia.analisi == ['inventario'], voce.scelta is None

def test_verifica_con_divisione_incerta_non_chiede(app, amb, ia):
    assert ia.analisi == ['verifica_elettrica'] and voce.scelta is None

def test_scelta_mittente_round_trip():
    r = Riconoscimento(1, 2, 'alta', 'alta', 'inventario', 'm', {}, scelta_mittente=True)
    assert Riconoscimento.da_json(r.in_json()) == r
    assert Riconoscimento.da_json('{"scelta_mittente": "si"}').scelta_mittente is False
```

- [ ] **Step 2:** `python -m pytest tests/test_import_canale.py -q` → FAIL.
- [ ] **Step 3:** Implementare le regole sopra; nessun'altra modifica al flusso mail.
- [ ] **Step 4:** `python -m pytest tests/test_import_canale.py tests/test_import_email_messaggio.py tests/test_import_email_file.py tests/test_import_email_assegnazione.py tests/test_attesa_inventario.py tests/test_riconoscimento_struttura.py tests/test_pipeline_email.py -q` → PASS.
- [ ] **Step 5:** commit `refactor(import): cuore condiviso fra mail e Telegram` e push.

### Task 3: riepiloghi per canale, segnalazione senza link, canale nella pagina import

**Files:**
- Modify: `riepilogo_import_email.py` (`RiepilogoMessaggio`, `componi_riepilogo`), `inventario_assenti.py` (`righe_testo`, `_descrivi`), `import_email.py` (`controlla_attese`), `templates/import/preview.html`
- Test: `tests/test_riepilogo_import_email.py`, `tests/test_inventario_assenti.py`, `tests/test_import_canale.py`

**Interfaces:**
- Consumes: `VoceFile.scelta_mittente` (Task 2), colonna `import_history.canale` (Task 1).
- Produces:
  - `RiepilogoMessaggio.canale: str | None = None` (ultimo campo)
  - `componi_riepilogo(r)`: con `r.canale == 'telegram'` oggetto `f"[Custode] Import da Telegram: {importati} importati, {da_confermare} da confermare"` e, al posto della riga `Oggetto:`, la riga `Canale: Telegram`; per ogni voce con `scelta_mittente` la riga `"  Destinazione scelta dal tecnico"` subito dopo `Destinazione:`. Senza canale tutto come oggi.
  - `righe_testo(assenti: Assenti, limite: int = LIMITE_RIGHE_MAIL, con_link: bool = True) -> list[str]`; con `con_link=False` nessun `" — /apparecchi/<id>"`.
  - `controlla_attese` costruisce `RiepilogoMessaggio(..., canale=rec['canale'])`.
  - `preview.html`: con `import_rec.canale == 'telegram'` badge `Telegram` accanto agli altri badge, e la riga "Mittente" resta.

- [ ] **Step 1: Test che falliscono**

```python
# tests/test_riepilogo_import_email.py
def test_oggetto_e_canale_telegram():
    oggetto, corpo = componi_riepilogo(_riepilogo(canale='telegram'))
    assert oggetto == '[Custode] Import da Telegram: 1 importati, 1 da confermare'
    assert 'Canale: Telegram' in corpo and 'Oggetto:' not in corpo

def test_destinazione_scelta_dal_tecnico():
    assert 'Destinazione scelta dal tecnico' in corpo

# tests/test_inventario_assenti.py
def test_righe_testo_senza_link():
    righe = righe_testo(assenti, con_link=False)
    assert not any('/apparecchi/' in r for r in righe)
    assert any('ACME' in r and 'SN1' in r for r in righe)

# tests/test_import_canale.py
def test_controlla_attese_porta_il_canale(app, amb, ia, invii):
    # verifica canale 'telegram' in attesa, inventario confermato poi controlla_attese
    assert riepiloghi[0].canale == 'telegram'
    assert any(ogg.startswith('[Custode] Import da Telegram') for _, ogg, _ in invii)

def test_anteprima_mostra_il_canale(client, app, amb):   # login superadmin come in test_import_email_assegnazione.entra
    assert 'Telegram' in client.get(f'/import/{iid}/preview').get_data(as_text=True)
```

- [ ] **Step 2:** `python -m pytest tests/test_riepilogo_import_email.py tests/test_inventario_assenti.py tests/test_import_canale.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** stesso comando + `tests/test_attesa_inventario.py` → PASS (asserzioni esistenti invariate).
- [ ] **Step 5:** commit `feat(import): riepilogo e anteprima con il canale Telegram` e push.

### Task 4: scelta del mittente e nuova analisi

**Files:**
- Modify: `import_email.py`
- Test: `tests/test_scelta_mittente.py` (nuovo)

**Interfaces:**
- Consumes: `NOTA_ATTESA_DIVISIONE`, `Riconoscimento.scelta_mittente`, `VoceFile.scelta_mittente`/`hash_sha256` (Task 2); `assegna_struttura`, `fermo_prima_dell_analisi`, `segnala_assenti`, `trova_mittente`, `perimetro`, `email_monitor._struttura_unica`.
- Produces:
  - `class SceltaNonValida(ValueError)`; `SCADENZA_SCELTA = timedelta(hours=24)`
  - `divisioni_da_chiedere(import_id: int, utente_id: int, struttura_id: int, *, adesso: datetime | None = None) -> list[tuple[int, str]]` — stessi controlli di `applica_scelta`; `[]` se l'import non è un inventario o la struttura ha al più una divisione attiva.
  - `applica_scelta(import_id: int, utente_id: int, struttura_id: int, divisione_id: int | None, *, adesso: datetime | None = None) -> None` — solleva `SceltaNonValida('Scelta non più valida.')`.
  - `rianalizza(import_id: int, ctx: ContestoMessaggio) -> VoceFile` — solleva `CodaPiena`; voce con `scelta_mittente=True` e `hash_sha256` del record; `segnala_assenti([voce], ctx.db_path)` applicata.
  - Privati estratti da `_analizza_e_decidi`, che li riusa: `_esegui_analisi(import_id, filepath, nome, ext, filename, sid, did, ctx, cfg, uso_analisi, tipo) -> None` (chiamata sincrona di `import_bp._run_import_async`) e `_decidi(import_id, filename, ext, ric, ctx, cfg, scansionato, inventari_confermati) -> VoceFile` (passi 5-7 di oggi); `_scansionato(percorso, ext) -> bool` estratto da `riconosci_file`.

Controlli comuni (`adesso` UTC senza fuso, come il DB):
1. record esistente, `canale = 'telegram'`, `imported_by = utente_id`, `annullato_il IS NULL`, `created_at >= adesso - SCADENZA_SCELTA`;
2. `trova_mittente(conn, email di utente_id)` non None; `struttura_id` nel `perimetro(conn, mittente, _struttura_unica(db_path))`; `divisione_id`, se dato, fra le divisioni attive di quella struttura;
3. stato del record, uno dei tre:
   - (a) da assegnare: `struttura_id IS NULL` ⇒ `assegna_struttura(import_id, struttura_id, divisione_id, attore_id=utente_id)`;
   - (b) inventario in attesa della divisione: `struttura_id` = quella scelta, `divisione_id IS NULL`, `stato = 'pending'`, `errori_dettaglio = NOTA_ATTESA_DIVISIONE`, nessuna riga in `import_preview` ⇒ `UPDATE divisione_id` + `log_attivita(utente_id, 'import_assegnato', 'import_history', id, "<file>: divisione <D> scelta dal mittente", struttura_id=sid)`;
   - (c) stessa scelta già applicata (`scelta_mittente` vero, stessa struttura e divisione) e `fermo_prima_dell_analisi(rec)` ⇒ nulla (callback riconsegnata dopo un riavvio);
   altrimenti `SceltaNonValida`.
4. Inventario senza `divisione_id`: se la struttura ha una sola divisione attiva si usa quella, altrimenti `SceltaNonValida`. Altri tipi: `divisione_id` None resta None salvo divisione unica.
5. Dopo (a)/(b) il riconoscimento salvato diventa: struttura e divisione scelte, `sicurezza_struttura='alta'`, `sicurezza_divisione='alta'` se c'è la divisione altrimenti `'bassa'`, `tipo`/`motivo`/`dati_letti` invariati, `scelta_mittente=True`.

`rianalizza`: richiede `fermo_prima_dell_analisi(rec)` e `scelta_mittente`; IA della struttura (`check_ai_configured(uso='import')`) non pronta ⇒ voce `da_confermare` con la nota, record invariato; `coda_import.prenota` falsa ⇒ `CodaPiena` con il record ancora `pending`; poi `stato='processing'`, `errori_dettaglio=NULL` (condizionato a `stato='pending'`), `_esegui_analisi`, `_decidi`.

- [ ] **Step 1: Test che falliscono**

```python
def test_scelta_struttura_e_rianalisi_si_conferma_da_sola(app, amb, ia):
    # inventario da assegnare (IA 'media'), applica_scelta(iid, tec, alfa, a1)
    assert rec['struttura_id'] == amb['alfa'] and 'email_senza_struttura' not in rec['filepath']
    assert Riconoscimento.da_json(rec['riconoscimento']).scelta_mittente
    voce = rianalizza(iid, ctx)
    assert voce.esito == 'importato' and voce.scelta_mittente
    assert rec_dopo['conferma_automatica'] == 1

def test_scelta_fuori_perimetro_rifiutata(...):      # tecnico tolto da beta -> SceltaNonValida, record invariato
def test_scelta_di_un_altro_utente_rifiutata(...):   # utente_id del superadmin
def test_scelta_dopo_24_ore_rifiutata(...):          # adesso = created_at + 25 h
def test_scelta_su_import_gia_assegnato_rifiutata(...):  # assegnato prima dal superadmin
def test_divisione_di_altra_struttura_rifiutata(...):    # (alfa, b1)
def test_import_da_mail_non_accetta_scelte(...):         # canale NULL
def test_scelta_ripetuta_e_idempotente(...):
    applica_scelta(...); applica_scelta(...)   # nessuna eccezione, una sola riga 'import_assegnato'
def test_divisione_per_inventario_in_attesa(...):        # caso (b), poi rianalizza -> ia.analisi == ['inventario']
def test_divisioni_da_chiedere(...):
    assert divisioni_da_chiedere(iid, tec, alfa) == [(a1, 'A1'), (a2, 'A2')]
    with pytest.raises(SceltaNonValida): applica_scelta(iid, tec, alfa, None)
def test_rianalisi_con_coda_piena_lascia_il_record_fermo(..., monkeypatch):
    monkeypatch.setattr(coda_import, 'prenota', lambda *a: False)
    with pytest.raises(CodaPiena): rianalizza(iid, ctx)
    assert rec['stato'] == 'pending'
```

- [ ] **Step 2:** `python -m pytest tests/test_scelta_mittente.py -q` → FAIL.
- [ ] **Step 3:** Implementare (estrazione di `_esegui_analisi`/`_decidi` prima, poi le funzioni nuove).
- [ ] **Step 4:** `python -m pytest tests/test_scelta_mittente.py tests/test_import_canale.py tests/test_import_email_file.py tests/test_import_email_messaggio.py tests/test_import_email_assegnazione.py -q` → PASS.
- [ ] **Step 5:** commit `feat(import): destinazione scelta dal mittente e nuova analisi` e push.

### Task 5: client della Bot API

**Files:**
- Create: `telegram_api.py`, `tests/test_telegram_api.py`

**Interfaces:**
- Produces:
  - `TOKEN_ENV = 'MEDINVENTORY_TELEGRAM_TOKEN'`; `token_da_ambiente(env: Mapping | None = None) -> str | None` (spazi tolti, vuoto ⇒ None)
  - `MAX_BYTE_FILE = 20 * 1024 * 1024`
  - `class ErroreTelegram(Exception)`: `messaggio: str` (italiano, mai il token), `codice: int | None`; `str(e) == e.messaggio`
  - `class TelegramAPI`: `__init__(self, token: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 15.0)`; `get_me() -> dict`; `get_updates(offset: int | None, timeout: int) -> list[dict]` (`allowed_updates=['message', 'callback_query']`, `limit=100`, timeout HTTP = `timeout + 10`); `send_message(chat_id: int, testo: str, tastiera: list[list[dict]] | None = None) -> dict` (`reply_markup={'inline_keyboard': tastiera}`, nessun `parse_mode`); `answer_callback(callback_id: str, testo: str | None = None) -> None`; `rimuovi_tastiera(chat_id: int, message_id: int) -> None` (`editMessageReplyMarkup`); `scarica(file_id: str, massimo: int = MAX_BYTE_FILE) -> bytes` (`getFile`, rifiuto se `file_size > massimo` senza seconda richiesta, poi download in streaming interrotto oltre `massimo`).
  - Messaggi fissi: 401 → `"Token del bot rifiutato da Telegram."`; 409 → `"Un altro processo legge gli aggiornamenti del bot (webhook o seconda istanza)."`; rete → `f"Telegram non raggiungibile ({type(e).__name__})"`; altri `ok: false` → `description` della risposta solo se non contiene il token, altrimenti `f"Errore Telegram {codice}"`; file oltre il limite → `"File troppo grande (oltre 20 MB)."`.
  - All'import del modulo: `logging.getLogger('httpx').setLevel(logging.WARNING)` e lo stesso per `'httpcore'`.

- [ ] **Step 1: Test che falliscono** (`httpx.MockTransport`, `TOKEN = '123456:FINTO-token-di-prova-abcdefghijklmnop'`)

```python
def test_get_me(): assert api.get_me()['username'] == 'custode_bot'
def test_get_updates_parametri():
    # corpo richiesta: offset 7, timeout 50, allowed_updates ['message', 'callback_query']
def test_errore_401_leggibile_senza_token():
    with pytest.raises(ErroreTelegram) as e: api.get_me()
    assert e.value.codice == 401 and TOKEN not in str(e.value)
def test_errore_di_rete_senza_token():
    # il transport solleva httpx.ConnectError con l'URL completo nel messaggio
    assert TOKEN not in str(e.value) and 'ConnectError' in str(e.value)
def test_log_httpx_senza_token(caplog):
    caplog.set_level(logging.INFO); api.get_me()
    assert TOKEN not in caplog.text
def test_scarica_oltre_il_limite_senza_download():
    # getFile con file_size 21 MB -> ErroreTelegram, una sola richiesta registrata
def test_scarica_contenuto(): assert api.scarica('f1') == b'%PDF-1.4 ...'
def test_token_da_ambiente():
    assert token_da_ambiente({}) is None
    assert token_da_ambiente({'MEDINVENTORY_TELEGRAM_TOKEN': '  '}) is None
```

- [ ] **Step 2:** `python -m pytest tests/test_telegram_api.py -q` → FAIL.
- [ ] **Step 3:** Implementare (un solo `httpx.Client` per istanza; URL costruiti dentro il modulo, mai registrati).
- [ ] **Step 4:** stesso comando + `tests/test_dipendenze.py` → PASS.
- [ ] **Step 5:** commit `feat(telegram): client della Bot API senza token nei log` e push.

### Task 6: collegamento dell'account e pagina "Il mio account"

**Files:**
- Create: `telegram_collegamento.py`, `templates/account.html`, `tests/test_telegram_collegamento.py`
- Modify: `auth.py` (rotte `/account`), `templates/base.html` (voce "Il mio account" nel menu utente, sopra "Cambia Password"), `admin.py` (due rotte di scollegamento, stato nel contesto dei form), `templates/admin/utente_form.html`, `templates/admin/tecnico_form.html`

**Interfaces:**
- Produces (`telegram_collegamento.py`, Flask-free, ogni funzione che scrive fa commit):
  - `CIFRE_CODICE = 8`, `VALIDITA_CODICE = timedelta(minutes=10)`
  - `genera_codice(conn, utente_id: int, adesso: datetime) -> str` — `secrets.randbelow(10**8)` a 8 cifre; salva `telegram_codice_hash = sha256(codice).hexdigest()` e `telegram_codice_scade`; sostituisce il precedente
  - `collega(conn, telegram_id: int, codice: str, adesso: datetime) -> Mittente | None` — codice di 8 cifre (spazi tolti), hash uguale, non scaduto, utente con ruolo ammesso, attivo, non eliminato; in una transazione azzera `telegram_id`/`telegram_collegato_il` di chi aveva quel `telegram_id`, poi collega e azzera hash e scadenza
  - `scollega(conn, utente_id: int) -> bool`, `scollega_telegram_id(conn, telegram_id: int) -> int | None` (id dell'utente scollegato)
  - `utente_collegato(conn, telegram_id: int) -> Mittente | None` — stesse regole di `trova_mittente`
  - `stato(conn, utente_id: int) -> dict` — `{'collegato': bool, 'collegato_il': str | None}`
- Rotte:
  - `GET /account` (`login_required`) → `account.html`: nome, email, ruolo, link a `auth.cambio_password`, sezione Telegram solo per ruoli ammessi (stato, "Collega Telegram", "Scollega")
  - `POST /account/telegram/codice` → risponde 200 con la pagina e il codice (nessun redirect, nessun flash: il codice si vede una volta); ruolo `utente` ⇒ 403
  - `POST /account/telegram/scollega` → `log_attivita(uid, 'telegram_scollegato', 'utenti', uid, 'dal profilo', struttura_id=None)`, redirect a `/account`
  - `POST /admin/utenti/<id>/telegram/scollega` (`admin_required` + `_check_utente_scope`) e `POST /admin/tecnici/<id>/telegram/scollega` (`superadmin_required`), `log_attivita` con l'attore, redirect alla scheda
  - Schede utente e tecnico: riga "Telegram: collegato dal <data>" / "non collegato" e bottone "Scollega" (form POST con `csrf_token`).

- [ ] **Step 1: Test che falliscono**

```python
def test_codice_otto_cifre_solo_hash_nel_db(conn, tecnico):
    codice = genera_codice(conn, tecnico, ADESSO)
    assert re.fullmatch(r'\d{8}', codice)
    riga = conn.execute('SELECT * FROM utenti WHERE id=?', (tecnico,)).fetchone()
    assert riga['telegram_codice_hash'] == hashlib.sha256(codice.encode()).hexdigest()
    assert codice not in [str(v) for v in tuple(riga)]
def test_nuovo_codice_sostituisce_il_precedente(conn, tecnico): ...  # il primo non collega piu'
def test_collega_con_codice_valido_e_monouso(conn, tecnico):
    assert collega(conn, 555, codice, ADESSO).id == tecnico
    assert collega(conn, 555, codice, ADESSO) is None
def test_codice_scaduto(conn, tecnico):    # ADESSO + 11 minuti -> None
def test_telegram_id_spostato_sul_nuovo_utente(conn, tecnico, admin):
    # 555 collegato al tecnico, codice dell'admin -> tecnico.telegram_id None, admin 555
def test_ruolo_utente_non_si_collega(conn, utente_semplice): ...
def test_disattivato_resta_collegato_ma_sconosciuto(conn, tecnico):
    # attivo = 0 -> utente_collegato(conn, 555) is None, telegram_id ancora 555
def test_codice_mostrato_una_volta(client, ...):
    html = client.post('/account/telegram/codice').get_data(as_text=True)
    codice = re.search(r'\b(\d{8})\b', html).group(1)
    assert codice not in client.get('/account').get_data(as_text=True)
def test_utente_semplice_non_genera_codice(client, ...):  # 403
def test_admin_scollega_solo_nella_sua_struttura(client, ...): ...
def test_solo_superadmin_scollega_un_tecnico(client, ...): ...
def test_schede_mostrano_lo_stato(client, ...): ...       # 'collegato' nel form utente e tecnico
def test_menu_ha_il_mio_account(client, ...): assert '/account' in html_della_home
```

- [ ] **Step 2:** `python -m pytest tests/test_telegram_collegamento.py -q` → FAIL.
- [ ] **Step 3:** Implementare (testi italiani; il template dice "Apri il bot di Custode su Telegram e scrivi /collega seguito dal codice").
- [ ] **Step 4:** stesso comando + `tests/test_utenti_routes.py tests/test_tecnici_default.py` → PASS.
- [ ] **Step 5:** commit `feat(account): pagina Il mio account e collegamento Telegram` e push.

### Task 7: logica del bot senza Flask

**Files:**
- Create: `telegram_logica.py`, `tests/test_telegram_logica.py`

**Interfaces:**
- Consumes: `VoceFile` (Task 2), `inventario_assenti.righe_testo(..., con_link=False)` (Task 3).
- Produces:
  - Costanti: `PAUSA_INVIO = 5.0`, `MAX_FILE_INVIO = 10`, `MAX_BOTTONI = 20`, `LIMITE_ASSENTI_CHAT = 20`, `MAX_TESTO = 4000`
  - `@dataclass Documento(update_id: int, file_id: str, nome: str, dimensione: int | None)`
  - `@dataclass InvioRaccolto(telegram_id: int, chat_id: int, documenti: list[Documento], oltre: list[Documento], update_ids: list[int])`
  - `class Raccoglitore(pausa: float = PAUSA_INVIO, massimo: int = MAX_FILE_INVIO)`: `aggiungi(telegram_id, chat_id, doc: Documento, adesso: float) -> None`, `pronti(adesso: float) -> list[InvioRaccolto]`, `aperti() -> bool`
  - `class RegistroOffset` (thread-safe): `prendi(update_id: int) -> bool` (False se già preso o sotto l'offset confermato; altrimenti lo segna preso e aperto), `concludi(update_ids: Iterable[int]) -> None`, `offset() -> int | None`, `ha_aperti() -> bool`
  - `class LimiteFrequenza(massimo: int, finestra: float)`: `bloccato(chiave, adesso) -> bool`, `registra(chiave, adesso) -> None`, `consenti(chiave, adesso) -> bool` (registra se consentito)
  - `@dataclass(frozen=True) Callback(tipo: str, import_id: int, struttura_id: int | None, divisione_id: int | None)`; `codifica_struttura(import_id, struttura_id) -> str` (`'s:<iid>:<sid>'`), `codifica_divisione(import_id, struttura_id, divisione_id) -> str` (`'d:<iid>:<sid>:<did>'`), `codifica_altro(import_id) -> str` (`'x:<iid>'`), `decodifica(data: str) -> Callback | None` (regex esatte, id `\d{1,10}`, altrimenti None)
  - `tastiera(scelte: list[tuple[str, str]], altro: str | None) -> list[list[dict]]` — un bottone per riga, testo tagliato a 60 caratteri, al massimo `MAX_BOTTONI` scelte, poi il bottone `"Altro: lo assegnerà l'amministratore"` con `altro`
  - Testi: `TESTO_AIUTO` (come collegarsi con `/collega`, mandare PDF o Excel come file; nessun nome di struttura), `TESTO_NON_COLLEGATO = "Account non collegato: usa /collega"`, `TESTO_SOLO_FILE` ("Manda il PDF o l'Excel come file, non come foto."), `TESTO_CODICE_ERRATO = "Codice non valido o scaduto."`, `TESTO_TROPPI_TENTATIVI = "Troppi tentativi, riprova più tardi."`, `TESTO_CODA_PIENA = "Molte analisi in corso: i file verranno elaborati appena possibile."`, `TESTO_NON_DISPONIBILE = "Servizio non disponibile, riprova più tardi."`, `TESTO_SCELTA_NON_VALIDA = "Scelta non più valida."`, `TESTO_ALTRO = "Lo assegnerà l'amministratore."`, `testo_ricevuti(n: int) -> str` (`f"Ricevuti {n} file, analisi in corso."`)
  - `testo_esito(voci: list[VoceFile], destinazioni: dict[int, tuple[str | None, str | None]]) -> str` — una riga per file: `importato in S / D (conteggi)`, `in revisione` (`da_confermare`, `in_attesa`), `già ricevuto`, `non elaborato` (+ la `nota` solo per `scartato` e `ignorato`); destinazione da `destinazioni[import_id]` o dai nomi della voce; poi la segnalazione 3.0.3 con `righe_testo(v.assenti, LIMITE_ASSENTI_CHAT, con_link=False)`. Mai `motivo`, `anomalie`, `import_id`.
  - `dividi(testo: str, massimo: int = MAX_TESTO) -> list[str]` — taglia sugli a capo; una riga più lunga di `massimo` si taglia a `massimo`

Algoritmi (gli unici fissati qui):

```python
# Raccoglitore: chiude un invio quando l'ultimo documento e' piu' vecchio di `pausa`.
def aggiungi(self, telegram_id, chat_id, doc, adesso):
    corso = self._aperti.setdefault(telegram_id, _InCorso(InvioRaccolto(telegram_id, chat_id, [], [], []), adesso))
    inv = corso.invio
    (inv.documenti if len(inv.documenti) < self.massimo else inv.oltre).append(doc)
    inv.update_ids.append(doc.update_id)
    corso.ultimo = adesso

def pronti(self, adesso):
    chiusi = [t for t, c in self._aperti.items() if adesso - c.ultimo > self.pausa]
    return [self._aperti.pop(t).invio for t in chiusi]

# RegistroOffset: si conferma fino all'aggiornamento aperto piu' vecchio.
def offset(self):
    with self._lock:
        if self._aperti:
            return min(self._aperti)
        return None if self._massimo is None else self._massimo + 1
# prendi(): False se update_id in self._presi o update_id < offset();
#           altrimenti aggiunge a _presi e _aperti, aggiorna _massimo.
# concludi(): toglie da _aperti; poi pota da _presi gli id < offset().
```

- [ ] **Step 1: Test che falliscono**

```python
def test_documenti_con_pause_fino_a_cinque_secondi_un_invio():
    r.aggiungi(1, 1, doc(10), 0.0); r.aggiungi(1, 1, doc(11), 4.0); r.aggiungi(1, 1, doc(12), 9.0)
    assert r.pronti(14.0) == []
    (inv,) = r.pronti(14.01); assert [d.update_id for d in inv.documenti] == [10, 11, 12]
def test_utenti_diversi_invii_separati(): ...
def test_undicesimo_file_va_in_oltre():
    assert len(inv.documenti) == 10 and len(inv.oltre) == 1 and len(inv.update_ids) == 11
def test_offset_fermo_sull_aperto_piu_vecchio():
    for u in (10, 11, 12): reg.prendi(u)
    reg.concludi([11, 12]); assert reg.offset() == 10
    reg.concludi([10]); assert reg.offset() == 13
def test_update_gia_preso_o_confermato_non_si_riprende():
    assert reg.prendi(10) and not reg.prendi(10)
    reg.concludi([10]); assert not reg.prendi(10)
def test_offset_none_all_avvio(): assert RegistroOffset().offset() is None
def test_limite_cinque_all_ora():
    for _ in range(5): lim.registra(7, 0.0)
    assert lim.bloccato(7, 10.0) and not lim.bloccato(7, 3601.0)
def test_callback_codifica_e_rifiuti():
    assert decodifica('s:12:3') == Callback('s', 12, 3, None)
    assert decodifica('d:12:3:4') == Callback('d', 12, 3, 4)
    for cattiva in ('s:12:3:4', 's:-1:3', 'x:1:2', 'z:1', 's:12:' + '9' * 11, ''):
        assert decodifica(cattiva) is None
    assert len(codifica_divisione(10**9, 10**9, 10**9).encode()) <= 64
def test_tastiera_venti_piu_altro():
    righe = tastiera([(f'S{i}', f's:1:{i}') for i in range(25)], 'x:1')
    assert len(righe) == 21 and righe[-1][0]['text'].startswith('Altro')
def test_esito_senza_motivi_anomalie_ne_link():
    t = testo_esito([VoceFile('a.pdf', 'da_confermare', import_id=5, motivo='MOTIVO', anomalie=['ANOMALIA'], assenti=assenti)], {5: ('Alfa', 'A1')})
    assert 'MOTIVO' not in t and 'ANOMALIA' not in t and '/apparecchi/' not in t and '/import/' not in t
    assert 'in revisione' in t
def test_esito_importato_con_destinazione_e_conteggi(): ...   # 'importato in Alfa / A1' e '2 inseriti'
def test_esito_scartato_mostra_la_nota(): ...                 # 'File troppo grande (oltre 20 MB).'
def test_dividi_rispetta_il_limite():
    parti = dividi('\n'.join('x' * 100 for _ in range(200)))
    assert all(len(p) <= 4000 for p in parti) and '\n'.join(parti).count('x') == 20000
```

- [ ] **Step 2:** `python -m pytest tests/test_telegram_logica.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** stesso comando → PASS.
- [ ] **Step 5:** commit `feat(telegram): raccolta degli invii, offset, limiti e testi` e push.

### Task 8: bot — polling, comandi, collegamento in chat, avvio e arresto

**Files:**
- Create: `telegram_bot.py`, `tests/test_telegram_bot.py`
- Modify: `tests/telegram_finta.py` (`FintaAPI`), `tests/conftest.py` (fixture autouse che toglie `MEDINVENTORY_TELEGRAM_TOKEN`), `scheduler.py` (`init_scheduler`, `stop_scheduler`), `auth.py` + `templates/account.html` (username del bot nelle istruzioni, se attivo)

**Interfaces:**
- Consumes: `TelegramAPI`, `ErroreTelegram`, `token_da_ambiente` (Task 5); `telegram_collegamento.*` (Task 6); `Raccoglitore`, `RegistroOffset`, `LimiteFrequenza`, testi (Task 7).
- Produces:
  - `class Bot`: `__init__(self, app, api, *, orologio: Callable[[], float] = time.monotonic)`; `avvia() -> None` (thread daemon `telegram-polling` e `telegram-lavoro`); `ferma(attesa: float = 5.0) -> None`; `giro_sicuro() -> float` (un giro del ciclo con la gestione degli errori; restituisce i secondi da attendere prima del giro dopo); `parametri_giro() -> tuple[int, float]`; `gestisci_update(update: dict) -> None`; `chiudi_invii_pronti() -> None`; `lavora_una_volta() -> bool` (Task 9 lo riempie; qui `False` a coda vuota); attributi `registro`, `raccoglitore`
  - Modulo: `avvia(app) -> Bot | None` (None senza token), `ferma() -> None`, `stato() -> dict` = `{'stato': 'non_configurato' | 'avvio' | 'attivo' | 'errore', 'username': str | None, 'errore': str | None}`, `bot_attivo() -> Bot | None`
  - `PAUSA_CON_APERTI = 2.0`, `TIMEOUT_LUNGO = 50`, `TIMEOUT_RACCOLTA = 1`
  - `tests/telegram_finta.py`: `FintaAPI` con la stessa interfaccia di `TelegramAPI`; `get_updates` rispetta l'offset; registri `inviati: list[(chat_id, testo, tastiera)]`, `scaricati: list[file_id]`, `risposte_callback`, `tastiere_rimosse`; `file: dict[file_id, bytes]`; `errore_prossimo: ErroreTelegram | None`. Helper `update_documento(update_id, telegram_id, nome, *, file_id=None, dimensione=None, chat='private')`, `update_testo(...)`, `update_callback(...)`.

Ciclo di polling (thread `telegram-polling`):

```python
def parametri_giro(self):
    if self.registro.ha_aperti():
        return 0, PAUSA_CON_APERTI          # Telegram restituirebbe subito gli stessi update
    return (TIMEOUT_RACCOLTA if self.raccoglitore.aperti() else TIMEOUT_LUNGO), 0.0

# giro_sicuro(): se manca lo username, get_me() -> stato 'attivo' con username;
# timeout, pausa = parametri_giro(); get_updates(registro.offset(), timeout);
# gestisci_update per ognuno; chiudi_invii_pronti(); stato 'attivo'; return pausa.
# ErroreTelegram -> stato 'errore' con e.messaggio; return attesa 5 s raddoppiata
# a ogni errore consecutivo fino a 300 s (401: 300 s subito).
# Il thread: while not _ferma.is_set(): _ferma.wait(giro_sicuro()).
```

Smistamento in `gestisci_update` (ogni update passa prima da `registro.prendi`; se False si ignora):
- chat non privata, `edited_message` e tipi sconosciuti ⇒ concluso, nessuna risposta;
- `/start`, `/aiuto` ⇒ `TESTO_AIUTO`; testo libero da chiunque ⇒ `TESTO_AIUTO`;
- `/collega <codice>`: `LimiteFrequenza(5, 3600)` per `from.id` bloccato ⇒ `TESTO_TROPPI_TENTATIVI` senza verificare; `collega()` riuscito ⇒ `"Account collegato: <nome>."` e `log_attivita(uid, 'telegram_collegato', 'utenti', uid, f'utente Telegram {from_id}', struttura_id=None)`; fallito ⇒ `registra` e `TESTO_CODICE_ERRATO`;
- `/scollega` ⇒ `scollega_telegram_id`, `log_attivita(..., 'telegram_scollegato', ...)`, `"Account scollegato."` / `"Nessun account collegato."`;
- documento da non collegato ⇒ niente `getFile`, `TESTO_NON_COLLEGATO` al massimo una volta al minuto per `from.id`, `log_attivita(None, 'telegram_non_collegato', 'telegram', None, f'utente Telegram {from_id}: {nome}', struttura_id=None)` al massimo una volta all'ora per `from.id`; concluso;
- documento da collegato ⇒ `raccoglitore.aggiungi` (resta aperto);
- foto, video, audio, voce, sticker da collegato ⇒ `TESTO_SOLO_FILE`;
- `callback_query` ⇒ Task 9.
Errori di `send_message` si registrano nel log e non impediscono di concludere l'update. Le chiamate a DB e `log_attivita` girano in `with app.app_context()`.

`init_scheduler(app)`: dopo `_scheduler.start()` chiama `telegram_bot.avvia(app)`; `stop_scheduler()`: chiama `telegram_bot.ferma()`.

- [ ] **Step 1: Test che falliscono**

```python
def test_conftest_toglie_la_variabile():
    assert 'MEDINVENTORY_TELEGRAM_TOKEN' not in os.environ
def test_senza_token_non_parte(app):
    assert telegram_bot.avvia(app) is None and telegram_bot.stato()['stato'] == 'non_configurato'
def test_scheduler_avvia_e_ferma_il_bot(app, monkeypatch): ...  # avvia/ferma registrati
def test_parametri_giro(bot, collegato):
    assert bot.parametri_giro() == (50, 0.0)
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv'))
    assert bot.parametri_giro() == (0, 2.0)
def test_chat_di_gruppo_ignorata(bot, api):
    bot.gestisci_update(update_testo(1, 99, '/aiuto', chat='group'))
    assert api.inviati == [] and bot.registro.offset() == 2
def test_aiuto_non_nomina_strutture(bot, api, amb):
    assert 'Ospedale Alfa' not in api.inviati[-1][1] and '/collega' in api.inviati[-1][1]
def test_collega_con_codice(bot, api, amb): ...       # telegram_id salvato, riga 'telegram_collegato'
def test_sesto_codice_errato_non_verificato(bot, api, monkeypatch):
    # 5 codici errati, poi collega() sostituito da una funzione che fallisce il test
    assert api.inviati[-1][1] == 'Troppi tentativi, riprova più tardi.'
def test_file_da_sconosciuto_non_scaricato(bot, api, app):
    # due documenti a 1 s: api.scaricati == [], una sola risposta, una sola riga 'telegram_non_collegato'
    assert api.inviati[0][1] == 'Account non collegato: usa /collega'
def test_foto_da_collegato_risposta_d_aiuto(bot, api, collegato): ...
def test_stesso_update_una_sola_volta(bot, api): ...
def test_offset_non_supera_un_invio_aperto(bot, api, collegato):
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv'))
    bot.gestisci_update(update_testo(11, TEC_TG, '/aiuto'))
    assert bot.registro.offset() == 10
def test_errore_di_polling_stato_senza_token(bot, api):
    api.errore_prossimo = ErroreTelegram('Token del bot rifiutato da Telegram.', 401)
    assert bot.giro_sicuro() == 300
    assert telegram_bot.stato()['stato'] == 'errore' and TOKEN not in telegram_bot.stato()['errore']
def test_pagina_account_mostra_lo_username(client, ...): ...   # '@custode_bot' con bot attivo
```

- [ ] **Step 2:** `python -m pytest tests/test_telegram_bot.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** stesso comando + `tests/test_avvio.py tests/test_arresto.py tests/test_telegram_collegamento.py` → PASS.
- [ ] **Step 5:** commit `feat(telegram): polling, comandi e collegamento in chat` e push.

### Task 9: bot — invii, esiti, bottoni, coda piena, fine attesa

**Files:**
- Modify: `telegram_bot.py`, `scheduler.py` (`_check_emails`)
- Test: `tests/test_telegram_invii.py` (nuovo)

**Interfaces:**
- Consumes: `elabora_allegati`, `ContestoMessaggio`, `FATTO`/`RIPROVA` (Task 2); `RiepilogoMessaggio(canale=...)`, `invia_riepiloghi` (Task 3); `applica_scelta`, `divisioni_da_chiedere`, `rianalizza`, `SceltaNonValida`, `CodaPiena` (Task 4); `TelegramAPI.scarica`, `MAX_BYTE_FILE` (Task 5); `utente_collegato` (Task 6); testi, `tastiera`, `decodifica`, `dividi` (Task 7); `Bot` (Task 8).
- Produces:
  - `RITARDO_CODA_PIENA = 60.0`
  - `notifica_attese(riepiloghi: list[RiepilogoMessaggio]) -> None` (no-op senza bot) — per ogni riepilogo con `canale == 'telegram'` e ogni voce con `import_id`: `imported_by` → `telegram_id`, solo se `utente_collegato` ⇒ `testo_esito([voce], ...)` in chat
  - Lavori privati nella coda del thread di lavoro (`collections.deque` + `threading.Condition`; `lavora_una_volta` prende il primo lavoro con `non_prima_di <= orologio()`, gli altri restano in ordine): `_LavoroInvio(invio, allegati: list | None, voci_iniziali, concluse, avvisato_coda, non_prima_di)` e `_LavoroScelta(callback, telegram_id, chat_id, message_id, update_id, applicata, avvisato_coda, non_prima_di)`
- `scheduler._check_emails`: `riepiloghi = import_email.controlla_attese(...)` poi `telegram_bot.notifica_attese(riepiloghi)` nello stesso contesto app.

Invio (alla chiusura: `testo_ricevuti(len(documenti) + len(oltre))`, poi in coda):
1. `utente_collegato` di nuovo ⇒ se None: `TESTO_NON_COLLEGATO`, concluso, nulla salvato.
2. `cfg_sistema = get_ai_config(struttura_id=_struttura_unica(db), ...)`, `check_ai_configured(uso='email')` falso ⇒ `TESTO_NON_DISPONIBILE`, concluso, nulla salvato.
3. Solo al primo giro (risultato tenuto sul lavoro): estensione fuori da `ALLOWED_IMPORT_EXT` ⇒ `VoceFile(nome, 'ignorato', nota='formato non supportato')`; `dimensione > MAX_BYTE_FILE` ⇒ `'scartato'`, nota `"File troppo grande (oltre 20 MB)."`, nessun download; errore di download ⇒ `'fallito'`, nota `'download non riuscito'`; `allegati.verifica()` ⇒ `'scartato'` con la nota; `oltre` ⇒ `'ignorato'`, nota `'oltre i 10 file per invio'`; gli altri diventano `AllegatoEmail(nome, dati, ext, sha256)`.
4. `ctx = ContestoMessaggio(..., oggetto='Telegram', indirizzo=mittente.email, canale='telegram', chiedi_divisione=True)`; `voci, esito = elabora_allegati(list(allegati), voci_iniziali if primo giro else [], ctx)`.
5. `RIPROVA` ⇒ `concluse += [v for v in voci if v.esito != 'rimandato']`, `TESTO_CODA_PIENA` una sola volta, `non_prima_di = orologio() + RITARDO_CODA_PIENA`, lavoro in fondo alla coda; gli update restano aperti.
6. `FATTO` ⇒ `finali = concluse + [v for v in voci if not (v.esito == 'gia_ricevuto' and v.hash_sha256 in {c.hash_sha256 for c in concluse})]`; in chat `testo_esito(finali, destinazioni)` spezzato con `dividi` (destinazioni lette da `import_history` + `strutture` + `divisioni` per gli `import_id` delle voci); per ogni voce con `scelta='struttura'` un messaggio `"<file>: a quale struttura appartiene?"` con `tastiera` delle strutture del perimetro (`codifica_struttura`) e `codifica_altro`; con `scelta='divisione'` `"<file>: per quale divisione di <S>?"` con le divisioni attive (`codifica_divisione`) e `codifica_altro`; poi `invia_riepiloghi(config, conn, RiepilogoMessaggio(mittente.email, mittente.nome or None, 'Telegram', ricevuto_il, finali, canale='telegram'), None)`; update conclusi.
7. Eccezione imprevista ⇒ log, `"Errore imprevisto: riprova più tardi."`, update conclusi.

Callback (risposta sempre con `answer_callback`; chat non privata ignorata):
- `decodifica` None, mittente non collegato, import di un altro (`imported_by`) ⇒ `TESTO_SCELTA_NON_VALIDA`, concluso.
- `x` ⇒ `rimuovi_tastiera`, `TESTO_ALTRO`, concluso.
- `s` ⇒ `divisioni_da_chiedere(iid, uid, sid)`: `SceltaNonValida` ⇒ non valida; lista non vuota ⇒ tastiera delle divisioni (fino a 20 + Altro), concluso; vuota ⇒ `_LavoroScelta` con `divisione_id=None`, update aperto.
- `d` ⇒ `_LavoroScelta`, update aperto.
- `_LavoroScelta`: `applica_scelta` una volta (`SceltaNonValida` ⇒ non valida, concluso), poi `rianalizza`: `CodaPiena` ⇒ come il passo 5 dell'invio; voce ⇒ `rimuovi_tastiera`, esito in chat, `invia_riepiloghi` con `canale='telegram'` (la voce ha `scelta_mittente`), concluso.

- [ ] **Step 1: Test che falliscono** (scenario `amb` + tecnico collegato con `telegram_id = TEC_TG`; `invii` finto di `posta.invia`; orologio finto)

```python
def test_csv_importato_esito_in_chat_e_riepilogo(bot, api, amb, ia, invii):
    assert api.inviati[0][1] == 'Ricevuti 1 file, analisi in corso.'
    assert bot.lavora_una_volta()
    assert 'importato in Ospedale Alfa / A1' in api.inviati[-1][1]
    assert any(d == 'sa@x.it' and o.startswith('[Custode] Import da Telegram') for d, o, _ in invii)
    assert not any(d == 'tecnico@ditta.it' for d, _, _ in invii)
    assert bot.registro.offset() == ultimo_update + 1
def test_due_file_un_invio_inventario_prima(...):   # ia.analisi == ['inventario', 'verifica_elettrica'], un solo riepilogo
def test_file_oltre_20_mb_non_scaricato(...):       # api.scaricati == [], 'File troppo grande' in chat
def test_formato_non_supportato(...): ...
def test_ia_non_configurata_nessun_file_salvato(...):
    assert 'Servizio non disponibile' in api.inviati[-1][1]
    assert _n_import(app) == 0 and os.listdir(uploads) in ([], ...)   # nessun file nuovo
def test_utente_disattivato_durante_l_invio(...):   # attivo = 0 fra chiusura e lavoro -> non collegato, nessun import
def test_coda_piena_riprova_dopo_un_minuto_senza_bloccare(bot, api, ..., monkeypatch):
    # prenota falsa: TESTO_CODA_PIENA una volta; un secondo tecnico nel frattempo e' elaborato;
    # orologio + 61 s e prenota vera: esito in chat, un solo riepilogo per il primo invio,
    # offset fermo sul primo invio finche' non concluso
def test_update_riconsegnati_dopo_riavvio_gia_ricevuto(...):  # nuovo Bot, stessi update -> 'già ricevuto'
def test_struttura_incerta_bottoni_solo_del_perimetro(...):
    # struttura 'Gamma' fuori perimetro: assente; Alfa e Beta presenti; ultimo bottone 'Altro'
def test_bottoni_struttura_poi_divisione_poi_conferma(...):
    # 's:<iid>:<alfa>' -> tastiera A1/A2; 'd:<iid>:<alfa>:<a1>' -> lavora -> 'importato'
    assert 'Destinazione scelta dal tecnico' in _riepilogo(invii)
def test_callback_di_un_altro_tecnico_rifiutata(...):  # 'Scelta non più valida.', record invariato
def test_callback_fuori_perimetro_rifiutata(...):      # 's:<iid>:<gamma>'
def test_inventario_divisione_incerta_niente_analisi_prima_della_scelta(...):  # ia.analisi == [] fino a 'd:'
def test_altro_lascia_al_superadmin(...):              # record ancora da assegnare, tastiera rimossa
def test_fine_attesa_esito_in_chat(...):
    # verifica Telegram in attesa, inventario confermato, controlla_attese + notifica_attese
    assert any(c == TEC_TG and 'importato' in t for c, t, _ in api.inviati)
def test_chat_senza_motivi_link_ne_anomalie(...):
    assert all('/import/' not in t and '/apparecchi/' not in t and 'intestazione' not in t
               for _, t, _ in api.inviati)
def test_messaggi_entro_4096_caratteri(...):            # segnalazione con 60 assenti
    assert all(len(t) <= 4096 for _, t, _ in api.inviati)
```

- [ ] **Step 2:** `python -m pytest tests/test_telegram_invii.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** `python -m pytest tests/test_telegram_invii.py tests/test_telegram_bot.py tests/test_scelta_mittente.py tests/test_import_email_messaggio.py tests/test_report_scheduler.py -q` → PASS.
- [ ] **Step 5:** commit `feat(telegram): invii, esito in chat, scelte con bottoni` e push.

### Task 10: stato del sistema, diagnosi, `configura.sh telegram`

**Files:**
- Modify: `admin.py` (`stato_sistema` passa `telegram=telegram_bot.stato()`), `templates/admin/stato_sistema.html`, `manutenzione_lib/diagnosi.py` (`controllo_telegram` in coda a `CONTROLLI`), `deploy/podman/configura.sh`
- Create: `deploy/podman/custode-web-telegram.conf`
- Test: `tests/test_stato_sistema_routes.py`, `tests/test_manutenzione.py`, `tests/test_podman_deploy.py`

**Interfaces:**
- Consumes: `telegram_bot.stato()` (Task 8), `TelegramAPI.get_me`, `ErroreTelegram`, `token_da_ambiente` (Task 5).
- Produces:
  - Riga "Bot Telegram" nella pagina: `non configurato` / `attivo come @<username>` / `errore: <messaggio>` (autoescape; mai il token).
  - `controllo_telegram(conn, config, fotografia) -> Esito | None`: variabile assente ⇒ None; `TelegramAPI(token, timeout=10).get_me()` riuscito ⇒ None; `ErroreTelegram` ⇒ `Esito('avviso', 'Bot Telegram non raggiungibile', e.messaggio, 'sudo bash deploy/podman/configura.sh telegram')`.
  - `custode-web-telegram.conf`, righe utili (commenti ammessi) esattamente:
    ```
    [Container]
    Secret=custode-telegram-token,type=env,target=MEDINVENTORY_TELEGRAM_TOKEN
    ```
  - `configura.sh`: `normalizza_token_bot` (ultima parola, `^[0-9]{5,15}:[A-Za-z0-9_-]{30,}$`, altrimenti uscita 1 senza output); `installa_telegram_dropin` (solo se `podman secret exists custode-telegram-token`: copia in `$(quadlet_dir)/custode-web.container.d/telegram.conf`, cartella creata con `crea_dir_utente`), chiamata anche da `installa_unita`; `cmd_telegram` (`read -rs testo_bot`, `chiave_bot=$(normalizza_token_bot "$testo_bot")`, `printf '%s' "$chiave_bot" | as_custode podman secret create --replace custode-telegram-token - >/dev/null`, `unset`, drop-in, `daemon-reload`, se il pod è acceso `restart custode-web.service`); `cmd_telegram_off` (toglie drop-in, `podman secret rm custode-telegram-token`, `daemon-reload`, riavvio di `custode-web` se acceso); comandi `telegram)` e `telegram-off)` nel dispatch, voci 11 e 12 nel menu, riga `Bot Telegram configurato (segreto): si/no` in `cmd_stato`, drop-in rimosso e `podman secret rm custode-telegram-token` elencato in `cmd_disinstalla`. Nomi variabili `testo_bot`/`chiave_bot`: i test esistenti cercano `$token` e `$incollato` come sottostringhe.

- [ ] **Step 1: Test che falliscono**

```python
# tests/test_stato_sistema_routes.py
def test_riga_bot_attivo(client, ..., monkeypatch):
    monkeypatch.setattr(telegram_bot, 'stato', lambda: {'stato': 'attivo', 'username': 'custode_bot', 'errore': None})
    assert '@custode_bot' in html
def test_riga_bot_non_configurato(client, ...): assert 'non configurato' in html
def test_riga_bot_errore_escapata(client, ...): ...   # '<b>' nell'errore -> '&lt;b&gt;'

# tests/test_manutenzione.py
def test_diagnosi_telegram_senza_variabile(monkeypatch):
    monkeypatch.delenv('MEDINVENTORY_TELEGRAM_TOKEN', raising=False)
    monkeypatch.setattr(telegram_api, 'TelegramAPI', _esplode)
    assert diagnosi.controllo_telegram(None, {}, {}) is None
def test_diagnosi_telegram_avviso_se_get_me_fallisce(monkeypatch):
    esito = diagnosi.controllo_telegram(None, {}, {})
    assert esito.gravita == 'avviso' and TOKEN not in esito.dettaglio
    assert esito.rimedio == 'sudo bash deploy/podman/configura.sh telegram'

# tests/test_podman_deploy.py
def test_web_container_non_nomina_il_segreto_telegram():
    assert 'custode-telegram-token' not in _leggi('deploy/podman/custode-web.container')
def test_dropin_telegram_solo_il_segreto():
    assert _righe('deploy/podman/custode-web-telegram.conf') == [
        '[Container]', 'Secret=custode-telegram-token,type=env,target=MEDINVENTORY_TELEGRAM_TOKEN']
def test_configura_non_espone_mai_il_token_del_bot():
    consegna = "printf '%s' \"$chiave_bot\" | as_custode podman secret create --replace custode-telegram-token -"
    # ogni riga con $chiave_bot comincia con consegna o e' l'assegnazione da normalizza_token_bot;
    # ogni riga con $testo_bot == 'if ! chiave_bot=$(normalizza_token_bot "$testo_bot"); then'
def test_dropin_solo_con_il_segreto():
    assert 'podman secret exists custode-telegram-token' in _corpo(testo, 'installa_telegram_dropin')
def test_telegram_off_toglie_dropin_e_segreto(): ...
@pytest.mark.skipif(BASH is None, reason="bash non disponibile")
def test_normalizza_token_bot_estrae(): ...          # '123456789:' + 'A' * 35, anche preceduto da testo
@pytest.mark.skipif(BASH is None, reason="bash non disponibile")
def test_normalizza_token_bot_rifiuta(): ...         # '', 'abc', '123:corto', token con ';'
# test_configura_offre_ogni_comando: aggiungere 'telegram' e 'telegram-off'
```

- [ ] **Step 2:** `python -m pytest tests/test_stato_sistema_routes.py tests/test_manutenzione.py tests/test_podman_deploy.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** stesso comando + `tests/test_diagnosi_notturna.py tests/test_stato_sistema.py tests/test_versione_schema.py` → PASS.
- [ ] **Step 5:** commit `feat(deploy): bot Telegram nello stato del sistema e in configura.sh` e push.

### Task 11: documentazione e rilascio 3.1.0

**Files:**
- Modify: `app.py` (`APP_VERSION = '3.1.0'`), `config.example.json` (`"version": "3.1.0"`), `tests/test_versione_schema.py` (`test_versione_3_0_3` → `test_versione_3_1_0`), `tests/test_impianti.py` (attese `'3.1.0'`), `CLAUDE.md` e `AGENTS.md`, `DOCUMENTAZIONE.md`, `docs/DEPLOYMENT.md`, `CHANGELOG.md`

Contenuti:
- `CLAUDE.md`/`AGENTS.md`: riga 7 `v3.1.0`; tabella Services con `schema_telegram.py`, `telegram_api.py`, `telegram_collegamento.py`, `telegram_logica.py`, `telegram_bot.py`; `import_email.py` (cuore condiviso, `applica_scelta`, `rianalizza`); ruolo `tecnico` (bot Telegram dopo il collegamento da "Il mio account"); Database (schema 310: colonne `utenti.telegram_*`, `import_history.canale`, indice solo in `schema_telegram.py`); sezione "Importing another installation" (colonne 3.1.0 non copiate); Container deployment (segreto `custode-telegram-token` solo come drop-in di `custode-web` via `configura.sh telegram` / `telegram-off`, mai in `custode-web.container`); AI Features punto 3 (import da Telegram); Configuration (`MEDINVENTORY_TELEGRAM_TOKEN` solo da ambiente).
- `DOCUMENTAZIONE.md`: sezione "Invio da Telegram" per i tecnici (collegamento con codice, cosa mandare, bottoni, esito, limiti 20 MB e 10 file) e piè di pagina `v3.1.0`.
- `docs/DEPLOYMENT.md`: sezione "Bot Telegram" (BotFather `/newbot`, `/setjoingroups` disattivato, `sudo bash deploy/podman/configura.sh telegram`, verifica con `configura.sh stato` e "Stato del sistema", spegnimento con `telegram-off`); `telegram` e `telegram-off` nella tabella dei comandi.
- `CHANGELOG.md`: `## [3.1.0] - 2026-12-03` con Aggiunto (bot, collegamento, pagina account, canale nella pagina import, riga di stato, diagnosi, `configura.sh telegram`) e Modificato (schema 310, oggetto del riepilogo per canale).

- [ ] **Step 1:** Aggiornare versione, test di versione e documenti.
- [ ] **Step 2:** Suite completa `python -m pytest tests/ -q` (circa 15 minuti) → tutto verde.
- [ ] **Step 3:** commit `chore(release): 3.1.0` e push.
