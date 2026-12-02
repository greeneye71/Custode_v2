"""2.9.1 - mappa delle capacita' dei modelli e PDF scansionati.

- `capacita_modello(provider, modello)` dice se un modello legge un PDF
  (immagine compresa), solo testo, o non e' verificato. Non toglie mai un
  modello dall'elenco: decide solo come trattare un PDF senza testo.
- Un PDF scansionato con un modello "solo testo" fallisce subito con un
  messaggio che nomina il modello davvero usato (per i provider locali
  `local_model`); con un modello "non verificato" passa con un avviso.
- Un PDF che pdfplumber non apre, con un provider cloud, va al modello come
  PDF (via nativa) con un warning; fallisce solo se anche quella fallisce.
- I modelli che ragionano di default hanno un budget di analisi piu' alto;
  ai Claude 5.x si chiede anche `output_config.effort: low`.

L'AI e' sempre sostituita: nessuna rete.
"""
import email.message
import os
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

import ai_service
from ai_service import (
    LEGGE_PDF, NON_VERIFICATO, SOLO_TESTO, RispostaIA, capacita_modello,
)

CFG_BASE = {
    'provider': 'anthropic', 'api_key': 'sk-ant-finta', 'gemini_api_key': 'g-finta',
    'openai_api_key': 'sk-openai-finta', 'model_import': 'claude-sonnet-5-5',
    'model_email': 'claude-haiku-5-5', 'local_base_url': '', 'local_model': '',
    'local_url_allowlist': [],
}
CFG_LOCALE = dict(CFG_BASE, provider='ollama', local_base_url='http://127.0.0.1:11434',
                  local_model='llama3')
CFG_GEMINI = dict(CFG_BASE, provider='gemini', model_import='gemini-2.5-flash',
                  model_email='gemini-2.5-flash')
CFG_NUOVO = dict(CFG_BASE, provider='openai', model_import='o9-nuovo',
                 model_email='o9-nuovo')

VERIFICA_JSON = ('[{"matricola": "SN-TEST-1", "data_verifica": "2026-01-10", '
                 '"esito": "positivo"}]')
MESSAGGIO_LLAMA = "il modello llama3 non legge PDF scansionati: sceglierne uno 'legge PDF'"


# --- mappa -----------------------------------------------------------------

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
def test_capacita(prov, mod, att):
    assert capacita_modello(prov, mod) == att


def test_costanti():
    assert (LEGGE_PDF, SOLO_TESTO, NON_VERIFICATO) == \
        ('legge PDF', 'solo testo', 'non verificato')


def test_is_anthropic_provider_rimossa():
    assert not hasattr(ai_service, 'is_anthropic_provider')


# --- IA finta e scenario ---------------------------------------------------

class IAFinta:
    """Sostituisce _chiama_ia. Classificazione -> `tipo`, analisi -> JSON di
    una verifica; con `errore` ogni chiamata solleva."""

    def __init__(self, tipo='verifica_elettrica', errore=None):
        self.tipo, self.errore = tipo, errore
        self.chiamate = []

    def __call__(self, cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        classifica = sistema in (ai_service.CLASSIFICATION_SYSTEM_PROMPT,
                                 ai_service._ISTRUZIONE_CLASSIFICA_EMAIL)
        self.chiamate.append({'classifica': classifica, 'pdf_path': pdf_path,
                              'modello': modello, 'max_tokens': max_tokens})
        if self.errore:
            raise self.errore
        if classifica:
            return RispostaIA(self.tipo, 100, 20, 'end_turn', False)
        return RispostaIA(VERIFICA_JSON, 100, 20, 'end_turn', False)


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


@pytest.fixture
def scenario(app):
    from models import execute
    with app.app_context():
        s = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica C','IC',1)").lastrowid
        d = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div C','DVC',?)", (s,)).lastrowid
        u = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('adminc@i.it',?,'A','C','admin',?,0)",
            (generate_password_hash('Passw0rd!'), s)).lastrowid
    return {'struttura': s, 'divisione': d, 'utente': u}


@pytest.fixture
def pdf_scansionato(tmp_path):
    """Una pagina con solo un rettangolo: nessun testo da estrarre."""
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(20, 20, 100, 60)
    percorso = tmp_path / 'scansione.pdf'
    pdf.output(str(percorso))
    return str(percorso)


@pytest.fixture
def pdf_rotto(tmp_path):
    percorso = tmp_path / 'rotto.pdf'
    percorso.write_bytes(b'%PDF-1.4 rotto')
    return str(percorso)


def _esegui_import(app, scenario, percorso, cfg_ia):
    import import_bp
    from models import execute
    with app.app_context():
        iid = execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
            "struttura_id, stato, imported_by) VALUES ('inventario', ?, ?, ?, ?, 'processing', ?)",
            (os.path.basename(percorso), percorso, scenario['divisione'],
             scenario['struttura'], scenario['utente'])).lastrowid
    import_bp._run_import_async(
        app, iid, percorso, 'pdf', os.path.basename(percorso), os.path.basename(percorso),
        scenario['divisione'], cfg_ia, 'ts_test', scenario['utente'], '127.0.0.1',
        app.config['UPLOADS_PATH'], scenario['struttura'])
    return iid


def _ultimo_import(app, iid=None):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        if iid is None:
            return conn.execute('SELECT * FROM import_history ORDER BY id DESC LIMIT 1').fetchone()
        return conn.execute('SELECT * FROM import_history WHERE id=?', (iid,)).fetchone()
    finally:
        conn.close()


# --- import: PDF scansionato ------------------------------------------------

def test_scansionato_solo_testo_bloccato(app, scenario, ia, pdf_scansionato):
    # F7: il messaggio nomina local_model, non model_import.
    iid = _esegui_import(app, scenario, pdf_scansionato, CFG_LOCALE)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'] == MESSAGGIO_LLAMA
    assert ia.chiamate == []


def test_scansionato_classificatore_solo_testo_bloccato(app, scenario, ia, pdf_scansionato):
    cfg = dict(CFG_BASE, provider='openai', model_import='gpt-4o', model_email='gpt-3.5-turbo')
    iid = _esegui_import(app, scenario, pdf_scansionato, cfg)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'] == \
        "il modello gpt-3.5-turbo non legge PDF scansionati: sceglierne uno 'legge PDF'"
    assert ia.chiamate == []


def test_scansionato_legge_pdf_passa_gemini(app, scenario, ia, pdf_scansionato):
    iid = _esegui_import(app, scenario, pdf_scansionato, CFG_GEMINI)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'completed'
    assert not rec['errori_dettaglio']
    assert ia.chiamate and all(c['pdf_path'] for c in ia.chiamate)


def test_scansionato_non_verificato_passa_con_avviso(app, client, scenario, ia,
                                                     pdf_scansionato, caplog):
    iid = _esegui_import(app, scenario, pdf_scansionato, CFG_NUOVO)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'completed' and 'non verificato' in caplog.text
    assert 'non verificato' in rec['errori_dettaglio']
    assert 'o9-nuovo' in rec['errori_dettaglio']

    client.post('/login', data={'email': 'adminc@i.it', 'password': 'Passw0rd!'})
    pagina = client.get(f'/import/{iid}/preview')
    assert pagina.status_code == 200
    assert 'non verificato' in pagina.get_data(as_text=True)


def test_preview_verbale_email_senza_riquadro_avviso(app, client, scenario):
    """M4: per i verbali arrivati per email errori_dettaglio non e' un avviso
    di analisi, e il riquadro giallo non va mostrato."""
    from models import execute
    with app.app_context():
        iid = execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id, "
            "stato, errori_dettaglio) VALUES ('verbale_email', 'v.pdf', 'v.pdf', ?, "
            "'completed', 'TESTO-DETTAGLIO-EMAIL')", (scenario['struttura'],)).lastrowid
    client.post('/login', data={'email': 'adminc@i.it', 'password': 'Passw0rd!'})
    pagina = client.get(f'/import/{iid}/preview')
    assert pagina.status_code == 200
    assert 'TESTO-DETTAGLIO-EMAIL' not in pagina.get_data(as_text=True)


def test_pdf_con_testo_non_verificato_senza_avviso(app, scenario, ia, pdf_verifiche_sintetico):
    # L'avviso riguarda solo i PDF senza testo: il testo lo leggono tutti.
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, CFG_NUOVO)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'completed' and not rec['errori_dettaglio']


# --- import: PDF illeggibile ------------------------------------------------

def test_illeggibile_cloud_via_nativa(app, scenario, ia, pdf_rotto, caplog):
    iid = _esegui_import(app, scenario, pdf_rotto, CFG_BASE)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'completed'
    assert ia.chiamate and all(c['pdf_path'] == pdf_rotto for c in ia.chiamate)
    assert 'PDF illeggibile' in caplog.text and 'lettura diretta' in caplog.text


def test_illeggibile_cloud_via_nativa_fallita(app, scenario, ia, pdf_rotto):
    ia.errore = ValueError('documento non leggibile dal modello')
    iid = _esegui_import(app, scenario, pdf_rotto, CFG_BASE)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'].startswith('PDF illeggibile: ')
    assert 'documento non leggibile dal modello' in rec['errori_dettaglio']


def test_illeggibile_locale_fallisce_senza_chiamate(app, scenario, ia, pdf_rotto):
    iid = _esegui_import(app, scenario, pdf_rotto, CFG_LOCALE)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'].startswith('PDF illeggibile: ')
    assert ia.chiamate == []


CFG_SOLO_TESTO = dict(CFG_BASE, provider='openai', model_import='gpt-3.5-turbo',
                      model_email='gpt-3.5-turbo')


def test_illeggibile_modello_solo_testo_fallisce(app, scenario, ia, pdf_rotto):
    # Nessuna via nativa per un modello che non legge PDF.
    iid = _esegui_import(app, scenario, pdf_rotto, CFG_SOLO_TESTO)
    rec = _ultimo_import(app, iid)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'].startswith('PDF illeggibile: ')
    assert ia.chiamate == []


# --- email -----------------------------------------------------------------

class _Casella:
    def __init__(self, raw):
        self._raw = raw

    def fetch(self, msg_id, parti):
        return 'OK', [(b'1 (BODY[] {1})', self._raw)]


def _email(app, scenario, contenuto_pdf, cfg_ia):
    import email_monitor
    msg = email.message.EmailMessage()
    msg['Subject'] = 'Verbale'
    msg['From'] = 'assistenza@ditta.it'
    msg.set_content('In allegato.')
    msg.add_attachment(contenuto_pdf, maintype='application', subtype='pdf',
                       filename='verbale.pdf')
    uploads_dir = os.path.join(app.config['UPLOADS_PATH'], 'email')
    os.makedirs(uploads_dir, exist_ok=True)
    email_monitor._process_email(
        _Casella(msg.as_bytes()), b'1', scenario['divisione'], cfg_ia,
        uploads_dir, app.config['DATABASE_PATH'], 'casella@i.it',
        app_config={'single_struttura': False}, struttura_id=scenario['struttura'])
    return _ultimo_import(app)


def _byte(percorso):
    with open(percorso, 'rb') as f:
        return f.read()


def test_email_scansionato_solo_testo_in_coda(app, scenario, ia, pdf_scansionato):
    rec = _email(app, scenario, _byte(pdf_scansionato), CFG_LOCALE)
    assert rec['stato'] == 'pending'
    assert rec['errori_dettaglio'] == MESSAGGIO_LLAMA
    assert ia.chiamate == []


def test_email_scansionato_legge_pdf_analizzato(app, scenario, ia, pdf_scansionato):
    rec = _email(app, scenario, _byte(pdf_scansionato), CFG_GEMINI)
    assert rec['tipo_import'] == 'verifica_elettrica'
    assert ia.chiamate and all(c['pdf_path'] for c in ia.chiamate)


def test_email_scansionato_non_verificato_avvisa(app, scenario, ia, pdf_scansionato, caplog):
    rec = _email(app, scenario, _byte(pdf_scansionato), CFG_NUOVO)
    assert rec['tipo_import'] == 'verifica_elettrica'
    assert 'non verificato' in caplog.text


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
    assert 'non verificato' not in (rec['errori_dettaglio'] or '')


def test_errori_con_avviso():
    import email_monitor
    assert email_monitor._errori_con_avviso(None, None) is None
    assert email_monitor._errori_con_avviso('coda', None) == 'coda'
    assert email_monitor._errori_con_avviso(None, 'avviso') == 'avviso'
    assert email_monitor._errori_con_avviso('coda', 'avviso') == 'coda; avviso'


def test_email_illeggibile_cloud_via_nativa(app, scenario, ia, caplog):
    rec = _email(app, scenario, b'%PDF-1.4 rotto', CFG_BASE)
    assert rec['stato'] != 'failed'
    assert rec['tipo_import'] == 'verifica_elettrica'
    assert ia.chiamate and all(c['pdf_path'] for c in ia.chiamate)
    assert 'PDF illeggibile' in caplog.text


def test_email_illeggibile_cloud_via_nativa_fallita(app, scenario, ia):
    ia.errore = ValueError('documento non leggibile dal modello')
    rec = _email(app, scenario, b'%PDF-1.4 rotto', CFG_BASE)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'].startswith('PDF illeggibile: ')


@pytest.mark.parametrize('cfg', [CFG_LOCALE, CFG_SOLO_TESTO], ids=['locale', 'solo_testo'])
def test_email_illeggibile_senza_via_nativa_fallisce(app, scenario, ia, cfg):
    rec = _email(app, scenario, b'%PDF-1.4 rotto', cfg)
    assert rec['stato'] == 'failed'
    assert rec['errori_dettaglio'].startswith('PDF illeggibile: ')
    assert 'lettura diretta' not in rec['errori_dettaglio']
    assert ia.chiamate == []


# --- via testo per i modelli "solo testo" su un PDF con testo ---------------

def test_solo_testo_cloud_riceve_il_testo(ia, pdf_verifiche_sintetico):
    cfg = dict(CFG_BASE, provider='openai', model_import='gpt-3.5-turbo')
    ai_service.analyze_verifiche_from_pdf_document(pdf_verifiche_sintetico, cfg,
                                                   'gpt-3.5-turbo')
    assert ia.chiamate[0]['pdf_path'] is None


# --- budget di analisi e effort ----------------------------------------------

@pytest.mark.parametrize('prov,mod,base,att', [
    ('anthropic', 'claude-sonnet-5-5', 8192, 16000),
    ('anthropic', 'claude-haiku-5-5', 4096, 16000),
    ('anthropic', 'claude-sonnet-4-6', 8192, 8192),
    ('anthropic', 'claude-haiku-4-5-20251001', 4096, 4096),
    ('openai', 'gpt-5-mini', 4096, 16000),
    ('openai', 'o4-mini', 4096, 16000),
    ('openai', 'gpt-4o', 8192, 8192),
    ('gemini', 'gemini-2.5-pro', 4096, 16000),
    ('gemini', 'gemini-2.5-flash', 4096, 4096),
    ('ollama', 'qwq', 4096, 4096),
])
def test_budget_analisi(prov, mod, base, att):
    assert ai_service.budget_analisi(prov, mod, base) == att


def test_analisi_usa_il_budget_del_modello(ia):
    ai_service.analyze_inventory_with_ai('inventario', CFG_BASE, 'claude-sonnet-5-5')
    ai_service.parse_verbale_with_ai('verbale', CFG_BASE, 'claude-haiku-4-5-20251001')
    assert [c['max_tokens'] for c in ia.chiamate] == [16000, 4096]


def test_richiesta_anthropic_effort_low_sui_modelli_che_ragionano():
    _, _, corpo = ai_service._richiesta_anthropic(CFG_BASE, 's', 't', 'claude-sonnet-5-5',
                                                  16000, None)
    assert corpo['output_config'] == {'effort': 'low'}
    assert corpo['max_tokens'] == 16000
    for modello in ('claude-sonnet-4-6', 'claude-haiku-4-5-20251001'):
        _, _, corpo = ai_service._richiesta_anthropic(CFG_BASE, 's', 't', modello, 8192, None)
        assert 'output_config' not in corpo


def test_richiesta_openai_budget_ragionamento():
    budget = ai_service.budget_analisi('openai', 'gpt-5-mini', 4096)
    _, _, corpo = ai_service._richiesta_openai(CFG_BASE, 's', 't', 'gpt-5-mini', budget, None)
    assert corpo['max_completion_tokens'] == 16000
