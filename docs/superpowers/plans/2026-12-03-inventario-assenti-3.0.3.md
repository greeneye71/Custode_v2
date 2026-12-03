# 3.0.3 Apparecchi non presenti nell'inventario — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dopo un import di inventario, segnalare gli apparecchi attivi della divisione che l'inventario non contiene, senza scrivere nulla sulle schede.

**Architecture:** Un modulo Flask-free `inventario_assenti.py` calcola la segnalazione da una connessione `sqlite3`. L'import da mail la calcola a fine messaggio (unione degli inventari della stessa divisione) e la mette nelle `VoceFile`, che i due riepiloghi mail stampano. L'import manuale la mostra nell'anteprima e, dopo l'esecuzione, rimanda lì se c'è qualcosa da vedere.

**Tech Stack:** Python 3, Flask 3, SQLite, Jinja2, pytest.

**Spec:** `docs/superpowers/specs/2026-12-03-inventario-assenti-3.0.3-design.md`

## Global Constraints

- Nessuna scrittura su `apparecchi`, nessuna modifica di schema; versione schema resta 300.
- La segnalazione non è un'anomalia bloccante: `anomalie_bloccanti()` non cambia.
- Solo apparecchi della divisione di destinazione dell'import (`import_history.divisione_id`), stato diverso da `dismesso`.
- Normalizzazione matricola: maiuscole, senza spazi, trattini, punti e barre.
- Quasi uguale: distanza di modifica 1 tra matricole normalizzate, entrambe di lunghezza ≥ 5.
- Avviso "divisione sbagliata": nessun apparecchio della divisione abbinato e almeno 5 apparecchi attivi.
- Mail: al massimo 50 righe per gruppo, poi "e altri N".
- Testi, nomi, commenti in italiano. Nessuna dipendenza nuova.

## Review Focus

- Inventario confermato da solo: gli apparecchi appena inseriti da quell'import non devono comparire tra i "non trovati" (test in Task 1).
- Due inventari della stessa divisione nello stesso messaggio: una sola segnalazione calcolata sull'unione (test in Task 2).
- Import senza divisione (struttura da assegnare, inventario senza divisione): nessuna segnalazione, nessun errore (test in Task 1 e 2).
- Matricola NULL o vuota sulla riga dell'inventario o sulla scheda: mai un'eccezione (test in Task 1).
- Utente che apre l'anteprima di un import di verifica: nessuna sezione (test in Task 3).

---

### Task 1: modulo `inventario_assenti.py`

**Files:**
- Create: `inventario_assenti.py`
- Test: `tests/test_inventario_assenti.py`

**Interfaces:**
- Produces:
  - `normalizza_matricola(valore: str | None) -> str`
  - `quasi_uguali(a: str, b: str) -> bool` (argomenti già normalizzati)
  - `@dataclass(frozen=True) Apparecchio(id: int, marca: str, modello: str, matricola: str, ubicazione: str)`
  - `@dataclass(frozen=True) QuasiUguale(apparecchio: Apparecchio, matricola_inventario: str)`
  - `@dataclass Assenti(non_trovati: list[Apparecchio], senza_matricola: list[Apparecchio], quasi_uguali: list[QuasiUguale], divisione_sbagliata: bool)` con proprietà `vuota -> bool` (tutti e tre gli elenchi vuoti e nessun avviso)
  - `calcola(conn: sqlite3.Connection, divisione_id: int | None, import_ids: list[int]) -> Assenti | None` — `None` se `divisione_id` è None o `import_ids` è vuota
  - `righe_testo(assenti: Assenti, limite: int = 50) -> list[str]` — righe per la mail, già indentate di due spazi, link relativo `/apparecchi/<id>`

Regole di `calcola`:
- attivi = `apparecchi` con `divisione_id = ?` e `stato != 'dismesso'`;
- abbinati = id in `import_preview.apparecchio_match_id` delle righe di `import_ids` ∪ apparecchi con `import_id IN import_ids` (inseriti da quegli import);
- matricole dell'inventario per il confronto "quasi uguale" = `dati_estratti['matricola']` delle righe senza `apparecchio_match_id` (JSON non valido = riga ignorata);
- attivo non abbinato con matricola normalizzata vuota ⇒ `senza_matricola`; con matricola quasi uguale a una matricola dell'inventario ⇒ `quasi_uguali` (prima corrispondenza); altrimenti `non_trovati`;
- `divisione_sbagliata` = nessun attivo abbinato e attivi ≥ 5;
- ordinamento per marca, modello, matricola; colonne lette per posizione (funziona con o senza `row_factory`).

- [ ] **Step 1: Test che falliscono** — fixture con struttura, divisione D1 (6 apparecchi attivi + 1 dismesso) e divisione D2; import con righe `import_preview`.

```python
def test_normalizza():
    assert normalizza_matricola(' ab-12.3/4 x ') == 'AB1234X'
    assert normalizza_matricola(None) == ''

def test_quasi_uguali():
    assert quasi_uguali('AB1234', 'AB1284')       # sostituzione
    assert quasi_uguali('AB1234', 'AB12345')      # inserimento
    assert not quasi_uguali('AB12', 'AB13')       # troppo corte
    assert not quasi_uguali('AB1234', 'AB1234')   # uguali: non e' un errore di lettura
    assert not quasi_uguali('AB1234', 'AB9934')

def test_non_trovati_solo_della_divisione_e_attivi(db):
    # righe abbinate a 4 apparecchi di D1; D1 ne ha 6 attivi + 1 dismesso; D2 ne ha 2
    a = calcola(db.conn, db.d1, [db.import_id])
    assert {x.id for x in a.non_trovati} == {db.app5, db.app6}
    assert a.senza_matricola == [] and not a.divisione_sbagliata

def test_inseriti_dall_import_non_sono_assenti(db):
    # apparecchio con import_id = import corrente, non in apparecchio_match_id
    ...
    assert nuovo not in {x.id for x in calcola(db.conn, db.d1, [db.import_id]).non_trovati}

def test_senza_matricola_separati(db): ...
def test_quasi_uguale_tolto_dai_non_trovati(db):
    # scheda 'AB-1234', riga non abbinata con matricola 'AB1284'
    a = calcola(...)
    assert a.quasi_uguali[0].matricola_inventario == 'AB1284'
    assert all(x.matricola != 'AB-1234' for x in a.non_trovati)

def test_divisione_sbagliata(db):  # nessuna riga abbinata, 6 attivi
    assert calcola(db.conn, db.d1, [import_senza_abbinati]).divisione_sbagliata

def test_divisione_none_o_nessun_import(db):
    assert calcola(db.conn, None, [db.import_id]) is None
    assert calcola(db.conn, db.d1, []) is None

def test_matricole_null_e_json_rotto_non_sollevano(db): ...

def test_righe_testo_limite():
    # 53 non trovati, limite 50 -> 50 righe + "e altri 3"
    righe = righe_testo(assenti_53, limite=50)
    assert righe[-1].strip() == 'e altri 3'
    assert any('/apparecchi/' in r for r in righe)
```

- [ ] **Step 2:** `python -m pytest tests/test_inventario_assenti.py -q` → FAIL (modulo assente).
- [ ] **Step 3:** Implementare il modulo (distanza di modifica limitata a 1, senza librerie).
- [ ] **Step 4:** stesso comando → PASS.
- [ ] **Step 5:** commit `feat(import): calcolo degli apparecchi assenti dall'inventario` e push.

### Task 2: import da mail e riepiloghi

**Files:**
- Modify: `riepilogo_import_email.py` (`VoceFile`, `componi_riepilogo`, `componi_conferma_mittente`)
- Modify: `import_email.py` (`_elabora_allegati`)
- Test: `tests/test_riepilogo_import_email.py`, `tests/test_import_email_messaggio.py`

**Interfaces:**
- Consumes: `inventario_assenti.calcola`, `righe_testo`, `Assenti.vuota`.
- Produces: `VoceFile.assenti: Assenti | None = None`.

Regole:
- In `_elabora_allegati`, dopo il ciclo degli import: per le voci con `tipo == 'inventario'`, `import_id` non None ed esito in (`importato`, `da_confermare`), leggere `divisione_id` dal record; raggruppare per `divisione_id` non NULL; una connessione `sqlite3` su `ctx.db_path`; `calcola` sull'unione degli `import_id` del gruppo; risultato non vuoto ⇒ sulla **prima** voce del gruppo. Un errore nel calcolo si registra nel log e non ferma il messaggio.
- `componi_riepilogo`: dopo le anomalie della voce, se `v.assenti` non è None, intestazione "  Apparecchi della divisione non presenti nell'inventario (da verificare, nessuno è stato dismesso):" seguita da `righe_testo(v.assenti)`.
- `componi_conferma_mittente`: sotto la riga del file, la stessa sezione (stesso testo).
- `righe_testo` ordina i gruppi: avviso divisione sbagliata, non trovati, quasi uguali ("matricola AB-1234 in anagrafica, AB1284 nel file: possibile errore di lettura"), senza matricola.

- [ ] **Step 1: Test che falliscono**

```python
# test_riepilogo_import_email.py
def test_riepilogo_mostra_assenti(): ...   # VoceFile con assenti -> corpo contiene intestazione, matricola e '/apparecchi/<id>'
def test_conferma_mittente_mostra_assenti(): ...
def test_senza_assenti_nessuna_sezione(): ...

# test_import_email_messaggio.py
def test_inventario_segnala_apparecchi_assenti(app, amb, ia, invii):
    # divisione con apparecchi gia' presenti, inventario CSV che ne contiene solo una parte
    # -> riepilogo superadmin e conferma mittente elencano le matricole mancanti; nessun apparecchio dismesso
def test_due_inventari_stessa_divisione_una_segnalazione(app, amb, ia, invii):
    # due CSV complementari della stessa divisione -> nessun "non trovato", sezione assente
def test_inventario_da_assegnare_senza_segnalazione(app, amb, ia, invii): ...
```

- [ ] **Step 2:** `python -m pytest tests/test_riepilogo_import_email.py tests/test_import_email_messaggio.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** stesso comando → PASS; poi `python -m pytest tests/ -q -k "import or riepilogo or annulla"` → PASS.
- [ ] **Step 5:** commit `feat(email): apparecchi assenti dall'inventario nei riepiloghi` e push.

### Task 3: import manuale

**Files:**
- Modify: `import_bp.py` (`preview`, `esegui`)
- Create: `templates/import/_assenti.html`
- Modify: `templates/import/preview.html` (include del partial)
- Test: `tests/test_inventario_assenti_web.py`

Regole:
- `preview`: solo per `tipo_import == 'inventario'` con `divisione_id` non NULL, `assenti = calcola(get_db(), rec['divisione_id'], [id])`; passato al template (None altrimenti).
- Partial: card con `id="assenti"`, titolo "Apparecchi della divisione non presenti nell'inventario", sottotitolo "Nessuno viene dismesso: controlla e dismetti a mano dalla scheda.", tre elenchi con link `url_for('apparecchi.dettaglio', id=...)`, avviso divisione sbagliata in `alert-warning`. Testi con autoescape.
- `esegui`: per `inventario`, se la segnalazione dopo l'esecuzione non è vuota, flash `"N apparecchi della divisione non sono nell'inventario: controlla l'elenco."` (warning) e redirect a `url_for('import.preview', id=id, _anchor='assenti')`; altrimenti comportamento attuale.

- [ ] **Step 1: Test che falliscono**

```python
def test_anteprima_inventario_mostra_assenti(client, ...):  # sezione con matricola e link /apparecchi/<id>
def test_anteprima_verifica_senza_sezione(client, ...):
def test_esegui_inventario_con_assenti_torna_all_anteprima(client, ...):
    # 302 verso /import/<id>/preview#assenti; nessun apparecchio cambia stato
def test_esegui_inventario_completo_va_alla_lista(client, ...):
def test_matricola_con_html_escapata(client, ...):
```

- [ ] **Step 2:** `python -m pytest tests/test_inventario_assenti_web.py -q` → FAIL.
- [ ] **Step 3:** Implementare.
- [ ] **Step 4:** stesso comando → PASS.
- [ ] **Step 5:** commit `feat(import): apparecchi assenti nell'anteprima dell'inventario` e push.

### Task 4: documentazione e rilascio 3.0.3

**Files:**
- Modify: `CLAUDE.md`, `AGENTS.md` (versione riga 7; riga nella tabella Services per `inventario_assenti.py`), `DOCUMENTAZIONE.md` (paragrafo nell'import inventario + piè di pagina), `CHANGELOG.md` (`## [3.0.3] - 2026-12-03`, Aggiunto), `app.py`, `config.example.json`, `tests/test_impianti.py`, `tests/test_versione_schema.py` (attese `'3.0.3'`).

- [ ] **Step 1:** Aggiornare versione e documenti (stesse posizioni del rilascio 3.0.2).
- [ ] **Step 2:** Suite completa `python -m pytest tests/ -q` → tutto verde.
- [ ] **Step 3:** commit `chore(release): 3.0.3` e push.
