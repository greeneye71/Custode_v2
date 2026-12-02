# Correzioni minori 2.9.2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** chiudere i dieci minor rimasti aperti dopo la revisione finale della 2.9.1 (avviso modello non verificato per email, budget di classificazione, `_da_api`, fetcher espliciti, modello ereditato incompatibile, docstring, errori di rete leggibili, test di versione isolato, documentazione) e rilasciare la 2.9.2.

**Architecture:** correzioni puntuali, ciascuna con il test scritto prima del codice. Le chiamate IA restano in `ai_service.py` (`_chiama_ia`, `_post_con_retry`); le rotte di configurazione in `strutture_bp.py` e `admin.py`; la regola sulla famiglia dei modelli resta in `ai_chiavi.py`. Nessuna modifica di schema.

**Tech Stack:** Flask 3, SQLite, httpx, pytest.

**Spec:** docs/superpowers/specs/2026-12-02-correzioni-2.9.2-design.md

## Global Constraints

- Nessuna modifica di schema: `PRAGMA user_version` resta 291 (`schema.sql`, `schema_ia.py`, `models.apply_schema_updates()` non si toccano).
- Nessuna dipendenza o SDK nuovo: solo `httpx`.
- `esempifile/` mai letto, copiato o citato nelle fixture dei test.
- Nessun cambio di comportamento visibile oltre alle dieci voci della spec.
- Testi dell'interfaccia, commenti, nomi e test in italiano.
- SQL sempre parametrizzato con `?`; ogni form POST ha `{{ csrf_token() }}` (nessun form nuovo previsto).
- Le politiche di sistema (`ai_local_url_allowlist`, quote, `ia_principale_consentita`) si leggono solo dalla config globale, mai da `strutture_config`.
- Gli errori di rete non mostrano mai URL, intestazioni o chiavi: stesso schema di `ErroreProviderIA`.
- Versione 2.9.2 in `app.py` (`APP_VERSION`), `config.example.json`, CHANGELOG, CLAUDE.md; `AGENTS.md` rigenerato da CLAUDE.md.
- Suite completa: `python -m pytest tests/ -q` (circa 11 minuti).

## Review Focus

1. **Struttura che passa a un provider con i modelli lasciati vuoti mentre il sistema usa un'altra famiglia** (es. struttura su `openai`, globale `claude-*`): "Test & Salva" deve rifiutare con un messaggio che dice che il modello è ereditato, non salvare nulla e non lanciare il test di connessione. Test: Task 2 `test_test_ai_rifiuta_modello_ereditato_di_altra_famiglia`.
2. **Provider non valido o fetcher in errore su `aggiorna-modelli` globale**: il JSON di risposta non deve contenere `_da_api` in nessun ramo di uscita. Test: Task 2 `test_aggiorna_modelli_errore_senza_da_api` (parametrizzato su fetcher in errore e provider sconosciuto).
3. **Email non verificata che finisce comunque in coda**: l'avviso non deve cancellare il motivo della coda né essere cancellato da esso (entrambi in `errori_dettaglio`). Test: Task 3 `test_email_non_verificato_si_aggiunge_al_motivo_della_coda`.
4. **Timeout di lettura ripetuto (limite 1 retry) e connessione rifiutata dopo i 3 tentativi**: entrambi diventano `ErroreReteIA` con testo italiano; un `ConnectTimeout` non va confuso con "connessione non riuscita". Test: Task 1 `test_connect_timeout_e_un_timeout`.
5. **Modello locale (ollama/lmstudio) con errore di rete**: il messaggio non deve dire "provider" con un nome vuoto. Test: Task 1 `test_errore_rete_provider_locale`.

---

## File Structure

- `ai_service.py` — rinomina `_PROVIDER_CLOUD` in `PROVIDER_CLOUD`; `budget_classificazione()`; `ErroreReteIA`; conversione in `_post_con_retry`.
- `strutture_bp.py` — `_FETCHER_CLOUD` esplicito; `test_ai_config` controlla il modello ereditato; docstring di `_salva_modelli_struttura`.
- `admin.py` — `aggiorna_modelli` toglie `_da_api` in ogni ramo; import di `PROVIDER_CLOUD`.
- `ai_chiavi.py` — `messaggio_modello_ereditato_incompatibile()`.
- `email_monitor.py` — avviso "non verificato" in `errori_dettaglio`.
- `tests/conftest.py`, `tests/test_manutenzione.py` — test di versione isolato.
- `README.md`, `DOCUMENTAZIONE.md`, `CHANGELOG.md`, `CLAUDE.md`, `AGENTS.md`, `app.py`, `config.example.json`, `config.local.example.json` — documentazione e rilascio.

---

### Task 1: Chiamate IA — budget di classificazione, errori di rete, nome pubblico di `PROVIDER_CLOUD`

Voci 2, 7 e la metà `_PROVIDER_CLOUD` della 4.

**Files:**
- Modify: `ai_service.py` (`_PROVIDER_CLOUD` riga 468 e usi a 497, 510, 557, 575, 781, 788; `_MAX_TOKENS_CLASSIFICAZIONE` riga 821 e usi 1253-1256; `_post_con_retry` 745-769; nuova classe accanto a `ErroreProviderIA` riga 685)
- Modify: `admin.py` (riga 25 import, 982, 993), `strutture_bp.py` (riga 22 import, 970-971): solo la rinomina
- Test: `tests/test_ai_chiamata.py`, `tests/test_ai_pipeline.py`

**Interfaces:**
- Produces: `ai_service.PROVIDER_CLOUD` (stesso dict, nome pubblico, nessun alias del vecchio nome); `ai_service.budget_classificazione(provider: str, modello: str) -> int`; `ai_service.ErroreReteIA(httpx.TransportError)` con attributi `provider: str` e `timeout: bool`, `str(e)` = messaggio italiano senza URL.
- Consumes: `budget_analisi(provider, modello, base)`, `_NOMI_PROVIDER`, `_RITARDI_RETRY`, `_MAX_RETRY_READ_TIMEOUT`.

- [ ] **Step 1: Scrivere i test che falliscono**

In `tests/test_ai_pipeline.py` (usa `CFG_ANTHROPIC` e il fixture `ia` già presenti; `ai_service` è già importato):

```python
@pytest.mark.parametrize('provider, modello, atteso', [
    ('openai', 'gpt-5', 16000), ('openai', 'o3-mini', 16000),
    ('gemini', 'gemini-2.5-pro', 16000), ('anthropic', 'claude-sonnet-5-5', 16000),
    ('openai', 'gpt-4.1', 2048), ('gemini', 'gemini-2.0-flash', 2048),
    ('anthropic', 'claude-haiku-4-5', 2048), ('ollama', 'llama3', 2048),
])
def test_budget_classificazione_segue_la_regola_di_budget_analisi(provider, modello, atteso):
    assert ai_service.budget_classificazione(provider, modello) == atteso


def test_classificazione_usa_il_budget_dei_modelli_che_ragionano(ia):
    ia.tipo = 'manutenzione'
    cfg = dict(CFG_ANTHROPIC, provider='openai')
    ai_service.classify_email_document_type('documento qualsiasi', cfg, 'gpt-5')
    assert ia.chiamate[0]['max_tokens'] == 16000
```

In `tests/test_ai_chiamata.py` (usa `_usa`, `attese`, `CFG_OPENAI`, `CFG_GEMINI`; importare `ErroreReteIA` da `ai_service`). Aggiornare anche i test esistenti che attendono l'eccezione grezza: `pytest.raises(httpx.ReadTimeout)` (riga 169) e `pytest.raises(httpx.ConnectTimeout)` (riga 183) diventano `pytest.raises(ErroreReteIA)`, con le stesse asserzioni su `attese` e `finto.chiamate`.

```python
def test_read_timeout_ripetuto_messaggio_leggibile(monkeypatch, attese):
    _usa(monkeypatch, httpx.ReadTimeout('scaduto'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert str(info.value) == 'Il provider OpenAI non risponde (timeout)'
    assert info.value.timeout is True and info.value.provider == 'OpenAI'


def test_connect_timeout_e_un_timeout(monkeypatch, attese):
    _usa(monkeypatch, httpx.ConnectTimeout('scaduto'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.0-flash', max_tokens=10)
    assert str(info.value) == 'Il provider Gemini non risponde (timeout)'
    assert attese == [2, 6, 15]


def test_connessione_rifiutata_dopo_i_tentativi(monkeypatch, attese):
    finto = _usa(monkeypatch, httpx.ConnectError('http://10.0.0.5:11434/v1 rifiutata'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert str(info.value) == 'Il provider OpenAI non risponde (connessione non riuscita)'
    assert info.value.timeout is False
    assert '10.0.0.5' not in str(info.value)
    assert len(finto.chiamate) == 4


def test_errore_rete_provider_locale(monkeypatch, attese):
    cfg = dict(CFG_OPENAI, provider='ollama', local_base_url='http://127.0.0.1:11434',
               local_model='llama3')
    _usa(monkeypatch, httpx.ConnectError('x'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(cfg, 's', 'u', modello='llama3', max_tokens=10)
    assert str(info.value) == 'Il server IA locale non risponde (connessione non riuscita)'


def test_errore_rete_e_ancora_un_transport_error(monkeypatch, attese):
    _usa(monkeypatch, httpx.ConnectError('x'))
    with pytest.raises(httpx.TransportError):
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
```

Se `CFG_OPENAI` in quel file non ha le chiavi locali, costruire `cfg` dal dict locale già usato dagli altri test del file.

- [ ] **Step 2: Verificare che falliscano**

Run: `python -m pytest tests/test_ai_chiamata.py tests/test_ai_pipeline.py -q`
Expected: FAIL (`budget_classificazione` e `ErroreReteIA` non definiti).

- [ ] **Step 3: Implementare**

1. Rinominare `_PROVIDER_CLOUD` in `PROVIDER_CLOUD` in `ai_service.py`, `admin.py`, `strutture_bp.py` (ricerca su tutto il repository, test compresi: nessun alias).
2. `budget_classificazione(provider, modello) -> int` in `ai_service.py`, sotto `budget_analisi`: `budget_analisi(provider, modello, _MAX_TOKENS_CLASSIFICAZIONE)`. `_MAX_TOKENS_CLASSIFICAZIONE` (2048) resta la base. Quel valore si usa in `_testo_classificazione` (due punti, righe 1253 e 1256): sostituirlo con `budget_classificazione(cfg_ia.get('provider'), modello)`. Aggiornare il commento sopra la costante.
3. `class ErroreReteIA(httpx.TransportError)` accanto a `ErroreProviderIA`: `__init__(self, messaggio, *, provider, timeout)`, memorizza `provider` e `timeout`. Il nome è `_NOMI_PROVIDER.get(provider)`; messaggio `f'Il provider {nome} non risponde ({"timeout" if timeout else "connessione non riuscita"})'`; per i provider non cloud (nome assente) `'Il server IA locale non risponde (...)'`.
4. In `_post_con_retry` ogni uscita definitiva con un `httpx.TransportError` (sia il `raise` del limite di `ReadTimeout`, sia quello dopo l'ultimo tentativo, sia un errore non ritentabile) solleva `ErroreReteIA(..., provider=provider, timeout=isinstance(e, httpx.TimeoutException)) from e`. Il comportamento degli `HTTPStatusError` (`ErroreProviderIA`) non cambia. Il `logger.warning` dei retry resta come è (usa già `_descrivi_errore`, senza URL).

- [ ] **Step 4: Verificare che passino**

Run: `python -m pytest tests/test_ai_chiamata.py tests/test_ai_pipeline.py tests/test_catalogo_modelli.py tests/test_capacita_modello.py -q`
Expected: PASS. Poi `grep -rn "_PROVIDER_CLOUD" --include=*.py .` non deve trovare nulla.

- [ ] **Step 5: Commit**

```bash
git add ai_service.py admin.py strutture_bp.py tests/test_ai_chiamata.py tests/test_ai_pipeline.py
git commit -m "fix(ia): budget di classificazione per modelli che ragionano, errori di rete in italiano

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Rotte di configurazione IA — fetcher espliciti, `_da_api`, modello ereditato, docstring

Voci 3, 4 (metà fetcher), 5 e 6.

**Files:**
- Modify: `strutture_bp.py` (`_FETCHER_CLOUD` 698-702, `elenco_modelli_provider` 726-775, `_salva_modelli_struttura` docstring 892-896, `test_ai_config` 1000-1040)
- Modify: `admin.py` (`aggiorna_modelli` 971-1000)
- Modify: `ai_chiavi.py` (accanto a `messaggio_modello_incompatibile`, riga 127)
- Test: `tests/test_catalogo_modelli.py`

**Interfaces:**
- Consumes: `ai_service.PROVIDER_CLOUD` (Task 1); `ai_chiavi.modello_compatibile(provider, modello)`, `ai_chiavi.valore_globale(config, chiave)`.
- Produces: `ai_chiavi.messaggio_modello_ereditato_incompatibile(provider, modello) -> str`; `_FETCHER_CLOUD: dict[str, tuple[Callable[[str], tuple[list[str], bool]], str]]` (funzione, non nome).

- [ ] **Step 1: Scrivere i test che falliscono**

In `tests/test_catalogo_modelli.py`, sezione nuova "Revisione 2.9.2" in fondo (fixture `scenario`, `entra`, `strutture_bp`, `_righe_ai` già presenti):

```python
@pytest.mark.parametrize('provider, fetcher', [
    ('gemini', lambda k: (_ for _ in ()).throw(RuntimeError('rete giu'))),
    ('openai', None),            # chiave assente: ramo "non configurata"
    ('sconosciuto', None),       # provider non valido: 400
])
def test_aggiorna_modelli_errore_senza_da_api(client, scenario, monkeypatch, provider, fetcher):
    if fetcher:
        monkeypatch.setattr(strutture_bp, '_fetch_gemini_models', fetcher)
        scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': provider})
    assert r.json['ok'] is False
    assert '_da_api' not in r.json


def test_aggiorna_modelli_ok_senza_da_api(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash'], True))
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.json['ok'] is True and '_da_api' not in r.json


def test_i_fetcher_sono_sostituibili_sul_modulo(client, scenario, monkeypatch):
    """La mappa e' esplicita ma risolve il fetcher a ogni chiamata."""
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models',
                        lambda k: (['gpt-4.1'], True))
    scenario['config']['default_openai_api_key'] = 'o-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'openai'})
    assert [m['id'] for m in r.json['modelli']] == ['gpt-4.1']


def test_test_ai_rifiuta_modello_ereditato_di_altra_famiglia(app, client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models',
                        lambda k: pytest.fail('il test non deve partire'))
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'claude-sonnet-5-5'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'openai', 'openai_api_key': 'o-struttura',
        'ai_import_model': 'gpt-4.1', 'ai_email_model': ''})
    assert r.status_code == 400 and r.json['ok'] is False
    assert 'claude-' in r.json['message'] and 'sistema' in r.json['message']
    assert b'o-struttura' not in r.data
    assert _righe_ai(app, scenario['a']) == {}


def test_test_ai_modello_ereditato_della_stessa_famiglia_passa(app, client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash'], True))
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    scenario['config']['default_ai_email_model'] = 'gemini-2.5-flash'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'gemini', 'gemini_api_key': 'g-struttura',
        'ai_import_model': '', 'ai_email_model': ''})
    assert r.status_code == 200 and r.json['ok'] is True


def test_messaggio_modello_ereditato_incompatibile():
    import ai_chiavi
    testo = ai_chiavi.messaggio_modello_ereditato_incompatibile('openai', 'claude-haiku-5-5')
    assert 'claude-haiku-5-5' in testo and 'openai' in testo
    assert 'configurazione di sistema' in testo and 'Nulla è stato salvato' in testo
```

Aggiornare `test_test_ai_non_congela_il_provider_globale` (riga 623): la seconda chiamata (`'provider': 'openai', 'ai_import_model': 'gpt-4.1'`) eredita ora il modello email di sistema, di un'altra famiglia, e verrebbe rifiutata: aggiungere `'ai_email_model': 'gpt-4.1-mini'` e `'ai_email_model': 'gpt-4.1-mini'` fra le righe attese. Eseguire poi `tests/test_ssrf_ai_locale.py`, `tests/test_config_ai_unificata.py`, `tests/test_ia_principale.py` e correggere allo stesso modo ogni test che passa a un provider cloud lasciando vuoti i modelli di sistema di un'altra famiglia (si aggiunge il modello esplicito; non si indebolisce la regola).

- [ ] **Step 2: Verificare che falliscano**

Run: `python -m pytest tests/test_catalogo_modelli.py -q -k "da_api or ereditato or sostituibili"`
Expected: FAIL (`_da_api` presente, funzione `messaggio_modello_ereditato_incompatibile` mancante).

- [ ] **Step 3: Implementare**

1. `ai_chiavi.messaggio_modello_ereditato_incompatibile(provider, modello) -> str`: `f'Il modello {modello}, ereditato dalla configurazione di sistema, non è un modello {provider}: scegline uno dall\'elenco del provider. Nulla è stato salvato.'`
2. `strutture_bp._FETCHER_CLOUD`: valori `(funzione, messaggio)` con una lambda per provider che richiama per nome globale (`lambda c: _fetch_anthropic_models(c)`, idem gemini e openai): resta sostituibile con `monkeypatch.setattr(strutture_bp, ...)`. In `elenco_modelli_provider` togliere `globals()` e il commento relativo: `fetcher, manca = _FETCHER_CLOUD[provider]; ids, da_api = fetcher(credenziale)`.
3. `admin.aggiorna_modelli`: `da_api = esito.pop('_da_api', False)` subito dopo la chiamata a `elenco_modelli_provider`, prima del controllo `if not esito['ok']`; il ramo di salvataggio usa `da_api`.
4. `strutture_bp.test_ai_config`: nel ciclo che controlla `ai_import_model` e `ai_email_model`, se il valore è vuoto il modello effettivo è `ai_chiavi.valore_globale(current_app.config.get('APP_CONFIG') or {}, chiave)`; se non è `modello_compatibile` col provider, risposta 400 con `messaggio_modello_ereditato_incompatibile(provider, effettivo)`, prima di qualunque scrittura (stesso punto e stesso formato del rifiuto esistente). Un valore esplicito continua a usare `messaggio_modello_incompatibile`.
5. Docstring di `_salva_modelli_struttura`: dire che un valore vuoto o uguale a quello di sistema toglie l'override solo quando il sistema lo imposta davvero (`default_*` o chiave legacy); un valore uguale al solo default di programma resta come override (regola R5 di `_salva_override_ai`).

- [ ] **Step 4: Verificare che passino**

Run: `python -m pytest tests/test_catalogo_modelli.py tests/test_ssrf_ai_locale.py tests/test_config_ai_unificata.py tests/test_ia_principale.py -q`
Expected: PASS. Poi `grep -n "globals()" strutture_bp.py` non deve trovare nulla.

- [ ] **Step 5: Commit**

```bash
git add ai_chiavi.py strutture_bp.py admin.py tests/
git commit -m "fix(ia): fetcher espliciti, niente _da_api nel JSON, modello ereditato incompatibile

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: "Modello non verificato" dell'email anche in `errori_dettaglio`

Voce 1.

**Files:**
- Modify: `email_monitor.py` (blocco 276-282 dove si calcola `capacita`; salvataggio 504-518)
- Test: `tests/test_capacita_modello.py` (accanto a `test_email_scansionato_non_verificato_avvisa`, riga 313; usa `_email`, `_byte`, `CFG_NUOVO`, `pdf_scansionato`, `ia`)

**Interfaces:**
- Consumes: `ai_service.avviso_pdf_non_verificato(modello)`, `ai_service.NON_VERIFICATO`.
- Produces: `email_monitor._errori_con_avviso(errore_coda: str | None, avviso: str | None) -> str | None` (nessuno dei due: `None`; uno solo: quello; entrambi: `f'{errore_coda}; {avviso}'`).

- [ ] **Step 1: Scrivere i test che falliscono**

```python
def test_email_non_verificato_in_errori_dettaglio(app, scenario, ia, pdf_scansionato):
    rec = _email(app, scenario, _byte(pdf_scansionato), CFG_NUOVO)
    assert rec['tipo_import'] == 'verifica_elettrica'
    assert 'non verificato' in rec['errori_dettaglio']
    assert 'o9-nuovo' in rec['errori_dettaglio']


def test_email_non_verificato_si_aggiunge_al_motivo_della_coda(app, scenario, ia,
                                                               pdf_scansionato, monkeypatch):
    monkeypatch.setattr(ai_service, 'classify_email_document_type_from_pdf_document',
                        lambda *a, **k: 'da_classificare')
    rec = _email(app, scenario, _byte(pdf_scansionato), CFG_NUOVO)
    assert rec['stato'] == 'pending'
    assert 'Tipo di documento non riconosciuto' in rec['errori_dettaglio']
    assert 'non verificato' in rec['errori_dettaglio']


def test_email_legge_pdf_senza_avviso_in_errori_dettaglio(app, scenario, ia, pdf_scansionato):
    rec = _email(app, scenario, _byte(pdf_scansionato), CFG_GEMINI)
    assert not rec['errori_dettaglio']


def test_errori_con_avviso():
    import email_monitor
    assert email_monitor._errori_con_avviso(None, None) is None
    assert email_monitor._errori_con_avviso('coda', None) == 'coda'
    assert email_monitor._errori_con_avviso(None, 'avviso') == 'avviso'
    assert email_monitor._errori_con_avviso('coda', 'avviso') == 'coda; avviso'
```

Se `TIPO_NON_CLASSIFICATO` in `email_monitor` ha un valore diverso da `'da_classificare'`, usare quel valore nel secondo test.

- [ ] **Step 2: Verificare che falliscano**

Run: `python -m pytest tests/test_capacita_modello.py -q -k "email"`
Expected: FAIL (`errori_dettaglio` vuoto, `_errori_con_avviso` non definita).

- [ ] **Step 3: Implementare**

In `_process_email`: inizializzare `avviso_modello = None` accanto a `capacita, modello_pdf`; nel ramo `capacita == ai_service.NON_VERIFICATO` impostare `avviso_modello = ai_service.avviso_pdf_non_verificato(modello_pdf)` oltre al `logger.warning` esistente (resta). Aggiungere `_errori_con_avviso` a livello di modulo e usarla nella chiamata a `_save_email_import`: `errori=_errori_con_avviso(None if completato else errore_coda, avviso_modello)`. Il ramo `failed` non cambia (il suo motivo vince, come per l'import manuale). `preview.html` già nasconde il riquadro per `verbale_email`: non toccarlo.

- [ ] **Step 4: Verificare che passino**

Run: `python -m pytest tests/test_capacita_modello.py tests/test_import_email_righe.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add email_monitor.py tests/test_capacita_modello.py
git commit -m "fix(email): avviso modello non verificato anche in errori_dettaglio

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Test di versione indipendente da `config.json` e documentazione

Voci 8 e 9 (README, DOCUMENTAZIONE).

**Files:**
- Modify: `tests/conftest.py` (riga 41), `tests/test_manutenzione.py` (`test_la_versione_e_coerente_ovunque`, righe 749-762)
- Modify: `README.md` (riga 94 e tabelle dei modelli), `DOCUMENTAZIONE.md` (righe 379, 656-690 e tabella provider 281-284 equivalente)
- Test: `tests/test_manutenzione.py`

**Interfaces:**
- Produces: `app._check_version_update_originale` (la funzione vera, salvata da conftest con lo stesso schema di `_load_config_originale`).

- [ ] **Step 1: Scrivere i test (falliscono finché conftest non conserva l'originale)**

In `tests/test_manutenzione.py` sostituire `test_la_versione_e_coerente_ovunque` con due test; il primo non legge più `config.json`:

```python
def test_la_versione_di_esempio_coincide_con_app_version():
    import app as modulo_app
    with open(os.path.join(RADICE, 'config.example.json'), encoding='utf-8') as f:
        assert _json.load(f)['version'] == modulo_app.APP_VERSION


def test_config_json_vecchio_viene_riallineato(tmp_path, monkeypatch):
    """Il riallineamento di config.json si prova su una copia in cartella
    temporanea: il file reale e' gitignored e dipende dalla macchina."""
    import app as modulo_app
    config = tmp_path / 'config.json'
    config.write_text(_json.dumps({'version': '0.0.1', 'database_path': 'x'}),
                      encoding='utf-8')
    monkeypatch.setattr(modulo_app, 'CONFIG_PATH', str(config))
    monkeypatch.setattr(modulo_app.percorsi, 'percorso',
                        lambda *parti: os.path.join(str(tmp_path), *parti))
    vivo = {'version': '0.0.1'}
    modulo_app._check_version_update_originale(vivo)
    assert _json.loads(config.read_text(encoding='utf-8'))['version'] == modulo_app.APP_VERSION
    assert vivo['version'] == modulo_app.APP_VERSION
    assert list(tmp_path.glob('config.json.bak_*'))
    assert (tmp_path / 'data' / '.version_notice').exists()
```

- [ ] **Step 2: Verificare che fallisca**

Run: `python -m pytest tests/test_manutenzione.py -q -k "versione"`
Expected: `test_config_json_vecchio_viene_riallineato` FAIL (`_check_version_update_originale` non esiste); il primo test passa. Il vecchio test sparisce: nessun test legge più il `config.json` reale.

- [ ] **Step 3: Implementare**

1. `tests/conftest.py`: prima di `modulo_app.check_version_update = lambda ...` salvare l'originale una sola volta, come per `load_config`: se `getattr(modulo_app, '_check_version_update_originale', None)` è `None`, assegnarla a `modulo_app.check_version_update`.
2. `README.md`: i valori di `ai_provider` diventano `anthropic`, `gemini`, `openai`, `ollama`, `lmstudio`, `openai_compatible`; nella tabella delle chiavi aggiungere `gemini_api_key` e `openai_api_key` accanto ad `anthropic_api_key`; gli id modello citati in quel README si allineano ai default correnti di `ai_chiavi.DEFAULT_AI` (verificarli lì, non copiarli a memoria; `ai_verifiche_model` non esiste più nella config attuale: se `grep ai_verifiche_model *.py` non lo trova, togliere la riga).
3. `DOCUMENTAZIONE.md`: tabella delle chiavi (riga 379) con `gemini_api_key` e `openai_api_key`; la sezione sull'API AI (riga 656 in poi) e la procedura di configurazione (righe 414, 687, 1445) citano anche Gemini e OpenAI come provider cloud e le loro chiavi; id modello come sopra. Nessun'altra riscrittura.

- [ ] **Step 4: Verificare che passi**

Run: `python -m pytest tests/test_manutenzione.py tests/test_impianti.py -q -k "versione"` poi `python -m pytest tests/test_manutenzione.py -q`
Expected: PASS, anche con `config.json` assente o con versione diversa nella cartella di lavoro.

- [ ] **Step 5: Commit**

```bash
git add tests/conftest.py tests/test_manutenzione.py README.md DOCUMENTAZIONE.md
git commit -m "test(versione): riallineamento di config.json provato in cartella temporanea; docs provider

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Rilascio 2.9.2

Voci 9 (CHANGELOG) e 10.

**Files:**
- Modify: `app.py:37` (`APP_VERSION = "2.9.2"`), `config.example.json:2`, `config.local.example.json` (solo se cita la versione: `grep -n "2\.9" config.local.example.json`; oggi non la contiene, quindi nessuna modifica), `CHANGELOG.md`, `CLAUDE.md` (riga 7 `MedInventory v2.9.2`; riga 127 "(2.9.1)" resta: descrive la funzione nata nella 2.9.1), `DOCUMENTAZIONE.md:1540` (`v2.9.2`), `AGENTS.md`
- Test: `tests/test_versione_schema.py` (riga 62-66), `tests/test_impianti.py` (riga 1182-1187)

**Interfaces:**
- Consumes: tutti i task precedenti (la suite completa li verifica insieme).

- [ ] **Step 1: Scrivere i test che falliscono**

In `tests/test_versione_schema.py` rinominare `test_versione_2_9_1` in `test_versione_2_9_2` con `== '2.9.2'`; in `tests/test_impianti.py::test_versione_allineata` sostituire i due `'2.9.1'` con `'2.9.2'`. Non toccare le asserzioni sullo schema (`'v2.9.1 (ultima)'` in `test_impianti.py:137`, `['v2.9.1']` in `test_uso_ia_registro.py:211`): l'ultima migrazione resta la v2.9.1 e `user_version` 291. Aggiungere in `tests/test_versione_schema.py`:

```python
def test_la_2_9_2_non_alza_la_versione_dello_schema():
    import models
    assert models.SCHEMA_VERSION == 291
```

(se la costante ha un altro nome, usare quella che `apply_schema_updates()` scrive in `PRAGMA user_version`; il modello è `test_la_2_9_0_non_alza_la_versione_dello_schema` in `tests/test_impianti.py:1190`.)

- [ ] **Step 2: Verificare che falliscano**

Run: `python -m pytest tests/test_versione_schema.py tests/test_impianti.py -q -k "versione"`
Expected: FAIL sulle asserzioni `'2.9.2'`.

- [ ] **Step 3: Aggiornare**

1. `app.py`, `config.example.json`, intestazione di `CLAUDE.md`, ultima riga di `DOCUMENTAZIONE.md`: 2.9.2.
2. `CHANGELOG.md`: la sezione `## [Non rilasciato]` (Prestazioni, Sicurezza: già in `main`, escono con questa versione) diventa `## [2.9.2] - 2026-12-02`; sotto, nuove sezioni `### Correzioni` con le voci 1-7 (una frase ciascuna: avviso modello non verificato per email in `errori_dettaglio`; budget di classificazione 16000 per i modelli che ragionano; `_da_api` fuori dal JSON; fetcher e `PROVIDER_CLOUD` espliciti e pubblici; rifiuto in "Test & Salva" del modello ereditato di un'altra famiglia; errori di rete "Il provider X non risponde (timeout | connessione non riuscita)"; docstring) e `### Test` (versione provata su cartella temporanea). Inoltre, nella riga di `[2.9.1]` sotto `### Robustezza` (righe 59-63), precisare: "fino a 3 nuovi tentativi (attese di 2, 6 e 15 s) per gli errori transitori e un solo nuovo tentativo per il timeout di lettura". Riaprire in cima una sezione `## [Non rilasciato]` vuota non serve.
3. `AGENTS.md` rigenerato da `CLAUDE.md` con uno script Python usa-e-getta (non committato): copiare `CLAUDE.md`; riga 1 `# AGENTS.md`; riga 3 `This file provides guidance to coding agents working in this repository.`; eliminare le sezioni `## Context discipline` e `## RTK` (da ciascun titolo fino al titolo successivo o a fine file). Verifica: `diff CLAUDE.md AGENTS.md` mostra solo queste differenze (righe 1, 3 e i due blocchi), come prima della modifica.
4. Se `CLAUDE.md` descrive gli errori di rete o `_PROVIDER_CLOUD`, aggiornare il nome (`grep -n "_PROVIDER_CLOUD\|ErroreProviderIA" CLAUDE.md`); nella riga di `ai_service.py` della tabella Services aggiungere solo "errori di rete leggibili" se il resto della riga lo permette. Rigenerare poi `AGENTS.md` (punto 3) dopo l'ultima modifica a `CLAUDE.md`.

- [ ] **Step 4: Verificare**

Run: `python -m pytest tests/test_versione_schema.py tests/test_impianti.py tests/test_manutenzione.py -q`, poi la suite completa `python -m pytest tests/ -q` (circa 11 minuti).
Expected: tutto verde. `python -c "import json;print(json.load(open('config.example.json'))['version'])"` stampa `2.9.2`; `grep -n "user_version\|SCHEMA" schema.sql models.py` conferma 291 invariato.

- [ ] **Step 5: Commit**

```bash
git add app.py config.example.json CHANGELOG.md CLAUDE.md AGENTS.md DOCUMENTAZIONE.md tests/
git commit -m "chore(release): 2.9.2

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

(Il progetto vuole ogni commit pushato sul branch corrente: eseguire `git push` solo quando l'utente lo chiede nella sessione di esecuzione.)

---

## Self-Review

- **Copertura spec:** voce 1 Task 3; 2 Task 1; 3 Task 2; 4 Task 1 (`PROVIDER_CLOUD`) e Task 2 (fetcher); 5 Task 2; 6 Task 2; 7 Task 1; 8 Task 4; 9 Task 4 (README, DOCUMENTAZIONE) e Task 5 (CHANGELOG); 10 Task 5. Nessuna voce senza task.
- **Coerenza dei nomi:** `PROVIDER_CLOUD`, `budget_classificazione`, `ErroreReteIA` (Task 1) usati con gli stessi nomi in Task 2 e 5; `messaggio_modello_ereditato_incompatibile` definita e usata in Task 2; `_errori_con_avviso` solo in Task 3; `_check_version_update_originale` definita nel conftest e usata nel test di Task 4.
- **Decisioni prese dove la spec lasciava libero:** il rifiuto del modello ereditato incompatibile è bloccante (stessa regola di `messaggio_modello_incompatibile`) e può far correggere test esistenti che passano a un provider cloud lasciando i modelli di sistema di un'altra famiglia; `[Non rilasciato]` (cache statici) viene rilasciato dentro la 2.9.2; il messaggio per i provider locali è "Il server IA locale non risponde (...)".
- **Proporzione:** cinque task, codice limitato a test, firme e punti non determinati dai test.
