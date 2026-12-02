# Allegati mancanti e controllo di integrità (2.9.3) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** rendere visibile al superadmin l'esito della diagnosi (pagina "Stato del sistema" + diagnosi notturna con mail solo su errori nuovi) e dargli un modo sicuro, mai automatico, per togliere i riferimenti ad allegati che non esistono più sul disco.

**Architecture:** due moduli nuovi senza Flask. `allegati_mancanti.py` elenca i riferimenti mancanti partendo da `struttura_service.COLONNE_ALLEGATI`, decide se la rimozione è plausibile (protezione dal volume non montato) e rimuove solo le chiavi mostrate e ancora mancanti. `stato_sistema.py` esegue `manutenzione_lib.stato.raccogli` + `diagnosi.esegui`, salva l'esito in un file JSON accanto al database e decide quando una mail è dovuta. `scheduler.py` aggiunge il task notturno; `admin.py` le pagine dietro `@operazione_globale_required`. Nessuna tabella nuova: `user_version` resta 291.

**Tech Stack:** Flask 3, SQLite, Jinja + Bootstrap 5, `posta.invia`, pytest.

**Spec:** docs/superpowers/specs/2026-12-02-allegati-integrita-2.9.3-design.md

**Punto di partenza:** rilascio 2.9.2 completato (`APP_VERSION = "2.9.2"`, `config.example.json` 2.9.2, `PRAGMA user_version` 291, nessun cambio di schema).

## Global Constraints

- Rimozione dei riferimenti **mai automatica**: solo pulsante nella pagina, poi pagina di riepilogo, poi secondo pulsante. Nessun task, CLI o scheduler la chiama.
- La conferma agisce sull'elenco mostrato: chiavi inviate ∩ mancanti ricalcolati, valore della colonna identico. Mai un nuovo elenco più largo.
- Rifiuto se la cartella uploads è assente, se non contiene alcun file mentre il database cita allegati, o se i mancanti sono più di `MINIMO_PER_QUOTA = 5` **e** più del `SOGLIA_QUOTA = 0.5` dei riferimenti.
- Effetti per tabella: `documenti`, `impianti_documenti` → riga cancellata; `apparecchi.foto_path`, `manutenzioni.verbale_path`, `verifiche.documento_path`, `impianti_interventi.verbale_path`, `strutture.logo_path` → NULL; `import_history.filepath` → `''` (stringa vuota = "file non più disponibile", stessa convenzione di `importa_installazione.py:1228`).
- Tutta la rimozione + `log_attivita` in una sola `models.transazione()`; `log_attivita(..., struttura_id=None)` con l'elenco dei percorsi.
- Mail ai superadmin solo se ci sono esiti `gravita == 'errore'` e l'impronta degli errori è diversa dall'ultima notificata; in installazione `single_struttura` senza superadmin attivi, agli admin attivi.
- Le nuove pagine: `@operazione_globale_required` (superadmin; admin solo in single-struttura). Admin di struttura in multi: respinto.
- `allegati_mancanti.py` e `stato_sistema.py` senza Flask (come `posta.py`, `struttura_service.py`); i percorsi di stato via `app.config['DATABASE_PATH']`/`UPLOADS_PATH`, che passano già da `percorsi`.
- Riusare `COLONNE_ALLEGATI`, `manutenzione_lib.stato.raccogli`, `manutenzione_lib.diagnosi.esegui`: non riscriverli.
- SQL parametrizzato con `?`; nomi di tabella/colonna nelle f-string solo da `COLONNE_ALLEGATI`, mai dal form.
- Ogni form POST con `{{ csrf_token() }}`. Testi UI, nomi, commenti e nomi dei test in italiano.
- `esempifile/` mai letto, copiato o citato.
- Ogni commit termina con `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` ed è seguito da `git push`.

## Review Focus

1. **Filesystem case-sensitive (container Fedora).** Oggi `stato._sezione_uploads` controlla l'esistenza su percorsi **minuscolizzati** (`pulisci_uploads.percorsi_referenziati` fa `.lower()`): su Linux `strutture/1/foto/Foto.JPG` risulta mancante anche se c'è. Probabile causa (almeno in parte) dei 48 mancanti della VM. L'elenco nuovo confronta il valore così com'è. Test: Task 1 `test_maiuscole_confrontate_come_sono`, `test_la_fotografia_usa_lo_stesso_elenco`.
2. **Volume non montato ma cartella ricreata vuota.** `create_app()` fa `os.makedirs(UPLOADS_PATH)`: "assente" in pratica diventa "vuota". Il pulsante sparisce e la conferma rifiuta. Test: Task 1 `test_rifiuto_cartella_vuota`, Task 2 `test_rimozione_rifiutata_con_cartella_vuota`, Task 5 `test_cartella_vuota_nasconde_il_pulsante_e_rifiuta_la_conferma`.
3. **Scheda cambiata fra elenco e conferma** (foto sostituita, file ripristinato dal backup). Non va toccata. Test: Task 2 `test_valore_cambiato_ignorato`, `test_chiave_non_piu_mancante_ignorata`.
4. **Chiavi inventate nel form** (`utenti|password_hash|…`, frammenti SQL). Ignorate, nessun SQL costruito dal form. Test: Task 2 `test_chiave_inventata_ignorata`.
5. **SMTP giù la notte dell'errore.** La notifica non va segnata come inviata, altrimenti il problema non verrà mai segnalato; la notte dopo si ritenta. Test: Task 4 `test_invio_fallito_ritenta_la_notte_dopo`.

---

### Task 1: Elenco dei riferimenti mancanti e protezione dal volume non montato

**Files:**
- Create: `allegati_mancanti.py`
- Modify: `manutenzione_lib/stato.py:116-150` (`_sezione_uploads`: `mancanti` dal nuovo modulo), `manutenzione_lib/diagnosi.py:197-215` (`controllo_uploads`: solo il testo del rimedio)
- Test: `tests/test_allegati_mancanti.py` (nuovo)

**Interfaces:**
- Consumes: `struttura_service.COLONNE_ALLEGATI` (triple `(tabella, colonna, dove)`).
- Produces (in `allegati_mancanti.py`):
  - `EFFETTI: dict[str, str]` — tabella → `'cancella'` | `'svuota'` | `'segna'` (valori in Global Constraints).
  - `SOGLIA_QUOTA = 0.5`, `MINIMO_PER_QUOTA = 5`.
  - `@dataclass(frozen=True) class RiferimentoMancante`: `tabella: str, colonna: str, riga_id: int, struttura_id: int | None, struttura_nome: str | None, scheda: str, percorso: str`; proprietà `chiave -> str` = `f"{tabella}|{colonna}|{riga_id}|{percorso}"`, `effetto -> str` = `EFFETTI[tabella]`.
  - `trova_mancanti(conn: sqlite3.Connection, uploads_path: str) -> list[RiferimentoMancante]` ordinato per `(struttura_nome or '', tabella, riga_id)`.
  - `conta_riferimenti(conn) -> int` — righe con valore non NULL e non `''` su tutte le colonne di `COLONNE_ALLEGATI`.
  - `motivo_rifiuto(uploads_path: str, n_mancanti: int, n_riferimenti: int) -> str | None`.

- [ ] **Step 1: Write the failing tests** in `tests/test_allegati_mancanti.py`

Fixture `conn` come in `tests/test_manutenzione.py:16-28` (sqlite3 grezzo sul DB della fixture `app`). Helper `_scenario(conn, uploads)`: struttura "Alfa" con `logo_path`, una divisione, un apparecchio, e **una riga per ogni tabella di `COLONNE_ALLEGATI`** con percorso `strutture/<sid>/<tabella>/mancante.pdf` (file non creato); più 11 apparecchi con `foto_path = 'strutture/<sid>/foto/presente_<n>.jpg'` e i file creati (così 8 mancanti su 19 riferimenti restano sotto la soglia del 50 % anche nei test di rimozione di Task 2). Ritorna un dict di id.

```python
def test_le_tabelle_di_effetto_coprono_colonne_allegati():
    from struttura_service import COLONNE_ALLEGATI
    assert set(allegati_mancanti.EFFETTI) == {t for t, _c, _d in COLONNE_ALLEGATI}

def test_trova_i_riferimenti_mancanti_con_struttura_e_scheda(conn, tmp_path):
    ids = _scenario(conn, uploads)
    mancanti = allegati_mancanti.trova_mancanti(conn, str(uploads))
    assert {(m.tabella, m.colonna) for m in mancanti} == {(t, c) for t, c, _ in COLONNE_ALLEGATI}
    assert all(m.struttura_nome == 'Alfa' for m in mancanti)
    assert all(m.scheda for m in mancanti)          # descrizione leggibile, mai vuota

def test_file_presente_non_e_mancante(conn, tmp_path):
    assert not any('presente_' in m.percorso for m in mancanti)

def test_maiuscole_confrontate_come_sono(conn, tmp_path, monkeypatch):
    # riferimento 'strutture/<sid>/foto/Foto.JPG'; os.path.exists finto case-sensitive
    # che conosce solo il percorso con le maiuscole -> non e' mancante
    monkeypatch.setattr(allegati_mancanti.os.path, 'exists', lambda p: p.endswith('Foto.JPG'))
    assert not any(m.percorso.endswith('Foto.JPG') for m in allegati_mancanti.trova_mancanti(conn, str(uploads)))

def test_valori_vuoti_e_null_ignorati(conn, tmp_path):
    # in aggiunta allo scenario: un import_history con filepath '' e un apparecchio con foto_path NULL
    assert all(m.percorso for m in mancanti)
    assert len(mancanti) == len(COLONNE_ALLEGATI)

def test_conta_riferimenti(conn, tmp_path):
    assert allegati_mancanti.conta_riferimenti(conn) == len(COLONNE_ALLEGATI) + 11

def test_rifiuto_cartella_assente(tmp_path):
    assert 'non esiste' in allegati_mancanti.motivo_rifiuto(str(tmp_path / 'manca'), 1, 10)

def test_rifiuto_cartella_vuota(tmp_path):
    (tmp_path / 'u' / 'strutture').mkdir(parents=True)          # solo cartelle, nessun file
    assert 'vuota' in allegati_mancanti.motivo_rifiuto(str(tmp_path / 'u'), 1, 10)

def test_rifiuto_quota_anomala(tmp_path):                         # cartella con un file
    assert 'volume' in allegati_mancanti.motivo_rifiuto(str(u), 6, 10)

def test_nessun_rifiuto_sotto_soglia(tmp_path):
    assert allegati_mancanti.motivo_rifiuto(str(u), 5, 10) is None
    assert allegati_mancanti.motivo_rifiuto(str(u), 2, 3) is None   # pochi su pochi: ammesso

def test_la_fotografia_usa_lo_stesso_elenco(conn, tmp_path):
    from manutenzione_lib import stato
    foto = stato.raccogli(conn, {'uploads_path': str(uploads)}, str(tmp_path))
    assert foto['uploads']['mancanti'] == sorted(m.percorso for m in allegati_mancanti.trova_mancanti(conn, str(uploads)))
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_allegati_mancanti.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'allegati_mancanti'`.

- [ ] **Step 3: Implement `allegati_mancanti.py`**

- Per ogni `(tabella, colonna, _dove)` di `COLONNE_ALLEGATI` una query fissa in un dict privato `_SCHEDE[tabella]` (chiavi = stesse tabelle, coperto dal test sopra tramite `EFFETTI`; aggiungere un `assert set(_SCHEDE) == set(EFFETTI)` a livello di modulo) che restituisce `id, struttura_id, scheda, valore`: struttura risalita come nel `_dove` (via `apparecchi` per documenti/manutenzioni/verifiche, via `impianti` per i figli di impianti, `id` per `strutture`), `LEFT JOIN strutture` per il nome. Scheda: `Apparecchio <marca> <modello> matr. <matricola>`, `Documento "<filename>" di …`, `Manutenzione <tipo> del <data_intervento> di …`, `Verifica del <data_verifica> di …`, `Import "<filename>"`, `Impianto <nome>: documento/intervento del …`, `Logo della struttura`.
- Esistenza: `os.path.exists(os.path.join(uploads_path, valore.replace('/', os.sep)))` **senza** `.lower()` (Review Focus 1); un valore assoluto resta assoluto per `os.path.join`.
- `motivo_rifiuto`: cartella non è una directory → messaggio con "non esiste"; nessun file in `os.walk` e `n_riferimenti > 0` → messaggio con "vuota"; `n_mancanti > MINIMO_PER_QUOTA and n_mancanti / n_riferimenti > SOGLIA_QUOTA` → messaggio con la percentuale. Tutti e tre finiscono con: "Il volume degli allegati potrebbe non essere montato: controllalo prima di rimuovere qualunque riferimento." Docstring che rimanda a `pulisci_uploads._verifica_insieme_plausibile`/al rifiuto di `--elimina` come stesso principio.
- `stato._sezione_uploads`: `sezione['mancanti'] = sorted(m.percorso for m in allegati_mancanti.trova_mancanti(conn, percorso))`, dentro lo stesso `try` (su schema vecchio l'eccezione resta gestita come oggi).
- `diagnosi.controllo_uploads`: rimedio dei mancanti → `"Ripristina un backup, oppure Amministrazione > Stato del sistema > Rimuovi riferimenti"`. Gravità invariata (`avviso`).

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_allegati_mancanti.py tests/test_manutenzione.py tests/test_pulisci_uploads.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add allegati_mancanti.py manutenzione_lib/stato.py manutenzione_lib/diagnosi.py tests/test_allegati_mancanti.py
git commit -m "feat(allegati): elenco dei riferimenti mancanti e protezione dal volume non montato

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 2: Rimozione dei riferimenti mostrati

**Files:**
- Modify: `allegati_mancanti.py`
- Test: `tests/test_allegati_mancanti.py`

**Interfaces:**
- Consumes: Task 1 (`trova_mancanti`, `conta_riferimenti`, `motivo_rifiuto`, `RiferimentoMancante.chiave/effetto`).
- Produces:
  - `class RimozioneRifiutata(Exception)` — `str(e)` è il messaggio di `motivo_rifiuto`.
  - `@dataclass class EsitoRimozione`: `rimossi: list[RiferimentoMancante]`, `ignorate: int` (chiavi inviate che non corrispondono a un mancante attuale).
  - `rimuovi_riferimenti(conn, uploads_path: str, chiavi_mostrate: Iterable[str]) -> EsitoRimozione` — **non fa commit**: chi chiama la avvolge in `models.transazione()` (Task 5) o fa `conn.commit()` (test).

- [ ] **Step 1: Write the failing tests**

```python
def test_rimozione_effetti_per_tipo(conn, tmp_path):
    ids = _scenario(conn, uploads)
    tutte = [m.chiave for m in allegati_mancanti.trova_mancanti(conn, str(uploads))]
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(uploads), tutte); conn.commit()
    assert len(esito.rimossi) == len(COLONNE_ALLEGATI) and esito.ignorate == 0
    assert conn.execute('SELECT COUNT(*) FROM documenti').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM impianti_documenti').fetchone()[0] == 0
    assert conn.execute('SELECT foto_path FROM apparecchi WHERE id=?', (ids['apparecchio'],)).fetchone()[0] is None
    for tab, col in [('manutenzioni', 'verbale_path'), ('verifiche', 'documento_path'),
                     ('impianti_interventi', 'verbale_path'), ('strutture', 'logo_path')]:
        assert conn.execute(f'SELECT {col} FROM {tab}').fetchone()[0] is None   # la scheda resta
    assert conn.execute('SELECT filepath FROM import_history').fetchone()[0] == ''
    assert allegati_mancanti.trova_mancanti(conn, str(uploads)) == []
    # le foto presenti non sono state toccate
    assert conn.execute("SELECT COUNT(*) FROM apparecchi WHERE foto_path LIKE '%presente_%'").fetchone()[0] == 11

def test_rimozione_solo_le_chiavi_mostrate(conn, tmp_path):
    # inviata solo la chiave di manutenzioni -> verifiche.documento_path resta valorizzato
    assert esito.rimossi[0].tabella == 'manutenzioni'
    assert conn.execute('SELECT documento_path FROM verifiche').fetchone()[0] is not None

def test_chiave_non_piu_mancante_ignorata(conn, tmp_path):
    # chiave raccolta, poi il file viene creato -> ignorate == 1, colonna invariata

def test_valore_cambiato_ignorato(conn, tmp_path):
    # chiave raccolta, poi foto_path aggiornato a un altro percorso mancante -> ignorate == 1, nuovo valore intatto

def test_chiave_inventata_ignorata(conn, tmp_path):
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(uploads),
        ['utenti|password_hash|1|x', "apparecchi|foto_path|1 OR 1=1|x", 'spazzatura'])
    assert esito.rimossi == [] and esito.ignorate == 3
    assert conn.execute('SELECT COUNT(*) FROM utenti WHERE password_hash IS NULL').fetchone()[0] == 0

def test_rimozione_rifiutata_con_cartella_vuota(conn, tmp_path):
    # uploads con sole cartelle: pytest.raises(RimozioneRifiutata); nessuna riga cambiata

def test_rimozione_non_fa_commit(conn, tmp_path):
    allegati_mancanti.rimuovi_riferimenti(conn, str(uploads), tutte); conn.rollback()
    assert len(allegati_mancanti.trova_mancanti(conn, str(uploads))) == len(COLONNE_ALLEGATI)
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_allegati_mancanti.py -q -k "rimozione or chiave"`
Expected: FAIL, `AttributeError: module 'allegati_mancanti' has no attribute 'rimuovi_riferimenti'`.

- [ ] **Step 3: Implement `rimuovi_riferimenti`**

Ricalcola `trova_mancanti`; `motivo_rifiuto(uploads_path, len(mancanti), conta_riferimenti(conn))` non `None` → `raise RimozioneRifiutata(motivo)` prima di qualunque scrittura. Indice `{m.chiave: m}`; per ogni chiave inviata presente nell'indice applica l'effetto con tabella/colonna presi dal `RiferimentoMancante` (cioè da `COLONNE_ALLEGATI`, mai dalla stringa inviata), sempre con `WHERE id = ? AND <colonna> = ?` (valore identico): `DELETE` per `cancella`, `SET <colonna> = NULL` per `svuota`, `SET <colonna> = ''` per `segna`. Chiavi duplicate contate una volta. Le altre chiavi → `ignorate`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_allegati_mancanti.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add allegati_mancanti.py tests/test_allegati_mancanti.py
git commit -m "feat(allegati): rimozione dei soli riferimenti mostrati e ancora mancanti

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 3: Esito della diagnosi su file e regole di notifica

**Files:**
- Create: `stato_sistema.py`
- Test: `tests/test_stato_sistema.py` (nuovo)

**Interfaces:**
- Consumes: `manutenzione_lib.stato.raccogli(conn, config, radice) -> dict`, `manutenzione_lib.diagnosi.esegui(conn, config, fotografia) -> list[Esito]` (`Esito.gravita/titolo/dettaglio/rimedio`), `percorsi.radice()`.
- Produces (in `stato_sistema.py`, senza Flask):
  - `NOME_FILE = 'stato_sistema.json'`, `ORA_NOTTURNA = 2`.
  - `percorso_stato(db_path: str) -> str` — `os.path.join(os.path.dirname(db_path), NOME_FILE)` (dentro `data/`, quindi nel volume `custode-stato` nel container).
  - `esegui_diagnosi(db_path: str, config: dict, *, uploads_path: str, backups_path: str, origine: str = 'manuale') -> dict` — ritorna `{'eseguita_il': 'YYYY-MM-DD HH:MM:SS', 'origine': 'manuale'|'notturna', 'esiti': [ {gravita, titolo, dettaglio, rimedio} ], 'errori': int, 'avvisi': int}`.
  - `leggi_stato(percorso: str) -> dict` — chiavi `ultima` (esito), `notturna_del` (`'YYYY-MM-DD'`), `notifica` (`{'impronta': str|None, 'inviata_il': str}`); `{}` se il file manca o non è JSON valido.
  - `salva_esito(percorso: str, esito: dict) -> None` — aggiorna `ultima`; se `esito['origine'] == 'notturna'` anche `notturna_del`; conserva `notifica`.
  - `segna_notifica(percorso: str, impronta: str | None) -> None`.
  - `impronta_errori(esito: dict) -> str | None` — sha256 delle coppie `(titolo, dettaglio)` dei soli errori, ordinate; `None` se nessun errore.
  - `da_notificare(stato: dict, esito: dict) -> bool`.
  - `notturna_dovuta(stato: dict, adesso: datetime) -> bool`.
  - `componi_mail(esito: dict) -> tuple[str, str]` (oggetto, testo).
  - `destinatari(conn, single_struttura: bool) -> list[str]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_esito_salvato_e_riletto(tmp_path):
    p = str(tmp_path / 'stato_sistema.json')
    stato_sistema.salva_esito(p, _esito(errori=[('A', 'x')], origine='notturna', il='2026-12-03 02:05:00'))
    s = stato_sistema.leggi_stato(p)
    assert s['ultima']['errori'] == 1 and s['notturna_del'] == '2026-12-03'

def test_esito_manuale_non_sposta_la_notturna(tmp_path):
    # salva notturna del 03, poi manuale del 04 -> notturna_del resta '2026-12-03', ultima e' la manuale

def test_stato_illeggibile_vale_vuoto(tmp_path):
    (tmp_path / 'stato_sistema.json').write_text('{non json', encoding='utf-8')
    assert stato_sistema.leggi_stato(str(tmp_path / 'stato_sistema.json')) == {}

def test_salvataggio_conserva_la_notifica(tmp_path):
    stato_sistema.segna_notifica(p, 'abc'); stato_sistema.salva_esito(p, _esito())
    assert stato_sistema.leggi_stato(p)['notifica']['impronta'] == 'abc'

def test_impronta_ignora_gli_avvisi():
    a = _esito(errori=[('A', 'x')], avvisi=[('W', '1')]); b = _esito(errori=[('A', 'x')], avvisi=[('W', '2')])
    assert stato_sistema.impronta_errori(a) == stato_sistema.impronta_errori(b)
    assert stato_sistema.impronta_errori(_esito(avvisi=[('W', '1')])) is None

def test_impronta_cambia_se_cambia_il_dettaglio():
    assert stato_sistema.impronta_errori(_esito(errori=[('A', 'Alfa')])) != stato_sistema.impronta_errori(_esito(errori=[('A', 'Alfa, Beta')]))

def test_da_notificare_solo_con_errori_nuovi():
    e = _esito(errori=[('A', 'x')])
    assert stato_sistema.da_notificare({}, e)
    assert not stato_sistema.da_notificare({'notifica': {'impronta': stato_sistema.impronta_errori(e)}}, e)
    assert not stato_sistema.da_notificare({}, _esito(avvisi=[('W', '1')]))

def test_notturna_dovuta():
    assert not stato_sistema.notturna_dovuta({}, datetime(2026, 12, 3, 1, 59))
    assert stato_sistema.notturna_dovuta({}, datetime(2026, 12, 3, 2, 0))
    assert not stato_sistema.notturna_dovuta({'notturna_del': '2026-12-03'}, datetime(2026, 12, 3, 23, 0))
    assert stato_sistema.notturna_dovuta({'notturna_del': '2026-12-03'}, datetime(2026, 12, 4, 9, 0))

def test_componi_mail_elenca_errori_e_rimedi():
    oggetto, testo = stato_sistema.componi_mail(_esito(errori=[('Struttura senza amministratore attivo', 'Alfa')], avvisi=[('W', '1')]))
    assert '1 errore' in oggetto
    assert 'Struttura senza amministratore attivo' in testo and 'Alfa' in testo and '/admin/stato-sistema' in testo

def test_destinatari_superadmin_attivi(conn):      # fixture conn come Task 1
    # superadmin attivo, superadmin attivo=0, superadmin con eliminato_il, admin di struttura
    assert stato_sistema.destinatari(conn, False) == ['super@x.it']

def test_destinatari_single_ricadono_sugli_admin(conn):
    # nessun superadmin, un admin attivo
    assert stato_sistema.destinatari(conn, True) == ['admin@alfa.it']
    assert stato_sistema.destinatari(conn, False) == []

def test_esegui_diagnosi_su_database_assente_non_crea_il_file(tmp_path):
    db = tmp_path / 'data' / 'manca.sqlite'
    esito = stato_sistema.esegui_diagnosi(str(db), {}, uploads_path=str(tmp_path), backups_path=str(tmp_path))
    assert esito['errori'] == 1 and esito['esiti'][0]['titolo'] == 'Database non apribile'
    assert not db.exists()

def test_esegui_diagnosi_riporta_struttura_senza_admin(app, tmp_path):
    # struttura 'Alfa' senza admin + superadmin, sul DB della fixture app
    esito = stato_sistema.esegui_diagnosi(app.config['DATABASE_PATH'], app.config['APP_CONFIG'],
        uploads_path=app.config['UPLOADS_PATH'], backups_path=app.config['BACKUPS_PATH'])
    assert any(e['titolo'] == 'Struttura senza amministratore attivo' and e['gravita'] == 'errore' for e in esito['esiti'])
```

`_esito(errori=(), avvisi=(), origine='manuale', il='2026-12-03 10:00:00')` è un helper del file di test che costruisce il dict nella forma di `esegui_diagnosi`.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_stato_sistema.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'stato_sistema'`.

- [ ] **Step 3: Implement `stato_sistema.py`**

- `esegui_diagnosi`: apre con `sqlite3.connect(f'file:{db_path}?mode=rw', uri=True)` (mai creare un database vuoto, stesso motivo di `pulisci_uploads.main`); su `sqlite3.Error` ritorna un esito con un solo errore `Database non apribile` (dettaglio = messaggio, rimedio `python manutenzione.py diagnosi`). Config passata a `raccogli`/`esegui` = `dict(config, uploads_path=uploads_path, backups_path=backups_path)`, radice `percorsi.radice()`. Chiude sempre la connessione.
- Scrittura: un `threading.Lock` di modulo attorno a lettura-modifica-scrittura; scrittura atomica su `percorso + '.tmp'` poi `os.replace`; `os.makedirs(dirname, exist_ok=True)`.
- `notturna_dovuta`: `adesso.hour >= ORA_NOTTURNA and stato.get('notturna_del') != adesso.date().isoformat()` (un'app spenta alle 2 recupera all'avvio, come `_check_backup`).
- `componi_mail`: oggetto `f"[MedInventory] Diagnosi notturna: {n} errore/i"` (singolare/plurale: "1 errore", "2 errori"); testo con data, per ogni errore titolo / dettaglio / rimedio, numero di avvisi, rinvio a "Amministrazione > Stato del sistema (/admin/stato-sistema)". Nessun segreto (la fotografia non ne contiene, vedi docstring di `stato.py`).
- `destinatari`: `ruolo = 'superadmin' AND attivo = 1 AND eliminato_il IS NULL`, ordinati per email; se vuoto e `single_struttura`, stessa query con `ruolo = 'admin'`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_stato_sistema.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add stato_sistema.py tests/test_stato_sistema.py
git commit -m "feat(diagnosi): esito su file e regole di notifica senza ripetizioni

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 4: Diagnosi notturna nello scheduler

**Files:**
- Modify: `scheduler.py:44-87` (nuova voce in `self._tasks`), nuovo metodo `_diagnosi_notturna` dopo `_check_backup` (~riga 541); docstring del modulo (righe 1-7)
- Test: `tests/test_diagnosi_notturna.py` (nuovo)

**Interfaces:**
- Consumes: Task 3 (`percorso_stato`, `leggi_stato`, `notturna_dovuta`, `esegui_diagnosi(..., origine='notturna')`, `salva_esito`, `impronta_errori`, `da_notificare`, `segna_notifica`, `componi_mail`, `destinatari`); `scheduler.invia` (già importato a livello di modulo, `scheduler.py:20`) e `self._config_smtp()`.
- Produces: task `{'name': 'diagnosi_notturna', 'func': self._diagnosi_notturna, 'interval': 3600, 'last_run': 0}`.

- [ ] **Step 1: Write the failing tests**

Pattern di `tests/test_impianti.py:1015-1080`: `monkeypatch.setattr(scheduler_module, 'datetime', <classe con now() fisso>)`, `monkeypatch.setattr(scheduler_module, 'invia', finto)` che registra `(destinatario, msg)` e ritorna `True`; `app.config['APP_CONFIG']` con `smtp_host='smtp.x.it'`, `smtp_user='m@x.it'`. Scenario: struttura "Alfa" senza admin, superadmin `super@x.it`, un file in uploads.

```python
def test_lo_scheduler_registra_la_diagnosi_notturna(app):
    s = BackgroundScheduler(app); s.start()
    try: assert 'diagnosi_notturna' in [t['name'] for t in s._tasks]
    finally: s.stop()

def test_errori_mandano_una_mail_ai_superadmin(app, monkeypatch):      # ore 03:00
    s._diagnosi_notturna()
    assert [d for d, _m in inviati] == ['super@x.it']
    assert 'Struttura senza amministratore attivo' in inviati[0][1].as_string()
    assert stato_sistema.leggi_stato(p)['ultima']['origine'] == 'notturna'

def test_stesso_errore_non_rimanda_la_mail(app, monkeypatch):
    # notte del 3, poi notte del 4 con lo stesso problema
    assert len(inviati) == 1

def test_errore_diverso_rimanda_la_mail(app, monkeypatch):
    # notte del 4: aggiunta struttura "Beta" senza admin -> dettaglio diverso
    assert len(inviati) == 2

def test_errore_risolto_e_poi_ricomparso_rimanda_la_mail(app, monkeypatch):
    # notte 3 errore (mail), notte 4 admin creato (nessuna mail, impronta azzerata),
    # notte 5 admin disattivato (stesso errore della notte 3) -> 2 mail
    assert len(inviati) == 2

def test_solo_avvisi_nessuna_mail(app, monkeypatch):
    # ogni struttura ha un admin, un utente disattivato (avviso)
    assert inviati == [] and stato_sistema.leggi_stato(p)['ultima']['avvisi'] >= 1

def test_invio_fallito_ritenta_la_notte_dopo(app, monkeypatch):
    # notte 3: invia -> False; notte 4: invia -> True
    assert len(tentativi) == 2 and stato_sistema.leggi_stato(p)['notifica']['impronta'] is not None

def test_prima_delle_due_non_gira(app, monkeypatch):                   # ore 01:30
    s._diagnosi_notturna()
    assert not os.path.exists(p) and inviati == []

def test_una_sola_volta_per_notte(app, monkeypatch):
    # due chiamate alle 03:00 e 04:00 dello stesso giorno; esegui_diagnosi contata con monkeypatch
    assert chiamate == 1

def test_senza_smtp_non_segna_la_notifica(app, monkeypatch):
    # smtp_host vuoto -> nessun invio, 'notifica' assente
```

`p = stato_sistema.percorso_stato(app.config['DATABASE_PATH'])`.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_diagnosi_notturna.py -q`
Expected: FAIL, `AttributeError: 'BackgroundScheduler' object has no attribute '_diagnosi_notturna'`.

- [ ] **Step 3: Implement `_diagnosi_notturna(self) -> None`**

Sequenza: `leggi_stato` → se `not notturna_dovuta(stato, datetime.now())` return → `esegui_diagnosi(DATABASE_PATH, APP_CONFIG, uploads_path=UPLOADS_PATH, backups_path=BACKUPS_PATH, origine='notturna')` → `salva_esito` → log INFO con conteggi. Se `impronta_errori` è `None`: se c'era un'impronta notificata `segna_notifica(p, None)`; return. Se `not da_notificare(leggi_stato(p), esito)` return. SMTP non configurato → `logger.warning`, return (niente `segna_notifica`). `destinatari` su una connessione sqlite3 grezza al DB (chiusa subito); lista vuota → `logger.error`, return. Un `MIMEText(testo, 'plain', 'utf-8')` **nuovo per indirizzo** con `Subject` (stesso motivo documentato in `_send_impianti_alerts`); `segna_notifica(p, impronta)` se almeno un invio è partito, `logger.error` per gli indirizzi falliti. Aggiornare il docstring del modulo con la riga "Diagnosi notturna (dalle 02:00, una volta per notte)".

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_diagnosi_notturna.py tests/test_avvio.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scheduler.py tests/test_diagnosi_notturna.py
git commit -m "feat(scheduler): diagnosi notturna con mail ai superadmin solo su errori nuovi

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 5: Pagina "Stato del sistema", riepilogo e conferma

**Files:**
- Modify: `admin.py` (sezione nuova dopo `uso_ia`, ~riga 1622), `templates/base.html:361-366` (voce di menu dopo "Uso IA", stessa condizione), `app.py:830-867` (`uploaded_file`: file mancante → messaggio), `templates/import/storico.html:39` (indicazione file non disponibile)
- Create: `templates/admin/stato_sistema.html`, `templates/admin/riferimenti_riepilogo.html`
- Test: `tests/test_stato_sistema_routes.py` (nuovo)

**Interfaces:**
- Consumes: Task 1-2 (`trova_mancanti`, `conta_riferimenti`, `motivo_rifiuto`, `rimuovi_riferimenti`, `RimozioneRifiutata`, `EsitoRimozione`, `RiferimentoMancante.chiave/effetto`), Task 3 (`percorso_stato`, `leggi_stato`, `esegui_diagnosi`, `salva_esito`), `models.transazione()`, `models.log_attivita`.
- Produces (tutte `@operazione_globale_required`):
  - `GET /admin/stato-sistema` → `admin.stato_sistema`
  - `POST /admin/stato-sistema/esegui` → `admin.stato_sistema_esegui`
  - `POST /admin/stato-sistema/riferimenti/riepilogo` → `admin.riferimenti_riepilogo` (campo form ripetuto `chiave`)
  - `POST /admin/stato-sistema/riferimenti/rimuovi` → `admin.riferimenti_rimuovi` (campo form ripetuto `chiave`)

- [ ] **Step 1: Write the failing tests**

Scenario (pattern di `tests/test_uso_ia_vista.py:22-53`): strutture "Alfa" e "Beta" con admin, `super@x.it` superadmin, `admin@alfa.it` admin; in Alfa 12 apparecchi con foto presente in uploads e 2 con foto mancante (`strutture/<a>/foto/manca1.jpg`, `manca2.jpg`), 1 `import_history` con filepath mancante. Helper del file: `_foto_mancanti_in_db(scenario)` = numero di apparecchi con `foto_path LIKE '%manca%'`; `_chiavi(scenario)` = chiavi di `trova_mancanti` sul DB dello scenario (calcolate in `app.app_context()` con `get_db()`).

```python
def test_superadmin_vede_la_pagina(client, scenario):
    entra(client, 'super@x.it'); r = client.get('/admin/stato-sistema')
    assert r.status_code == 200 and 'Nessuna diagnosi ancora eseguita'.encode() in r.data
    assert b'manca1.jpg' in r.data and b'Alfa' in r.data and b'Rimuovi riferimenti' in r.data

@pytest.mark.parametrize('metodo,url', [('get', '/admin/stato-sistema'), ('post', '/admin/stato-sistema/esegui'),
    ('post', '/admin/stato-sistema/riferimenti/riepilogo'), ('post', '/admin/stato-sistema/riferimenti/rimuovi')])
def test_admin_di_struttura_respinto(client, scenario, metodo, url):
    entra(client, 'admin@alfa.it')
    r = getattr(client, metodo)(url, data={'chiave': _chiavi(scenario)})
    assert r.status_code == 302
    assert _foto_mancanti_in_db(scenario) == 2        # nulla rimosso

def test_esegui_ora_salva_e_mostra_l_esito(client, scenario):
    entra(client, 'super@x.it'); client.post('/admin/stato-sistema/esegui')
    r = client.get('/admin/stato-sistema')
    assert b'Allegati mancanti sul disco' in r.data and b'manuale' in r.data
    # riga in log_attivita con azione 'diagnosi', struttura_id NULL

def test_riepilogo_mostra_solo_le_chiavi_inviate_ancora_mancanti(client, scenario):
    # inviata la chiave di manca1 e una chiave inventata
    assert b'manca1.jpg' in r.data and b'manca2.jpg' not in r.data
    assert b'Conferma rimozione' in r.data and 'campo svuotato'.encode() in r.data

def test_conferma_rimuove_e_registra_nel_log(client, scenario):
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi', data={'chiave': [chiave_manca1]}, follow_redirects=True)
    assert 'Rimossi 1 riferimenti'.encode() in r.data
    assert _foto_mancanti_in_db(scenario) == 1
    log = query log_attivita WHERE azione='rimozione_riferimenti_mancanti'
    assert log['struttura_id'] is None and 'manca1.jpg' in log['dettagli']

def test_cartella_vuota_nasconde_il_pulsante_e_rifiuta_la_conferma(client, scenario):
    # svuotare uploads (rimuovere i file, lasciare le cartelle)
    assert b'Rimuovi riferimenti' not in client.get('/admin/stato-sistema').data
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi', data={'chiave': [chiave_manca1]}, follow_redirects=True)
    assert 'volume'.encode() in r.data and _foto_mancanti_in_db(scenario) == 2

def test_get_sulla_rimozione_non_rimuove(client, scenario):
    assert client.get('/admin/stato-sistema/riferimenti/rimuovi').status_code == 405

def test_conferma_senza_chiavi(client, scenario):
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi', data={}, follow_redirects=True)
    assert 'Nessun riferimento selezionato'.encode() in r.data

def test_admin_single_struttura_accede(app, client, scenario):
    app.config['APP_CONFIG']['single_struttura'] = True
    entra(client, 'admin@alfa.it'); assert client.get('/admin/stato-sistema').status_code == 200

def test_file_mancante_in_uploads_mostra_messaggio(client, scenario):
    entra(client, 'super@x.it')
    r = client.get(f"/uploads/strutture/{scenario['a']}/foto/manca1.jpg")
    assert r.status_code == 404 and 'non è più disponibile'.encode() in r.data

def test_file_mancante_di_altra_struttura_resta_403(client, scenario):
    entra(client, 'admin@alfa.it')
    assert client.get(f"/uploads/strutture/{scenario['b']}/foto/qualunque.jpg").status_code == 403

def test_storico_segnala_file_non_disponibile(client, scenario):
    # import_history con filepath '' in Alfa
    entra(client, 'admin@alfa.it')
    assert 'file non più disponibile'.encode() in client.get('/import/storico').data
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_stato_sistema_routes.py -q`
Expected: FAIL, 404 su `/admin/stato-sistema`.

- [ ] **Step 3: Implement routes and templates**

- `stato_sistema()`: `leggi_stato(percorso_stato(DATABASE_PATH))`; `mancanti = trova_mancanti(get_db(), UPLOADS_PATH)` (calcolo dal vivo: l'elenco mostrato è quello attuale); `motivo = motivo_rifiuto(UPLOADS_PATH, len(mancanti), conta_riferimenti(get_db()))`. Template: card "Ultima diagnosi" (data/ora, origine manuale/notturna, tabella gravità/titolo/dettaglio/rimedio, errori prima; "Nessuna diagnosi ancora eseguita" se manca) con form POST "Esegui ora"; card "Riferimenti ad allegati mancanti" con tabella Struttura / Tabella / Scheda / Percorso / Effetto. Se `motivo`: alert warning con il testo e nessun pulsante. Altrimenti un form POST verso `riferimenti_riepilogo` con un `<input type="hidden" name="chiave">` per riga e il pulsante "Rimuovi riferimenti". Effetto in chiaro: `cancella` → "riga cancellata", `svuota` → "campo svuotato, la scheda resta", `segna` → "segnato come non più disponibile".
- `stato_sistema_esegui()`: `esegui_diagnosi(..., origine='manuale')`, `salva_esito`, `log_attivita(g.user['id'], 'diagnosi', 'sistema', None, f"Diagnosi manuale: {errori} errori, {avvisi} avvisi", request.remote_addr, struttura_id=None)`, flash, redirect. Nessuna mail.
- `riferimenti_riepilogo()`: `chiavi = request.form.getlist('chiave')`; vuote → flash "Nessun riferimento selezionato." e redirect; se `motivo_rifiuto` → flash danger col messaggio e redirect; altrimenti mostra solo i `trova_mancanti` la cui `chiave` è fra quelle inviate, con il numero di chiavi scartate ("N riferimenti non sono più mancanti o sono cambiati: esclusi"), gli hidden `chiave` di **questo** elenco, pulsante "Conferma rimozione" (`btn-danger`) e "Annulla" (link alla pagina).
- `riferimenti_rimuovi()`: chiavi vuote → stesso flash; poi `with transazione() as db:` → `esito = rimuovi_riferimenti(db, UPLOADS_PATH, chiavi)`; se `esito.rimossi` → `log_attivita(g.user['id'], 'rimozione_riferimenti_mancanti', 'allegati', None, '; '.join(f"{m.tabella}.{m.colonna}#{m.riga_id} {m.percorso}" for m in esito.rimossi), request.remote_addr, struttura_id=None)` dentro lo stesso blocco. `RimozioneRifiutata` → flash danger con `str(e)`. Flash successo: `f"Rimossi {n} riferimenti."` più, se `ignorate`, `f" {ignorate} lasciati invariati perché non più mancanti o cambiati."`. Redirect a `admin.stato_sistema`.
- `base.html`: voce "Stato del sistema" (`bi-heart-pulse`) dopo "Uso IA", dentro lo stesso `{% if %}` di backup/log/uso IA, attiva su `request.endpoint` che inizia con `admin.stato_sistema` o `admin.riferimenti_`.
- `app.py uploaded_file`: helper locale `_servi(filename)` usato al posto di ognuno dei quattro `send_from_directory(uploads_path, filename)`, **dopo** i controlli di accesso (un 404 prima del 403 rivelerebbe l'esistenza di file altrui): se `not os.path.isfile(resolved)` → `render_template('errors/error.html', code=404, title='File non disponibile', message="Il file non è più disponibile sul server. Se serve, chiedi all'amministratore di ripristinarlo da un backup."), 404`.
- `storico.html`: accanto a `imp.filename`, se `imp.filepath == ''`, `<span class="badge bg-light text-muted">file non più disponibile</span>` (verificare che la query di `import_bp.storico` selezioni `filepath`; aggiungerlo se manca).

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_stato_sistema_routes.py tests/test_isolamento.py tests/test_manutenzione_globale.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add admin.py app.py templates/base.html templates/admin/stato_sistema.html templates/admin/riferimenti_riepilogo.html templates/import/storico.html tests/test_stato_sistema_routes.py
git commit -m "feat(admin): pagina Stato del sistema e rimozione confermata dei riferimenti mancanti

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

---

### Task 6: Rilascio 2.9.3

**Files:**
- Modify: `app.py:37` (`APP_VERSION = "2.9.3"`), `config.example.json` (`version` 2.9.3), `tests/test_versione_schema.py` (test di versione), `CHANGELOG.md`, `CLAUDE.md`, `AGENTS.md`, `DOCUMENTAZIONE.md`
- Test: suite completa

**Interfaces:**
- Consumes: Task 1-5.
- Produces: rilascio 2.9.3. Schema invariato: nessuna tabella nuova (l'esito sta in `data/stato_sistema.json`), quindi **niente** `SCHEMA_VERSION` nuova, niente gate in `models.apply_schema_updates()`, niente migrazione in `migrate.py`: `PRAGMA user_version` resta 291.

- [ ] **Step 1: Write the failing tests** in `tests/test_versione_schema.py`

Rinominare il test di versione lasciato dalla 2.9.2 (`test_versione_2_9_2`) in:

```python
def test_versione_2_9_3():
    import json
    with open('config.example.json', encoding='utf-8') as f:
        assert json.load(f)['version'] == '2.9.3'
    import app
    assert app.APP_VERSION == '2.9.3'

def test_2_9_3_non_cambia_lo_schema():
    from schema_ia import SCHEMA_VERSION_CORRENTE
    assert SCHEMA_VERSION_CORRENTE == 291
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest tests/test_versione_schema.py -q`
Expected: FAIL su `test_versione_2_9_3` (`'2.9.2' == '2.9.3'`).

- [ ] **Step 3: Update versions and documentation**

- `app.py:37` e `config.example.json`: 2.9.3.
- `CHANGELOG.md`: sezione `## [2.9.3] - <data>` sotto `[Non rilasciato]`, con: **Aggiunto** — pagina Stato del sistema; diagnosi notturna con mail ai superadmin solo per errori nuovi; rimozione confermata dei riferimenti mancanti con protezione dal volume non montato. **Corretto** — gli allegati mancanti erano cercati su percorsi minuscolizzati, falsi mancanti su filesystem case-sensitive (Linux/container); `/uploads` su file assente risponde con un messaggio invece del 404 generico.
- `CLAUDE.md` e `AGENTS.md` (stesso testo): versione in testa 2.9.3; tabella Services: righe `allegati_mancanti.py` (elenco mancanti da `COLONNE_ALLEGATI`, `motivo_rifiuto`, rimozione solo delle chiavi mostrate; Flask-free) e `stato_sistema.py` (esito della diagnosi in `data/stato_sistema.json`, impronta degli errori per non ripetere la mail; Flask-free); riga `scheduler.py` + "nightly diagnosis"; riga `admin.py` + "system status"; nel paragrafo Maintenance tool una frase: la rimozione dei riferimenti mancanti non è mai automatica, solo pagina + conferma, e nessuno strumento CLI o task la chiama.
- `DOCUMENTAZIONE.md`: sottosezione "Stato del sistema" nel capitolo 8 (Pannello amministrazione), dopo "Backup": cosa mostra, quando arriva la mail, come funziona la rimozione e perché può essere rifiutata (volume non montato); piè di pagina `*Documentazione MedInventory v2.9.3*` (riga ~1540).

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -q` (circa 11 minuti)
Expected: tutto verde, nessun errore.

- [ ] **Step 5: Commit**

```bash
git add app.py config.example.json tests/test_versione_schema.py CHANGELOG.md CLAUDE.md AGENTS.md DOCUMENTAZIONE.md
git commit -m "chore(release): 2.9.3

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

Deploy non incluso: chiederlo all'utente. Dopo il deploy, prima di usare "Rimuovi riferimenti" sulla VM, riaprire la pagina: con il confronto senza `.lower()` il numero dei 48 mancanti può scendere.
