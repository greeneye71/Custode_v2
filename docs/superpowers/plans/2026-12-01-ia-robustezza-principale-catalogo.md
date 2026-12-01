# IA robustezza, provider principale, catalogo modelli — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** rendere robuste le chiamate IA (retry, timeout, testo sicuro, troncamento, parametri per modello), registrare ogni uso del provider principale con un interruttore per struttura, e rendere persistente e comoda la scelta del modello con un catalogo e una mappa di capacità.

**Architecture:** `ai_service.py` converge su un'unica `_chiama_ia()` in `httpx` che restituisce `RispostaIA` (testo + uso); un accumulatore `UsoIA` attraversa l'analisi e alla fine `models.registra_uso_principale()` scrive una riga in `uso_ia_principale` se `ai_chiavi` dice che la chiave effettiva è di sistema. Il catalogo modelli vive nella config globale (solo cloud), la mappa `capacita_modello()` alimenta badge e il blocco dei PDF scansionati.

**Tech Stack:** Flask 3, SQLite (`PRAGMA user_version`), httpx, pypdf, fpdf2 (solo test), HTMX + Bootstrap 5, pytest.

**Spec:** docs/superpowers/specs/2026-12-01-ia-robustezza-principale-catalogo-design.md

## Global Constraints

- Versione 2.9.1 in `config.example.json`; `PRAGMA user_version` 291.
- Nessuna dipendenza o SDK nuovo: solo `httpx` per tutte le chiamate ai provider.
- `esempifile/` mai nel repository né nei test (né letto, né copiato, né citato nelle fixture).
- Le politiche (`ai_local_url_allowlist`, quote import, `ia_principale_consentita`) si leggono solo dalla config globale o da colonne scritte dal superadmin, mai da `strutture_config`.
- Il registro d'uso non blocca mai l'import né l'email: scrittura in try/except con log.
- SQL sempre parametrizzato con `?`.
- Ogni form POST nuovo ha `{{ csrf_token() }}`.
- `log_attivita()` per le azioni significative (interruttore, aggiornamento catalogo).
- Testi dell'interfaccia in italiano.
- Isolamento tenant: ogni query nuova su import/uso è filtrata per `struttura_id` del chiamante salvo superadmin.

## Review Focus

1. **Chiave di struttura con provider globale (e viceversa)** — `usa_principale` deve seguire chi paga, non l'origine del provider. Test: Task 3 `test_usa_principale_segue_la_chiave`.
2. **Retry su timeout con `e.response is None`** — oggi un `AttributeError` maschera l'errore. Test: Task 1 `test_retry_timeout_senza_response`.
3. **Troncamento silenzioso** — `max_tokens`/`length`/`MAX_TOKENS` devono diventare errore leggibile, non JSON rotto. Test: Task 1 `test_troncamento_solleva_risposta_troncata` e Task 2 `test_import_troncato_messaggio_leggibile`.
4. **Registro che fallisce (DB bloccato, token None)** non deve far fallire l'import. Test: Task 4 `test_registro_che_fallisce_non_blocca_import`.
5. **Admin di struttura che scrive config di sistema** via "Aggiorna elenco" o interruttore. Test: Task 7 `test_refresh_struttura_non_scrive_catalogo` e Task 3 `test_admin_struttura_non_cambia_interruttore`.

---

### Task 1: Nucleo di chiamata `_chiama_ia`

**Files:**
- Modify: `ai_service.py` (sezione chiamate provider, ~righe 60-330: `_call_anthropic`, `_call_anthropic_with_pdf`, `_gemini_post`, `_call_gemini*`, `_call_openai*`, `_call_local*`)
- Test: `tests/test_ai_chiamata.py` (nuovo)

**Interfaces:**
- Consumes: dict `cfg_ia` di `_get_ai_config()` (provider, chiavi, `local_base_url`, `local_url_allowlist`).
- Produces: `RispostaIA`, `RispostaTroncata(ValueError)`, `UsoIA`, `_chiama_ia(...)`, `_attendi(secondi)`, `_parametri_openai()`, `_thinking_gemini()`.

- [ ] **Step 1: test che falliscono** (httpx finto via `monkeypatch.setattr(ai_service.httpx, 'post', finto)`; `monkeypatch.setattr(ai_service, '_attendi', lambda s: attese.append(s))`)

```python
def test_anthropic_concatena_blocchi_text():
    # content: [{"type":"thinking",...},{"type":"text","text":"ab"},{"type":"text","text":"c"}]
    r = _chiama_ia(cfg_anthropic, 'sys', 'u', modello='claude-sonnet-5-5', max_tokens=100)
    assert r.testo == 'abc' and r.token_input == 10 and r.token_output == 5 and not r.troncata

def test_openai_content_none_da_testo_vuoto():   # choices[0].message.content = None
    assert _chiama_ia(cfg_openai, 's', 'u', modello='gpt-4.1', max_tokens=10).testo == ''

def test_anthropic_content_vuoto():               # "content": []
    assert _chiama_ia(cfg_anthropic, 's', 'u', modello='claude-haiku-5-5', max_tokens=10).testo == ''

def test_troncamento_solleva_risposta_troncata():
    # anthropic stop_reason "max_tokens"; openai finish_reason "length"; gemini finishReason "MAX_TOKENS"
    for cfg, risposta in CASI_TRONCATI:
        with pytest.raises(RispostaTroncata, match='troncata'):
            _chiama_ia(cfg, 's', 'u', modello=..., max_tokens=10)

def test_retry_su_429_e_503_poi_ok():            # 429, 503, 200
    assert r.testo == 'ok' and attese == [2, 6]

def test_retry_timeout_senza_response():         # httpx.ReadTimeout x4
    with pytest.raises(httpx.ReadTimeout):
        _chiama_ia(...)
    assert attese == [2, 6, 15]

def test_400_non_ritenta():                      # 400 -> nessuna attesa, errore propagato
    assert attese == []

def test_parametri_openai_reasoning():
    assert _parametri_openai('gpt-5-mini', 500) == {'max_completion_tokens': 500}
    assert _parametri_openai('o3', 500) == {'max_completion_tokens': 500}
    assert _parametri_openai('gpt-4.1', 500) == {'max_tokens': 500, 'temperature': 0.1}

def test_thinking_gemini_solo_dove_accettato():
    assert _thinking_gemini('gemini-2.0-flash') is None
    assert _thinking_gemini('gemini-2.5-flash') == {'thinkingBudget': 0}
    assert _thinking_gemini('gemini-2.5-pro') is None   # pro non accetta budget 0

def test_nessun_header_beta_pdf():
    # cattura gli header della POST anthropic con pdf_path
    assert 'anthropic-beta' not in headers

def test_timeout_pdf_120():
    assert kwargs_post['timeout'] == 120

def test_uso_somma_e_none():
    u = UsoIA(); u.aggiungi(RispostaIA('a', 10, 5, 'end_turn', False)); u.aggiungi(RispostaIA('b', None, None, None, False))
    assert (u.token_input, u.token_output, u.chiamate) == (10, 5, 2)
    assert UsoIA().token_input is None
```

- [ ] **Step 2:** `python -m pytest tests/test_ai_chiamata.py -q` → falliscono (`ImportError: RispostaIA`).
- [ ] **Step 3:** implementa in `ai_service.py`:
  - `@dataclass RispostaIA(testo: str, token_input: int|None, token_output: int|None, motivo_stop: str|None, troncata: bool)`; `class RispostaTroncata(ValueError)`; `class UsoIA` con `aggiungi(r)`, `token_input`, `token_output` (None finché nessuna risposta li riporta), `chiamate`.
  - `_RITARDI_RETRY = (2, 6, 15)`, `_TIMEOUT_TESTO = 60`, `_TIMEOUT_PDF = 120`, `_attendi(secondi)` = `time.sleep`.
  - `_chiama_ia(cfg_ia, sistema, testo_utente, *, modello, max_tokens, pdf_path=None, timeout=None) -> RispostaIA`: smista per `cfg_ia['provider']` a `_richiesta_<provider>()` che costruisce `(url, headers, json)`, e a `_estrai_<provider>(json) -> RispostaIA`. Anthropic passa a POST diretto su `https://api.anthropic.com/v1/messages` (`x-api-key`, `anthropic-version: 2023-06-01`, PDF come blocco `document` base64, nessun `anthropic-beta`). Locali: validazione URL esistente (`sicurezza_url`) invariata.
  - Retry: ritenta su `httpx.TimeoutException`, `httpx.TransportError`, status 429 o ≥500; legge lo status con `getattr(e, 'response', None)` e non assume `response`. Log `warning` a ogni tentativo; dopo l'ultimo ritardo rilancia l'eccezione originale.
  - Se `troncata`: `logger.warning(...)` e `raise RispostaTroncata(f"Risposta del modello {modello} troncata: aumentare il limite o ridurre il documento")`.
  - Le vecchie `_call_*` diventano involucri sottili su `_chiama_ia` (restituiscono `.testo`) solo finché Task 2 non sposta i chiamanti; poi si rimuovono in Task 2.
- [ ] **Step 4:** `python -m pytest tests/test_ai_chiamata.py tests/test_ssrf_ai_locale.py -q`
- [ ] **Step 5:**
```bash
git add ai_service.py tests/test_ai_chiamata.py
git commit -m "feat(ia): chiamata unica con retry, timeout, testo sicuro e troncamento

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 2: Pipeline PDF/testo, config una volta per analisi, default aggiornati

**Files:**
- Modify: `ai_service.py` (`extract_from_pdf` ~720, `analyze_*`/`parse_*`/`classify_*` ~400-700, `_call_ai*` routing, `*_MODELS` liste), `ai_chiavi.py:48-57` (`DEFAULT_AI`), `import_bp.py` (`analizza` ~203-310, `_run_import_async` ~350-410, `_run_inventario` ~413, `_run_verbali` ~460, `_run_verifiche` ~545), `email_monitor.py` (~90-99, ~247-290), `tests/conftest.py` (fixture)
- Test: `tests/test_ai_pipeline.py` (nuovo)

**Interfaces:**
- Consumes: `_chiama_ia`, `UsoIA`, `RispostaTroncata` (Task 1).
- Produces: firme `analyze_*(…, cfg_ia, *, uso=None)`, `parse_*(…, cfg_ia, *, uso=None)`, `classify_*(…, cfg_ia, *, uso=None)`; `extract_from_pdf(path) -> str` che propaga; `TestoTroppoLungo`; fixture `pdf_verifiche_sintetico`.

- [ ] **Step 1: test che falliscono**

```python
# conftest.py: fixture pdf_verifiche_sintetico(tmp_path) con fpdf2, 3 pagine; ogni pagina:
# "VERIFICA DI SICUREZZA ELETTRICA CEI EN 62353", "Cod: INV-000{n}",
# "Fabbricante: ACME Medical  Modello: Pulsar {n}  Sn: SN-TEST-{n}", righe "✔ Esame a vista", "□ Non conforme".
# Font DejaVu non disponibile: usare "[x]" / "[ ]" se fpdf2 core font rifiuta ✔/□ e scriverlo nel docstring.

def test_fixture_sintetica(pdf_verifiche_sintetico):
    assert get_pdf_page_count(pdf_verifiche_sintetico) == 3
    assert 'Cod: INV-0002' in extract_text_from_pdf_page(pdf_verifiche_sintetico, 1)

def test_extract_from_pdf_propaga(tmp_path):
    rotto = tmp_path / 'r.pdf'; rotto.write_bytes(b'%PDF-1.4 rotto')
    with pytest.raises(Exception):
        extract_from_pdf(str(rotto))

def test_testo_lungo_non_troncato_in_silenzio(monkeypatch, caplog):
    # analyze_verifiche_with_ai con testo da 40000 caratteri e provider locale
    with pytest.raises(TestoTroppoLungo):
        analyze_verifiche_with_ai('x' * 40000, cfg_locale)
    assert 'troppo lungo' in caplog.text

def test_config_risolta_una_volta(monkeypatch, app, pdf_verifiche_sintetico):
    # conta le chiamate a ai_service.get_ai_config durante _run_verifiche su 3 pagine
    assert chiamate_get_ai_config == 1

def test_uso_accumulato_su_pagine():
    # 3 pagine + 1 classificazione, ogni risposta finta 100/20 token
    assert (uso.token_input, uso.token_output, uso.chiamate) == (400, 80, 4)

def test_import_troncato_messaggio_leggibile(app, monkeypatch):
    # caso A, PDF multipagina: _chiama_ia finto solleva RispostaTroncata su ogni pagina
    #   -> ogni elemento dell'anteprima ha '_errore' che contiene 'troncata'
    # caso B, documento intero (Excel): RispostaTroncata sull'unica chiamata
    riga = db.execute('SELECT stato, errori_dettaglio FROM import_history WHERE id=?', (iid,)).fetchone()
    assert riga['stato'] == 'failed' and 'troncata' in riga['errori_dettaglio']

def test_default_aggiornati():
    assert DEFAULT_AI['ai_import_model'] == 'claude-sonnet-5-5'
    assert DEFAULT_AI['ai_email_model'] == 'claude-haiku-5-5'
```

- [ ] **Step 2:** `python -m pytest tests/test_ai_pipeline.py -q` → falliscono.
- [ ] **Step 3:**
  - `extract_from_pdf(path) -> str` in `ai_service.py`: niente `except: return ''`; logga e rilancia. Chiamanti (`import_bp`, `email_monitor`) distinguono eccezione (import `failed` con messaggio "PDF illeggibile: …") da testo vuoto (scansionato).
  - Via `[:15000]`: costante `_MAX_CARATTERI_TESTO = 15000`; oltre, `logger.warning('Testo troppo lungo …')` e `raise TestoTroppoLungo`. I chiamanti in `_run_*` e `email_monitor` lo catturano e passano alla via PDF/pagina singola esistente (`analyze_*_from_pdf_document` o split pagine).
  - Tutte le funzioni `analyze_*`, `parse_*`, `classify_*` prendono `cfg_ia` al posto di `api_key, config, struttura_id`, e `uso: UsoIA|None`; chiamano `_chiama_ia` e fanno `uso.aggiungi(r)`. Restano invariati i ritorni `(items, response_text)`. Rimuovere `_call_ai`, `_call_ai_with_pdf` e i vecchi `_call_*`.
  - `import_bp.analizza()` risolve `cfg_ia = get_ai_config(config, _struttura_id)` una volta e lo passa in `coda_import.avvia(... args=(…, cfg_ia, …))` al posto di `api_key`; `_run_*` non chiamano più `get_ai_config`. `email_monitor.check_emails_for_division` risolve una volta per giro di casella.
  - `RispostaTroncata` in `_run_*`: per pagina diventa `_errore` leggibile; per documento intero `stato='failed'` con il messaggio.
  - Default: `DEFAULT_AI` e i default dei parametri `model=` → `claude-sonnet-5-5` (import) e `claude-haiku-5-5` (email); `ANTHROPIC_MODELS` = `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `claude-fable-5-2` (**verificare con la skill `claude-api` prima del commit**); `GEMINI_MODELS`/`OPENAI_MODELS` aggiornati dalle API di elenco con una chiave reale se disponibile, altrimenti lasciare gli attuali e annotarlo nel report.
- [ ] **Step 4:** `python -m pytest tests/test_ai_pipeline.py tests/test_ai_chiamata.py tests/test_import_isolamento.py tests/test_coda_import.py tests/test_config_ai_unificata.py -q`
- [ ] **Step 5:**
```bash
git add ai_service.py ai_chiavi.py import_bp.py email_monitor.py tests/conftest.py tests/test_ai_pipeline.py
git commit -m "feat(ia): config una volta per analisi, niente troncamento silenzioso, errori PDF propagati

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 3: `usa_principale` e interruttore `ia_principale_consentita`

**Files:**
- Modify: `ai_chiavi.py` (nuova `risolvi_con_origine`, `usa_principale`), `ai_service.py` (`_get_ai_config` ~30, `check_ai_configured` ~380), `models.py` (`apply_schema_updates` ~481: colonna), `schema.sql` (`strutture`), `strutture_bp.py` (`modifica` ~284), `templates/strutture/modifica.html` (o form equivalente), `email_monitor.py` ~90-99
- Test: `tests/test_ia_principale.py` (nuovo)

**Scelta di archiviazione:** colonna `strutture.ia_principale_consentita INTEGER NOT NULL DEFAULT 1`, non riga in `strutture_config`. Motivo: `strutture_config` è scrivibile dall'admin di struttura tramite `/strutture/<id>/config`; una colonna sulla tabella che solo il superadmin modifica (`modifica`) rende la politica non allargabile per costruzione e il default 1 preserva il comportamento attuale senza migrare righe.

**Interfaces:**
- Consumes: `CHIAVI_AI`, `valore_globale` (ai_chiavi).
- Produces: `risolvi_con_origine(chiave, valore_struttura, config) -> (valore, origine)` con `origine in {'struttura','globale','legacy','default'}`; `usa_principale(valori_struttura: dict, config) -> bool`; `cfg_ia['usa_principale']`, `cfg_ia['principale_consentita']`; `models.ia_principale_consentita(struttura_id) -> bool`.

- [ ] **Step 1: test che falliscono**

```python
def test_usa_principale_segue_la_chiave():
    g = {'default_ai_provider': 'anthropic', 'default_anthropic_api_key': 'sk-sys'}
    assert usa_principale({}, g) is True
    assert usa_principale({'ai_provider': 'anthropic', 'anthropic_api_key': 'sk-str'}, g) is False
    # provider della struttura, chiave globale -> principale
    assert usa_principale({'ai_provider': 'gemini'}, {**g, 'default_gemini_api_key': 'g-sys'}) is True
    # provider globale, chiave della struttura -> non principale
    assert usa_principale({'anthropic_api_key': 'sk-str'}, g) is False
    # chiave legacy
    assert usa_principale({}, {'ai_provider': 'anthropic', 'anthropic_api_key': 'sk-old'}) is True

def test_usa_principale_locale_segue_base_url():
    g = {'default_ai_provider': 'ollama', 'default_ai_local_base_url': 'http://10.0.0.5:11434'}
    assert usa_principale({}, g) is True
    assert usa_principale({'ai_local_base_url': 'http://10.0.0.9:11434'}, g) is False

def test_interruttore_spento_blocca(app):
    # struttura senza config propria, chiave globale presente, colonna = 0
    ok, msg = check_ai_configured(config, struttura_id)
    assert ok is False and msg == 'IA non configurata per questa struttura'

def test_interruttore_spento_con_chiave_propria_passa(app):
    assert check_ai_configured(config, sid_con_chiave)[0] is True

def test_email_rispetta_interruttore(app, monkeypatch):
    # check_emails_for_division con struttura spenta: nessuna chiamata a classify/parse
    assert chiamate_ia == []

def test_email_funziona_con_gemini(app, monkeypatch):
    # provider gemini con sola gemini_api_key: prima veniva saltato perche' mancava api_key anthropic
    assert chiamate_ia != []

def test_admin_struttura_non_cambia_interruttore(client_admin_struttura):
    r = client.post(f'/strutture/{sid}/config', data={'ia_principale_consentita': '0', ...})
    assert db_valore_colonna(sid) == 1
    r = client.post(f'/strutture/{sid}/modifica', data={...})
    assert r.status_code in (302, 403) and db_valore_colonna(sid) == 1

def test_superadmin_spegne_interruttore(client_superadmin):
    client.post(f'/strutture/{sid}/modifica', data={..., 'ia_principale_consentita': ''})  # checkbox non spuntata
    assert db_valore_colonna(sid) == 0
    assert ultima_attivita()['azione'] == 'modifica_struttura'  # dettaglio cita l'interruttore
```

- [ ] **Step 2:** `python -m pytest tests/test_ia_principale.py -q` → falliscono.
- [ ] **Step 3:**
  - `ai_chiavi.risolvi_con_origine()`: stesso ordine di `risolvi`, restituisce anche da dove. `usa_principale(valori_struttura, config)`: risolve `ai_provider`; per `anthropic/gemini/openai` guarda l'origine della chiave del provider (`anthropic_api_key`…); per `ollama/lmstudio/openai_compatible` l'origine di `ai_local_base_url`; vero se origine in `{'globale','legacy','default'}`. Docstring del modulo: aggiungere il paragrafo su "principale = chi paga" e sul perché l'interruttore non sta in `CHIAVI_AI`.
  - `_get_ai_config` aggiunge `usa_principale` e `principale_consentita` (da `models.ia_principale_consentita`, sempre 1 senza struttura).
  - `check_ai_configured`: se `usa_principale and not principale_consentita` → `(False, 'IA non configurata per questa struttura')`, prima degli altri controlli. In `_run_import_async`, ricontrollo all'avvio del thread (interruttore spento mentre l'analisi era in coda → `failed` con lo stesso messaggio).
  - `email_monitor` ~90-99: sostituire il test su `ai_cfg['api_key']` con `ok, msg = check_ai_configured(app_config, struttura_id)`; se non ok, `logger.info(msg)` e return.
  - Schema: `ALTER TABLE strutture ADD COLUMN ia_principale_consentita INTEGER NOT NULL DEFAULT 1` in `apply_schema_updates` (idempotente via `PRAGMA table_info`) e in `schema.sql`.
  - `strutture_bp.modifica` (già superadmin-only: verificarlo e, se serve, aggiungere `@superadmin_required` senza cambiare il resto): checkbox "Consenti l'uso del provider IA principale" con aiuto "Spento: senza chiave propria la struttura non analizza documenti, né da import né da email". Salva solo se cambiato; `log_attivita('modifica_struttura', …, dettaglio='IA principale: consentita/non consentita')`.
- [ ] **Step 4:** `python -m pytest tests/test_ia_principale.py tests/test_config_ai_unificata.py tests/test_strutture_routes.py -q`
- [ ] **Step 5:**
```bash
git add ai_chiavi.py ai_service.py models.py schema.sql strutture_bp.py templates/strutture/ email_monitor.py tests/test_ia_principale.py
git commit -m "feat(ia): provider principale per chi paga e interruttore per struttura

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 4: Tabella `uso_ia_principale`, `user_version` 291, scrittura del registro

**Files:**
- Create: `schema_ia.py` (Flask-free: DDL `uso_ia_principale` + indici, `SCHEMA_VERSION_IA = 291`, `SCHEMA_VERSION_CORRENTE = max(SCHEMA_VERSION_IMPIANTI, SCHEMA_VERSION_IA)`)
- Modify: `models.py` (`apply_schema_updates` ~481, blocco versione ~906-936; nuova `registra_uso_principale`), `schema.sql`, `migrate.py:1227` (nuova `Migration('v2.9.1', 291, …)`), `backup_service.py:13,172-178` (confronto con `SCHEMA_VERSION_CORRENTE`), `import_bp.py` (`_run_*` fine analisi), `email_monitor.py` (fine analisi allegato), `tests/test_impianti.py:70-96,1188`, `tests/test_manutenzione_globale.py:310`
- Test: `tests/test_uso_ia_registro.py` (nuovo)

**Interfaces:**
- Consumes: `UsoIA` (Task 1), `cfg_ia['usa_principale']` (Task 3).
- Produces: tabella `uso_ia_principale` (colonne come da spec), `registra_uso_principale(struttura_id, divisione_id, utente_id, import_id, origine, provider, modello, pagine, uso) -> None`, `SCHEMA_VERSION_CORRENTE`.

- [ ] **Step 1: test che falliscono**

```python
def test_user_version_291(app):
    assert db.execute('PRAGMA user_version').fetchone()[0] == 291 == SCHEMA_VERSION_CORRENTE

def test_tabella_e_colonne(app):
    cols = {r[1] for r in db.execute('PRAGMA table_info(uso_ia_principale)')}
    assert cols == {'id','struttura_id','divisione_id','utente_id','import_id','origine','provider',
                    'modello','pagine','token_input','token_output','creato_il'}

def test_riga_con_pagine_e_token(app, pdf_verifiche_sintetico, monkeypatch):
    # import verifiche via principale, risposte finte 100/20 x (1 classificazione + 3 pagine)
    r = db.execute('SELECT * FROM uso_ia_principale').fetchall()
    assert len(r) == 1 and r[0]['pagine'] == 3 and r[0]['token_input'] == 400 and r[0]['token_output'] == 80
    assert r[0]['origine'] == 'import' and r[0]['modello'] == cfg['model_import'] and r[0]['import_id'] == iid

def test_excel_una_pagina(...):            assert riga['pagine'] == 1
def test_chiave_propria_nessuna_riga(...): assert conta_righe() == 0
def test_email_riga_senza_divisione_utente(...):
    assert (riga['origine'], riga['divisione_id'], riga['utente_id']) == ('email', None, None)
def test_token_none_restano_null(...):     assert riga['token_input'] is None

def test_registro_che_fallisce_non_blocca_import(app, monkeypatch, caplog):
    monkeypatch.setattr(models, '_inserisci_uso', lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('database is locked')))
    # import completo
    assert stato_import(iid) == 'preview' and 'registro uso IA' in caplog.text

def test_backup_291_accettato(...):        # backup_service accetta 291, rifiuta 292
def test_migrate_porta_a_291(...):         # migrate.py su DB 271 -> 291 con tabella
```

Aggiornare: `test_user_version_dichiara_la_2_7_1` → asserisce `>= SCHEMA_VERSION_IMPIANTI` e `== SCHEMA_VERSION_CORRENTE`; `:1188` resta `SCHEMA_VERSION_IMPIANTI == 271`; `test_manutenzione_globale.py:310` usa `SCHEMA_VERSION_CORRENTE + 10`.

- [ ] **Step 2:** `python -m pytest tests/test_uso_ia_registro.py -q` → falliscono.
- [ ] **Step 3:**
  - `schema_ia.py`: `crea_tabelle_ia(db)` con `CREATE TABLE IF NOT EXISTS uso_ia_principale (… struttura_id INTEGER NOT NULL REFERENCES strutture(id) ON DELETE CASCADE, divisione_id … ON DELETE SET NULL, utente_id … ON DELETE SET NULL, import_id … REFERENCES import_history(id) ON DELETE SET NULL, origine TEXT NOT NULL CHECK(origine IN ('import','email')), …, creato_il TEXT NOT NULL DEFAULT (datetime('now','localtime')))`, indice `(struttura_id, creato_il)`; `tabelle_ia_presenti(db)`.
  - `models.apply_schema_updates`: chiama `crea_tabelle_ia`; il blocco versione alza a 291 solo se `tabelle_impianti_presenti and tabelle_ia_presenti` (mai verso il basso).
  - `registra_uso_principale(...)`: `try: _inserisci_uso(...) except Exception: logger.exception('registro uso IA non scritto …')`; mai rilancia. Usa una connessione propria (thread di import), commit proprio.
  - Chiamata in `_run_inventario/_run_verbali/_run_verifiche` dopo l'analisi (anche se alcune pagine falliscono; non se l'analisi non è partita) quando `cfg_ia['usa_principale']`; `pagine` = pagine PDF o 1. In `email_monitor` per ogni allegato analizzato con `origine='email'`.
  - `struttura_service` (cancellazione struttura): verificare che il CASCADE basti o aggiungere `uso_ia_principale` alle tabelle ripulite; idem `importa_installazione.py` da escludere (dato del deployment sorgente) — aggiungere al commento "Not imported".
- [ ] **Step 4:** `python -m pytest tests/test_uso_ia_registro.py tests/test_impianti.py tests/test_manutenzione_globale.py tests/test_migrazioni.py tests/test_versione_schema.py tests/test_schema_impianti_sync.py -q`
- [ ] **Step 5:**
```bash
git add schema_ia.py models.py schema.sql migrate.py backup_service.py import_bp.py email_monitor.py struttura_service.py tests/
git commit -m "feat(ia): registro uso del provider principale, schema 291

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 5: Vista `/admin/uso-ia`

**Files:**
- Modify: `admin.py` (nuova route vicino a `log_attivita_view` ~1444), `templates/base.html` (menu, accanto a "Registro attività"), `models.py` o `admin.py` (`formatta_token`, filtro Jinja)
- Create: `templates/admin/uso_ia.html`, `templates/partials/uso_ia_tabella.html`
- Test: `tests/test_uso_ia_vista.py` (nuovo)

**Interfaces:**
- Consumes: tabella `uso_ia_principale` (Task 4).
- Produces: route `admin.uso_ia` `GET /admin/uso-ia?struttura_id=&mese=YYYY-MM&pagina=`; `formatta_token(n) -> str`.

- [ ] **Step 1: test che falliscono**

```python
def test_formatta_token():
    assert [formatta_token(x) for x in (None, 0, 999, 12345, 1_250_000)] == ['—', '0', '999', '12k', '1.2M']

def test_superadmin_vede_tutte(client_superadmin):   # 2 strutture, 3 righe
    r = client.get('/admin/uso-ia'); assert r.status_code == 200 and b'12k / 3k' in r.data

def test_filtri_struttura_mese(client_superadmin):
    r = client.get('/admin/uso-ia?struttura_id=2&mese=2026-11'); assert conta_righe_html(r) == 1

def test_totali_per_struttura(client_superadmin):   # due righe 10000+2000 input in struttura 1
    assert b'12k' in sezione_totali(r)

def test_negata_ad_admin_e_tecnico_multi(client_admin, client_tecnico):
    assert client_admin.get('/admin/uso-ia').status_code in (302, 403)
    assert client_tecnico.get('/admin/uso-ia').status_code in (302, 403)

def test_aperta_ad_admin_single_struttura(app_single, client_admin):
    assert client_admin.get('/admin/uso-ia').status_code == 200

def test_paginazione_50(client_superadmin):          # 60 righe
    assert conta_righe_html(client.get('/admin/uso-ia')) == 50
    assert conta_righe_html(client.get('/admin/uso-ia?pagina=2')) == 10

def test_partial_htmx(client_superadmin):
    assert b'<html' not in client.get('/admin/uso-ia?partial=1').data
```

- [ ] **Step 2:** `python -m pytest tests/test_uso_ia_vista.py -q` → falliscono.
- [ ] **Step 3:**
  - Decoratore: `@login_required` + controllo esplicito: consentito se `ruolo == 'superadmin'`, oppure `config['single_struttura']` e `ruolo == 'admin'`; altrimenti 403. (Non riusare `@superadmin_required` da solo: in single_struttura non c'è superadmin.) Commento che lo spiega.
  - Query parametrizzate; `mese` validato con `re.fullmatch(r'\d{4}-\d{2}')` e filtrato con `strftime('%Y-%m', u.creato_il) = ?`; JOIN `strutture`, LEFT JOIN `divisioni`, `utenti`. Ordine `creato_il DESC`, `LIMIT 50 OFFSET ?`. Totali: `GROUP BY struttura_id` con `SUM(pagine)`, `SUM(token_input)`, `SUM(token_output)`, `COUNT(*)`.
  - Template: filtri in un form GET (niente CSRF necessario), tabella data/struttura/divisione/utente/origine/modello/pagine/token `{{ ti|token }} / {{ to|token }}`; `partial` restituisce solo la tabella.
  - Menu in `base.html` vicino al registro attività, visibile con la stessa regola del decoratore.
- [ ] **Step 4:** `python -m pytest tests/test_uso_ia_vista.py -q`
- [ ] **Step 5:**
```bash
git add admin.py models.py templates/ tests/test_uso_ia_vista.py
git commit -m "feat(admin): vista uso IA principale con filtri e totali

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 6: Mappa delle capacità e blocco PDF scansionati

**Files:**
- Modify: `ai_service.py` (nuova `capacita_modello`; rimozione di `is_anthropic_provider` se resta inutilizzata), `import_bp.py` (`_run_import_async` ~370-390), `email_monitor.py` (~260 ramo `scanned_pdf`), `templates/import/anteprima*.html` (avviso)
- Test: `tests/test_capacita_modello.py` (nuovo)

**Interfaces:**
- Consumes: `cfg_ia` (Task 2).
- Produces: `capacita_modello(provider, modello) -> 'legge PDF'|'solo testo'|'non verificato'`; costanti `LEGGE_PDF`, `SOLO_TESTO`, `NON_VERIFICATO`.

- [ ] **Step 1: test che falliscono**

```python
@pytest.mark.parametrize('prov,mod,att', [
    ('anthropic', 'claude-sonnet-5-5', 'legge PDF'),
    ('gemini', 'gemini-2.5-flash', 'legge PDF'),
    ('openai', 'gpt-4o-mini', 'legge PDF'),
    ('openai', 'gpt-4.1', 'legge PDF'),
    ('openai', 'gpt-5-mini', 'legge PDF'),
    ('openai', 'gpt-3.5-turbo', 'solo testo'),
    ('ollama', 'llama3', 'solo testo'),
    ('lmstudio', 'qualsiasi', 'solo testo'),
    ('openai_compatible', 'x', 'solo testo'),
    ('openai', 'o9-nuovo', 'non verificato'),
    ('anthropic', '', 'non verificato'),
])
def test_capacita(prov, mod, att): assert capacita_modello(prov, mod) == att

def test_scansionato_solo_testo_bloccato(app, monkeypatch):   # provider ollama, PDF senza testo
    assert errori(iid) == "il modello llama3 non legge PDF scansionati: sceglierne uno 'legge PDF'"

def test_scansionato_legge_pdf_passa_gemini(app, monkeypatch):
    assert stato_import(iid) == 'preview'

def test_scansionato_non_verificato_passa_con_avviso(app, monkeypatch, caplog):
    assert stato_import(iid) == 'preview' and 'non verificato' in caplog.text
    assert 'non verificato' in avvisi_anteprima(iid)
```

- [ ] **Step 2:** `python -m pytest tests/test_capacita_modello.py -q` → falliscono.
- [ ] **Step 3:**
  - `capacita_modello`: provider locali → `solo testo`; poi prefissi per provider:
    ```python
    _CAPACITA = {
        'anthropic': [('claude-', LEGGE_PDF)],
        'gemini':    [('gemini-', LEGGE_PDF)],
        'openai':    [('gpt-4o', LEGGE_PDF), ('gpt-4.1', LEGGE_PDF), ('gpt-5', LEGGE_PDF),
                      ('gpt-3.5', SOLO_TESTO), ('gpt-4-', SOLO_TESTO)],
    }
    ```
    primo prefisso che combacia vince; nessuno → `non verificato`. Mai rimuovere modelli sulla base della mappa.
  - `import_bp._run_import_async`: al posto di `is_anthropic_provider()` sul PDF scansionato, `capacita_modello(cfg_ia['provider'], modello_analisi)`: `solo testo` → `failed` col messaggio esatto; `non verificato` → `logger.warning` + avviso salvato nell'anteprima (campo avvisi già presente in `import_preview` o, se non c'è, in `errori_dettaglio` non bloccante: verificare e scegliere il primo); `legge PDF` → prosegue. Stessa regola in `email_monitor` (solo testo → coda manuale con messaggio).
- [ ] **Step 4:** `python -m pytest tests/test_capacita_modello.py tests/test_ai_pipeline.py -q`
- [ ] **Step 5:**
```bash
git add ai_service.py import_bp.py email_monitor.py templates/ tests/test_capacita_modello.py
git commit -m "feat(ia): capacita dei modelli e PDF scansionati con Gemini e OpenAI

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 7: Catalogo modelli e pagine di configurazione

**Files:**
- Modify: `app.py:76` (`LOCAL_CONFIG_KEYS` + `catalogo_modelli_anthropic`, `catalogo_modelli_gemini`, `catalogo_modelli_openai`), `config.local.example.json` (chiavi vuote), `admin.py` (`configurazione` ~707, nuova `POST /admin/configurazione/aggiorna-modelli`), `strutture_bp.py` (fetcher ~615-680, `config` ~718, nuova `POST /strutture/<id>/config/aggiorna-modelli`), `templates/admin/configurazione.html` (`populateDefModelSelect` ~498), `templates/strutture/config.html`
- Test: `tests/test_catalogo_modelli.py` (nuovo)

**Interfaces:**
- Consumes: `_fetch_*_models` (strutture_bp), `capacita_modello` (Task 6), `save_config`.
- Produces: valore config `{'modelli': [id, …], 'aggiornato_il': 'YYYY-MM-DD'}` per provider cloud; `leggi_catalogo(config, provider) -> dict`; endpoint JSON `{'modelli': [{'id','capacita'}], 'aggiornato_il', 'salvato': bool}`.

- [ ] **Step 1: test che falliscono**

```python
def test_refresh_superadmin_salva_e_rilegge(client_superadmin, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models', lambda k: ['gemini-2.5-flash', 'gemini-2.5-pro'])
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.json['salvato'] is True
    assert load_config()['catalogo_modelli_gemini']['modelli'] == ['gemini-2.5-flash', 'gemini-2.5-pro']
    assert b'gemini-2.5-pro' in client.get('/admin/configurazione').data   # menu riempito al caricamento

def test_refresh_usa_chiave_salvata_con_campo_vuoto(client_superadmin, monkeypatch):
    # chiave globale 'g-sys' salvata, form senza chiave
    assert chiave_passata_al_fetcher == 'g-sys'

def test_refresh_struttura_non_scrive_catalogo(client_admin, monkeypatch):
    prima = load_config().get('catalogo_modelli_gemini')
    r = client.post(f'/strutture/{sid}/config/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.json['salvato'] is False and r.json['modelli']
    assert load_config().get('catalogo_modelli_gemini') == prima

def test_refresh_locale_non_salvato(client_superadmin):  # provider ollama -> nessuna chiave catalogo_*
def test_badge_capacita_in_risposta(...):
    assert {'id': 'gpt-5-mini', 'capacita': 'legge PDF'} in r.json['modelli']

def test_fetcher_filtrano_non_chat(monkeypatch):
    # risposta finta OpenAI con text-embedding-3-small, tts-1, dall-e-3, whisper-1, gpt-4.1
    assert _fetch_openai_models('k') == ['gpt-4.1']
    # gemini: embedding-001, imagen-3 fuori

def test_aiuto_chiave_configurata(client_superadmin):
    assert 'Già configurata: lascia vuoto per mantenerla' in client.get('/admin/configurazione').get_data(as_text=True)

def test_cambio_modello_senza_test(client_superadmin):
    client.post('/admin/configurazione', data={..., 'default_ai_import_model': 'gemini-2.5-pro'})
    assert load_config()['default_ai_import_model'] == 'gemini-2.5-pro'
```

- [ ] **Step 2:** `python -m pytest tests/test_catalogo_modelli.py -q` → falliscono.
- [ ] **Step 3:**
  - Endpoint superadmin in `admin.py` (`@operazione_globale_required`, è config di sistema): risolve la chiave salvata (`ai_chiavi.valore_globale`) se il campo è vuoto, chiama il fetcher, salva via `save_config` solo per provider cloud, `log_attivita('aggiorna_catalogo_modelli', dettaglio=provider)`.
  - Endpoint struttura in `strutture_bp.py` (`@admin_struttura_required` + isolamento sulla struttura): chiave = quella risolta per la struttura, restituisce l'elenco fresco con `salvato: False`; non chiama `save_config`. Locali: `_fetch_local_models(base_url, allowlist globale)` come oggi.
  - Nelle pagine: menu popolato al caricamento dal catalogo (o dal modello corrente se il catalogo è vuoto), badge accanto a ogni opzione (`legge PDF` / `solo testo` / `non verificato`), pulsante "Aggiorna elenco" (fetch POST con header CSRF dal wrapper), data "Aggiornato il …", testo sotto il campo chiave "Già configurata: lascia vuoto per mantenerla" solo se una chiave c'è. Scegliere un `solo testo` mostra `alert-warning` "I PDF scansionati non saranno letti da questo modello". "Prova connessione" invariato, separato.
  - Fetcher: verificare/aggiungere filtri su `embedding`, `tts`, `whisper`, `dall-e`, `imagen`, `aqa`, `moderation`.
- [ ] **Step 4:** `python -m pytest tests/test_catalogo_modelli.py tests/test_strutture_routes.py tests/test_config_ai_unificata.py -q`
- [ ] **Step 5:**
```bash
git add app.py config.local.example.json admin.py strutture_bp.py templates/ tests/test_catalogo_modelli.py
git commit -m "feat(ia): catalogo modelli salvato e aggiorna elenco senza reinserire la chiave

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 8: Rilascio 2.9.1 e documentazione

**Files:**
- Modify: `config.example.json` (`version` 2.9.1), `CHANGELOG.md`, `CLAUDE.md` (versione in testa; tabella `uso_ia_principale` fra le key tables; `ia_principale_consentita`; catalogo e chiavi `catalogo_modelli_*`; `_chiama_ia` nella riga `ai_service.py`; `schema_ia.py` fra i servizi Flask-free), `docs/DEPLOYMENT.md` solo se la procedura cambia (atteso: no, la migrazione è automatica all'avvio)
- Test: suite completa

- [ ] **Step 1:** test: `tests/test_versione*.py` in `tests/test_versione_schema.py` aggiungere `test_versione_2_9_1`: `json.load(open('config.example.json'))['version'] == '2.9.1'`.
- [ ] **Step 2:** `python -m pytest tests/test_versione_schema.py -q` → fallisce.
- [ ] **Step 3:** aggiornare i file sopra; CHANGELOG con sezioni Robustezza / Provider principale / Catalogo / Correzioni (monitor email non-Anthropic).
- [ ] **Step 4:** `python -m pytest tests/ -q` (circa 4 minuti) → tutto verde.
- [ ] **Step 5:**
```bash
git add config.example.json CHANGELOG.md CLAUDE.md tests/
git commit -m "chore(release): 2.9.1

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push
```

### Task 9: Revisione complessiva e deploy

**Files:** codice toccato in Task 1-7 e `ai_service.py`, `email_monitor.py`, `import_bp.py` per intero.

- [ ] **Step 1:** revisione con `superpowers:requesting-code-review` (o `/code-review high`) sul diff `main@{2.9.0}..HEAD`: bug, codice morto (`is_anthropic_provider`, `_call_*`, `_GEMINI_RETRY_DELAYS`, import `anthropic` inutilizzato), duplicazioni fra fetcher e catalogo, query non scoperte per struttura, i 5 punti della Review Focus.
- [ ] **Step 2:** per ogni difetto trovato: test che lo riproduce, fallisce.
- [ ] **Step 3:** correzione minima.
- [ ] **Step 4:** `python -m pytest tests/ -q`.
- [ ] **Step 5:** commit `fix(ia): correzioni dalla revisione 2.9.1` (con `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`), `git push`.
- [ ] **Step 6 (deploy):** **chiedere all'utente prima di toccare il server.** Poi seguire la procedura di aggiornamento di `docs/DEPLOYMENT.md` (pull, build `localhost/custode:latest`, riavvio `custode-pod.service`, verifica `/health/ready`, `custode manutenzione diagnosi`, `PRAGMA user_version` = 291 via `custode manutenzione stato`). Il token del tunnel resta solo segreto Podman, `ca.key` non entra in nessun container o comando, la porta 5000 non si pubblica.
