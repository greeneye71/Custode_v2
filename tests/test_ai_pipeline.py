"""2.9.1 - pipeline di analisi: PDF, testo, configurazione, uso.

- La configurazione AI si risolve una volta per analisi e arriva ai `_run_*`
  gia' fatta: niente rilettura di strutture_config a ogni pagina.
- Il testo oltre 15000 caratteri non si tronca in silenzio: un PDF passa
  alla lettura diretta, un Excel/CSV fallisce con un messaggio che lo dice.
- Un PDF illeggibile non passa per scansionato.
- Una risposta troncata diventa un errore leggibile, per pagina o per
  documento; una classificazione troncata usa il testo parziale.
- Ogni chiamata, troncata o no, entra nell'UsoIA dell'analisi.

L'AI e' sempre sostituita: `ai_service._chiama_ia` finto, nessuna rete.
"""
import email.message
import os
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

import ai_service
from ai_chiavi import DEFAULT_AI
from ai_service import (
    RispostaIA, RispostaTroncata, UsoIA,
    analyze_verifiche_with_ai, classify_document_type, extract_from_pdf,
    extract_text_from_pdf_page, get_pdf_page_count,
)

CFG_ANTHROPIC = {
    'provider': 'anthropic', 'api_key': 'sk-ant-finta', 'gemini_api_key': '',
    'openai_api_key': '', 'model_import': 'modello-import',
    'model_email': 'modello-email', 'local_base_url': '', 'local_model': '',
    'local_url_allowlist': [],
}
CFG_LOCALE = dict(CFG_ANTHROPIC, provider='ollama',
                  local_base_url='http://127.0.0.1:11434', local_model='llama3')

VERIFICA_JSON = ('[{"matricola": "SN-TEST-1", "data_verifica": "2026-01-10", '
                 '"esito": "positivo"}]')


class IAFinta:
    """Sostituisce _chiama_ia: la classificazione risponde `tipo`, le
    analisi `analisi` (testo) o sollevano RispostaTroncata se `tronca`.
    Ogni risposta riporta 100 token in ingresso e 20 in uscita."""

    def __init__(self, tipo='verifica_elettrica', analisi=VERIFICA_JSON, tronca=False):
        self.tipo, self.analisi, self.tronca = tipo, analisi, tronca
        self.chiamate = []

    def __call__(self, cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        classifica = sistema in (ai_service.CLASSIFICATION_SYSTEM_PROMPT,
                                 ai_service._ISTRUZIONE_CLASSIFICA_EMAIL)
        self.chiamate.append({'classifica': classifica, 'pdf_path': pdf_path,
                              'max_tokens': max_tokens, 'modello': modello})
        if classifica:
            return RispostaIA(self.tipo, 100, 20, 'end_turn', False)
        if self.tronca:
            raise RispostaTroncata(
                f'Risposta del modello {modello} troncata: aumentare il limite '
                'o ridurre il documento',
                RispostaIA('[{"matricola": "SN', 100, 20, 'max_tokens', True))
        return RispostaIA(self.analisi, 100, 20, 'end_turn', False)


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


@pytest.fixture
def scenario(app):
    from models import execute
    with app.app_context():
        s = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica P','IP',1)").lastrowid
        d = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div P','DVP',?)", (s,)).lastrowid
        u = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('adminp@i.it',?,'A','P','admin',?,0)",
            (generate_password_hash('Passw0rd!'), s)).lastrowid
    return {'struttura': s, 'divisione': d, 'utente': u}


def _esegui_import(app, scenario, percorso, ext, cfg_ia=CFG_ANTHROPIC, uso=None):
    """Crea il record 'processing' e lancia il thread di analisi in linea."""
    import import_bp
    from models import execute
    with app.app_context():
        iid = execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
            "struttura_id, stato, imported_by) VALUES ('inventario', ?, ?, ?, ?, 'processing', ?)",
            (os.path.basename(percorso), percorso, scenario['divisione'],
             scenario['struttura'], scenario['utente'])).lastrowid
    import_bp._run_import_async(
        app, iid, percorso, ext, os.path.basename(percorso), os.path.basename(percorso),
        scenario['divisione'], cfg_ia, 'ts_test', scenario['utente'], '127.0.0.1',
        app.config['UPLOADS_PATH'], scenario['struttura'], uso=uso)
    return iid


def _record(app, iid):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        riga = conn.execute('SELECT stato, errori_dettaglio FROM import_history WHERE id=?',
                            (iid,)).fetchone()
        anteprima = conn.execute(
            'SELECT dati_estratti FROM import_preview WHERE import_id=? ORDER BY riga_numero',
            (iid,)).fetchall()
    finally:
        conn.close()
    import json
    return riga, [json.loads(r['dati_estratti']) for r in anteprima]


def _excel(percorso, righe):
    from openpyxl import Workbook
    wb = Workbook()
    for riga in righe:
        wb.active.append(riga)
    wb.save(percorso)
    return str(percorso)


# --- fixture e estrazione --------------------------------------------------

def test_fixture_sintetica(pdf_verifiche_sintetico):
    assert get_pdf_page_count(pdf_verifiche_sintetico) == 3
    assert 'Cod: INV-0002' in extract_text_from_pdf_page(pdf_verifiche_sintetico, 1)


def test_extract_from_pdf_propaga(tmp_path):
    rotto = tmp_path / 'r.pdf'
    rotto.write_bytes(b'%PDF-1.4 rotto')
    with pytest.raises(Exception):
        extract_from_pdf(str(rotto))


def test_pdf_illeggibile_import_fallito_col_motivo(app, scenario, ia, tmp_path):
    rotto = tmp_path / 'r.pdf'
    rotto.write_bytes(b'%PDF-1.4 rotto')
    # Provider locale: nessuna via nativa. Il fallback dei provider cloud e'
    # in test_capacita_modello.
    iid = _esegui_import(app, scenario, str(rotto), 'pdf', cfg_ia=CFG_LOCALE)
    riga, _ = _record(app, iid)
    assert riga['stato'] == 'failed'
    assert riga['errori_dettaglio'].startswith('PDF illeggibile: ')
    assert ia.chiamate == []   # non e' stato mandato all'AI come scansionato


# --- testo troppo lungo ----------------------------------------------------

def test_testo_lungo_non_troncato_in_silenzio(monkeypatch, caplog):
    monkeypatch.setattr(ai_service, '_chiama_ia',
                        lambda *a, **k: pytest.fail('nessuna chiamata attesa'))
    with pytest.raises(ai_service.TestoTroppoLungo) as errore:
        analyze_verifiche_with_ai('x' * 40000, CFG_LOCALE, 'llama3')
    assert 'troppo lungo' in caplog.text
    assert str(errore.value) == \
        "Documento troppo lungo per l'analisi (40000 caratteri): dividerlo"


def test_excel_troppo_lungo_fallisce_con_messaggio(app, scenario, ia, tmp_path):
    righe = [['Inventario apparecchi']] + [[f'apparecchio {n}', 'x' * 60] for n in range(400)]
    percorso = _excel(tmp_path / 'lungo.xlsx', righe)
    iid = _esegui_import(app, scenario, percorso, 'xlsx')
    riga, _ = _record(app, iid)
    assert riga['stato'] == 'failed'
    assert riga['errori_dettaglio'].startswith("Documento troppo lungo per l'analisi (")
    assert riga['errori_dettaglio'].endswith(' caratteri): dividerlo')


def test_pagina_troppo_lunga_passa_al_pdf(app, scenario, ia, monkeypatch,
                                          pdf_verifiche_sintetico):
    # Con un limite minuscolo ogni pagina e' "troppo lunga": ciascuna deve
    # arrivare al modello come PDF di una pagina, non come testo tagliato.
    monkeypatch.setattr(ai_service, '_MAX_CARATTERI_TESTO', 50)
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf')
    riga, anteprima = _record(app, iid)
    assert riga['stato'] == 'completed'
    analisi = [c for c in ia.chiamate if not c['classifica']]
    assert len(analisi) == 3
    assert all(c['pdf_path'] and c['pdf_path'].endswith('.pdf') for c in analisi)
    assert [r['_pagina'] for r in anteprima] == [1, 2, 3]


# --- configurazione e uso --------------------------------------------------

def test_config_risolta_una_volta(app, client, scenario, ia, monkeypatch,
                                  pdf_verifiche_sintetico):
    app.config['APP_CONFIG']['default_ai_provider'] = 'anthropic'
    app.config['APP_CONFIG']['default_anthropic_api_key'] = 'sk-ant-finta'
    conteggio = []
    originale = ai_service._get_ai_config

    def contata(*a, **k):
        conteggio.append(1)
        return originale(*a, **k)
    monkeypatch.setattr(ai_service, '_get_ai_config', contata)

    # Il thread di analisi gira in linea: il test aspetta il suo esito.
    import coda_import
    monkeypatch.setattr(coda_import, 'avvia',
                        lambda struttura_id, bersaglio, args, nome: bersaglio(*args))

    client.post('/login', data={'email': 'adminp@i.it', 'password': 'Passw0rd!'})
    with open(pdf_verifiche_sintetico, 'rb') as f:
        risposta = client.post('/import/analizza', data={
            'file': (f, 'verifiche.pdf'), 'divisione_id': str(scenario['divisione']),
        }, content_type='multipart/form-data')
    assert risposta.status_code == 302

    from models import query_one
    with app.app_context():
        rec = query_one('SELECT stato FROM import_history WHERE struttura_id=?',
                        (scenario['struttura'],))
    assert rec['stato'] == 'completed'
    assert len(ia.chiamate) == 4          # 1 classificazione + 3 pagine
    assert len(conteggio) == 1


def test_uso_accumulato_su_pagine(app, scenario, ia, pdf_verifiche_sintetico):
    # Il testo sintetico ha una sola parola chiave di verifica: la
    # classificazione passa dall'AI, ed e' la quarta chiamata.
    uso = UsoIA()
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf', uso=uso)
    riga, anteprima = _record(app, iid)
    assert riga['stato'] == 'completed'
    assert sum(1 for c in ia.chiamate if c['classifica']) == 1
    assert (uso.token_input, uso.token_output, uso.chiamate) == (400, 80, 4)
    assert len(anteprima) == 3


# --- risposte troncate -----------------------------------------------------

def test_import_troncato_messaggio_leggibile_per_pagina(app, scenario, ia,
                                                        pdf_verifiche_sintetico):
    ia.tronca = True
    uso = UsoIA()
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf', uso=uso)
    riga, anteprima = _record(app, iid)
    assert riga['stato'] == 'completed'
    assert len(anteprima) == 3
    for elemento in anteprima:
        assert elemento['_errore'] is True
        assert 'troncata' in elemento['note']
    # Anche le risposte troncate sono state pagate: entrano nell'uso.
    assert uso.chiamate == 4 and uso.token_output == 80


def test_import_troncato_documento_intero_fallisce(app, scenario, ia, tmp_path):
    ia.tronca = True
    percorso = _excel(tmp_path / 'inv.xlsx',
                      [['Inventario apparecchi'], ['Pulsar 1', 'SN-TEST-1']])
    uso = UsoIA()
    iid = _esegui_import(app, scenario, percorso, 'xlsx', uso=uso)
    riga, _ = _record(app, iid)
    assert riga['stato'] == 'failed' and 'troncata' in riga['errori_dettaglio']
    # "inventario" e' riconosciuto dalle parole chiave: l'unica chiamata e'
    # l'analisi troncata, contata comunque.
    assert [c['classifica'] for c in ia.chiamate] == [False]
    assert uso.chiamate == 1


def test_classificazione_troncata_usa_il_testo_parziale(monkeypatch):
    chiamate = []

    def troncata(cfg_ia, sistema, testo_utente, *, modello, max_tokens, **k):
        chiamate.append(max_tokens)
        raise RispostaTroncata('troncata', RispostaIA('verifica_elettrica: il documento riporta', 50, 30, 'length', True))
    monkeypatch.setattr(ai_service, '_chiama_ia', troncata)
    uso = UsoIA()
    # testo senza parole chiave: decide l'AI
    tipo = classify_document_type('documento qualsiasi', CFG_ANTHROPIC, 'gpt-5', uso=uso)
    assert tipo == 'verifica_elettrica'
    assert uso.chiamate == 1 and uso.token_output == 30
    # Il tetto lascia spazio al ragionamento dei modelli che pensano.
    assert chiamate[0] >= 1024


def test_classificazione_email_budget_per_modelli_che_ragionano(ia):
    ia.tipo = 'manutenzione'
    tipo = ai_service.classify_email_document_type('documento qualsiasi', CFG_ANTHROPIC,
                                                   'modello-email')
    assert tipo == 'manutenzione'
    assert ia.chiamate[0]['max_tokens'] >= 1024


# --- email -----------------------------------------------------------------

class _Casella:
    def __init__(self, raw):
        self._raw = raw

    def fetch(self, msg_id, parti):
        return 'OK', [(b'1 (BODY[] {1})', self._raw)]


def test_email_pdf_illeggibile_registrato_come_fallito(app, scenario, ia, monkeypatch):
    import email_monitor
    msg = email.message.EmailMessage()
    msg['Subject'] = 'Verbale'
    msg['From'] = 'assistenza@ditta.it'
    msg.set_content('In allegato.')
    msg.add_attachment(b'%PDF-1.4 rotto', maintype='application', subtype='pdf',
                       filename='verbale.pdf')
    uploads_dir = os.path.join(app.config['UPLOADS_PATH'], 'email')
    os.makedirs(uploads_dir, exist_ok=True)

    email_monitor._process_email(
        _Casella(msg.as_bytes()), b'1', scenario['divisione'], CFG_LOCALE,
        uploads_dir, app.config['DATABASE_PATH'], 'casella@i.it',
        app_config={'single_struttura': False}, struttura_id=scenario['struttura'])

    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    try:
        stato, errori = conn.execute(
            'SELECT stato, errori_dettaglio FROM import_history ORDER BY id DESC LIMIT 1'
        ).fetchone()
    finally:
        conn.close()
    assert stato == 'failed' and errori.startswith('PDF illeggibile: ')
    assert ia.chiamate == []


# --- default ---------------------------------------------------------------

def test_default_aggiornati():
    assert DEFAULT_AI['ai_import_model'] == 'claude-sonnet-5-5'
    assert DEFAULT_AI['ai_email_model'] == 'claude-haiku-5-5'
    assert [m[0] for m in ai_service.ANTHROPIC_MODELS] == [
        'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5', 'claude-fable-5-2']


def test_wrapper_storici_rimossi():
    for nome in ('_call_ai', '_call_ai_with_pdf', '_cfg_chiamata'):
        assert not hasattr(ai_service, nome)


def test_import_fallito_per_credito_mostra_il_messaggio_italiano(
        app, scenario, tmp_path, monkeypatch):
    import httpx
    risposta = httpx.Response(
        429, json={'error': {'type': 'insufficient_quota'}},
        request=httpx.Request('POST', 'https://api.openai.com/v1/x'))
    monkeypatch.setattr(ai_service.httpx, 'post', lambda *a, **k: risposta)
    monkeypatch.setattr(ai_service, '_attendi', lambda s: None)
    cfg = dict(CFG_ANTHROPIC, provider='openai', openai_api_key='sk-openai-finta')
    percorso = _excel(tmp_path / 'inv.xlsx',
                      [['Inventario apparecchi'], ['Pulsar 1', 'SN-TEST-1']])
    riga, _ = _record(app, _esegui_import(app, scenario, percorso, 'xlsx', cfg_ia=cfg))
    assert riga['stato'] == 'failed'
    assert 'Credito OpenAI esaurito' in riga['errori_dettaglio']
    assert 'api.openai.com' not in riga['errori_dettaglio']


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
