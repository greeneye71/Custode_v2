"""2.9.1 - registro d'uso del provider IA principale (`uso_ia_principale`).

- Una riga per analisi (documento), solo quando paga il deployment
  (`cfg_ia['usa_principale']`): token sommati lungo l'analisi, classificazione
  compresa; pagine del PDF o 1 per Excel/CSV.
- Il registro non blocca mai l'import ne' l'email.
- Schema 291: tabella in `schema_ia.py`, stessa DDL di `schema.sql`, portata
  da `models.apply_schema_updates()` e da `migrate.py` v2.9.1.

L'AI e' sempre sostituita: `ai_service._chiama_ia` finto, nessuna rete.
"""
import email.message
import os
import re
import shutil
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

import ai_service
from ai_service import RispostaIA
from schema_ia import SCHEMA_VERSION_CORRENTE, SCHEMA_VERSION_IA

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CFG_PRINCIPALE = {
    'provider': 'anthropic', 'api_key': 'sk-ant-finta', 'gemini_api_key': '',
    'openai_api_key': '', 'model_import': 'modello-import',
    'model_email': 'modello-email', 'local_base_url': '', 'local_model': '',
    'local_url_allowlist': [], 'usa_principale': True,
}
CFG_PROPRIA = dict(CFG_PRINCIPALE, usa_principale=False)

VERIFICA_JSON = ('[{"matricola": "SN-TEST-1", "data_verifica": "2026-01-10", '
                 '"esito": "positivo"}]')
INVENTARIO_JSON = ('[{"descrizione": "Pulsossimetro", "marca": "ACME", '
                   '"modello": "Pulsar 1", "matricola": "SN-TEST-1"}]')

COLONNE = {'id', 'struttura_id', 'divisione_id', 'utente_id', 'import_id', 'origine',
           'provider', 'modello', 'pagine', 'token_input', 'token_output', 'creato_il'}


class IAFinta:
    """Classificazione -> `tipo`, analisi -> `analisi`; ogni risposta
    riporta `token` (100 in ingresso, 20 in uscita di default)."""

    def __init__(self, tipo='verifica_elettrica', analisi=VERIFICA_JSON, token=(100, 20)):
        self.tipo, self.analisi, self.token = tipo, analisi, token
        self.chiamate = []

    def __call__(self, cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        classifica = sistema in (ai_service.CLASSIFICATION_SYSTEM_PROMPT,
                                 ai_service._ISTRUZIONE_CLASSIFICA_EMAIL)
        self.chiamate.append({'classifica': classifica, 'modello': modello})
        testo = self.tipo if classifica else self.analisi
        return RispostaIA(testo, self.token[0], self.token[1], 'end_turn', False)


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


@pytest.fixture
def scenario(app):
    from models import execute
    with app.app_context():
        s = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica R','IR',1)").lastrowid
        d = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div R','DVR',?)",
                    (s,)).lastrowid
        u = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('adminr@i.it',?,'A','R','admin',?,0)",
            (generate_password_hash('Passw0rd!'), s)).lastrowid
    return {'struttura': s, 'divisione': d, 'utente': u}


def _connessione(app):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    return conn


def _righe(app):
    conn = _connessione(app)
    try:
        return conn.execute('SELECT * FROM uso_ia_principale ORDER BY id').fetchall()
    finally:
        conn.close()


def _stato_import(app, iid):
    conn = _connessione(app)
    try:
        return conn.execute('SELECT stato FROM import_history WHERE id=?', (iid,)).fetchone()[0]
    finally:
        conn.close()


def _esegui_import(app, scenario, percorso, ext, cfg_ia=CFG_PRINCIPALE):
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
        app.config['UPLOADS_PATH'], scenario['struttura'])
    return iid


def _excel(percorso, righe):
    from openpyxl import Workbook
    wb = Workbook()
    for riga in righe:
        wb.active.append(riga)
    wb.save(percorso)
    return str(percorso)


# --- schema ----------------------------------------------------------------

def test_user_version_291(app):
    import models
    with app.app_context():
        db = models.get_db()
        assert SCHEMA_VERSION_IA == 291
        assert db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION_CORRENTE


def test_tabella_e_colonne(app):
    import models
    with app.app_context():
        cols = {r[1] for r in models.get_db().execute('PRAGMA table_info(uso_ia_principale)')}
    assert cols == COLONNE


def test_versione_non_sale_senza_la_tabella(app):
    """Il gate 291 guarda colonna *e* tabella: senza tabella resta 271."""
    import models
    import schema_ia
    with app.app_context():
        db = models.get_db()
        db.execute('DROP TABLE uso_ia_principale')
        db.execute('PRAGMA user_version = 271')
        db.commit()
        assert not schema_ia.tabelle_ia_presenti(db)
        # La tabella torna a ogni avvio: qui si impedisce di ricrearla.
        originale = models.crea_tabelle_ia
        models.crea_tabelle_ia = lambda conn: None
        try:
            models.apply_schema_updates()
        finally:
            models.crea_tabelle_ia = originale
        assert db.execute('PRAGMA user_version').fetchone()[0] == 271
        models.apply_schema_updates()
        assert db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION_CORRENTE


def _normalizza(sql):
    return re.sub(r'\s+', ' ', sql or '').strip()


def _oggetti_uso(conn):
    return {nome: _normalizza(sql) for nome, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL "
        "AND tbl_name = 'uso_ia_principale'")}


def test_schema_sql_e_schema_ia_coincidono():
    """Installazione nuova (schema.sql) e migrata (schema_ia) uguali."""
    import schema_ia
    conn = sqlite3.connect(':memory:')
    with open(os.path.join(RADICE, 'schema.sql'), encoding='utf-8') as f:
        conn.executescript(f.read())
    da_file = _oggetti_uso(conn)
    assert 'uso_ia_principale' in da_file
    # schema.sql non dichiara piu' la versione: la alza apply_schema_updates()
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 0
    conn.execute('DROP TABLE uso_ia_principale')
    schema_ia.crea_tabelle_ia(conn)
    assert _oggetti_uso(conn) == da_file
    conn.close()


def test_migrate_porta_a_291(tmp_path):
    import migrate
    import schema_ia
    percorso = str(tmp_path / 'v271.sqlite')
    conn = sqlite3.connect(percorso)
    with open(os.path.join(RADICE, 'schema.sql'), encoding='utf-8') as f:
        testo = f.read()
    # Riporta il database allo stato di una 2.9.0: strutture senza la colonna
    # (DROP COLUMN non regge il commento nel CREATE TABLE), niente registro.
    testo, n = re.subn(r',\s*(?:--[^\n]*\n\s*)*ia_principale_consentita[^\n]*', '', testo)
    assert n == 1
    conn.executescript(testo)
    conn.execute('DROP TABLE uso_ia_principale')
    conn.execute('PRAGMA user_version = 271')
    conn.commit()

    _, _, pendenti = migrate.analyze(conn)
    assert [m.id for m in pendenti] == ['v2.9.1']
    assert migrate.apply_all(conn, percorso, {}, pendenti)
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 291
    assert schema_ia.tabelle_ia_presenti(conn)
    versione, _, pendenti = migrate.analyze(conn)
    assert versione == 'v3.1.0 (ultima)' and pendenti == []
    conn.close()


def test_backup_alla_versione_corrente_accettato(app, tmp_path):
    import backup_service
    for versione, accettato in ((SCHEMA_VERSION_CORRENTE, True),
                                 (SCHEMA_VERSION_CORRENTE + 1, False)):
        copia = tmp_path / f'b{versione}.sqlite'
        shutil.copy2(app.config['DATABASE_PATH'], copia)
        conn = sqlite3.connect(str(copia))
        conn.execute(f'PRAGMA user_version = {versione}')
        conn.commit()
        conn.close()
        problemi = backup_service.verifica_database(str(copia))
        if accettato:
            assert problemi == []
        else:
            assert any('recente' in p for p in problemi)


# --- scrittura dall'import -------------------------------------------------

def test_riga_con_pagine_e_token(app, scenario, ia, pdf_verifiche_sintetico):
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf')
    assert _stato_import(app, iid) == 'completed'
    # una classificazione (il testo ha una sola parola chiave) + 3 pagine
    assert sum(1 for c in ia.chiamate if c['classifica']) == 1
    assert len(ia.chiamate) == 4
    r = _righe(app)
    assert len(r) == 1
    riga = r[0]
    assert riga['pagine'] == 3 and riga['token_input'] == 400 and riga['token_output'] == 80
    assert riga['origine'] == 'import' and riga['modello'] == CFG_PRINCIPALE['model_import']
    assert riga['import_id'] == iid and riga['provider'] == 'anthropic'
    assert (riga['struttura_id'], riga['divisione_id'], riga['utente_id']) == (
        scenario['struttura'], scenario['divisione'], scenario['utente'])
    assert riga['creato_il']


def test_excel_una_pagina(app, scenario, ia, tmp_path):
    ia.analisi = INVENTARIO_JSON
    percorso = _excel(tmp_path / 'inv.xlsx',
                      [['Inventario apparecchi'], ['Pulsossimetro', 'ACME', 'Pulsar 1', 'SN-TEST-1']])
    iid = _esegui_import(app, scenario, percorso, 'xlsx')
    assert _stato_import(app, iid) == 'completed'
    r = _righe(app)
    assert len(r) == 1 and r[0]['pagine'] == 1
    assert (r[0]['token_input'], r[0]['token_output']) == (100 * len(ia.chiamate),
                                                          20 * len(ia.chiamate))


CFG_LOCALE_PRINCIPALE = dict(CFG_PRINCIPALE, provider='ollama',
                             local_base_url='http://127.0.0.1:11434',
                             local_model='llama-locale')


def test_import_locale_registra_il_modello_locale(app, scenario, ia, tmp_path):
    """M1: con un provider locale la chiamata va a local_model, ed e' quello
    il modello che il registro deve riportare."""
    ia.analisi = INVENTARIO_JSON
    percorso = _excel(tmp_path / 'inv.xlsx',
                      [['Inventario apparecchi'], ['Pulsossimetro', 'ACME', 'Pulsar 1', 'SN-TEST-1']])
    _esegui_import(app, scenario, percorso, 'xlsx', cfg_ia=CFG_LOCALE_PRINCIPALE)
    r = _righe(app)
    assert len(r) == 1
    assert (r[0]['provider'], r[0]['modello']) == ('ollama', 'llama-locale')


def test_chiave_propria_nessuna_riga(app, scenario, ia, pdf_verifiche_sintetico):
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf', cfg_ia=CFG_PROPRIA)
    assert _stato_import(app, iid) == 'completed'
    assert ia.chiamate
    assert _righe(app) == []


def test_token_none_restano_null(app, scenario, ia, pdf_verifiche_sintetico):
    ia.token = (None, None)
    _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf')
    riga = _righe(app)[0]
    assert riga['token_input'] is None and riga['token_output'] is None
    assert riga['pagine'] == 3


def test_analisi_non_partita_nessuna_riga(app, scenario, ia, tmp_path):
    """PDF illeggibile con un provider locale (principale anch'esso): nessuna
    chiamata, nessuna riga. Con un provider cloud il PDF andrebbe al modello
    per la via nativa, e la chiamata ci sarebbe."""
    rotto = tmp_path / 'rotto.pdf'
    rotto.write_bytes(b'%PDF-1.4 rotto')
    locale = dict(CFG_PRINCIPALE, provider='ollama',
                  local_base_url='http://127.0.0.1:11434', local_model='llama3')
    iid = _esegui_import(app, scenario, str(rotto), 'pdf', cfg_ia=locale)
    assert _stato_import(app, iid) == 'failed'
    assert ia.chiamate == [] and _righe(app) == []


def test_analisi_fallita_dopo_le_chiamate_registrata(app, scenario, ia, tmp_path):
    """Le chiamate fatte sono state pagate anche se l'import finisce
    'failed' (qui: nessun apparecchio nella risposta)."""
    ia.analisi = '[]'
    percorso = _excel(tmp_path / 'inv.xlsx', [['Inventario apparecchi'], ['niente']])
    iid = _esegui_import(app, scenario, percorso, 'xlsx')
    assert _stato_import(app, iid) == 'failed'
    r = _righe(app)
    assert len(r) == 1 and r[0]['import_id'] == iid


def test_registro_che_fallisce_non_blocca_import(app, scenario, ia, pdf_verifiche_sintetico,
                                                 monkeypatch, caplog):
    import models

    def rotto(*a, **k):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(models, '_inserisci_uso', rotto)
    iid = _esegui_import(app, scenario, pdf_verifiche_sintetico, 'pdf')
    assert _stato_import(app, iid) == 'completed'
    assert 'registro uso IA' in caplog.text
    assert 'sk-ant-finta' not in caplog.text


def test_registra_uso_non_rilancia_mai(app, caplog):
    """Struttura inesistente: la FK rifiuta, la funzione logga e torna."""
    import models
    uso = ai_service.UsoIA()
    uso.aggiungi(RispostaIA('x', 1, 1, 'end_turn', False))
    models.registra_uso_principale(99999, None, None, None, 'import', 'anthropic', 'm', 1, uso,
                                   db_path=app.config['DATABASE_PATH'])
    assert _righe(app) == []
    assert 'registro uso IA' in caplog.text


# --- scrittura dall'email --------------------------------------------------

class _Casella:
    def __init__(self, raw):
        self._raw = raw

    def fetch(self, msg_id, parti):
        return 'OK', [(b'1 (BODY[] {1})', self._raw)]


def _processa_email(app, scenario, percorso_pdf, cfg_ia):
    import email_monitor
    msg = email.message.EmailMessage()
    msg['Subject'] = 'Verifica'
    msg['From'] = 'assistenza@ditta.it'
    msg.set_content('In allegato.')
    with open(percorso_pdf, 'rb') as f:
        msg.add_attachment(f.read(), maintype='application', subtype='pdf',
                           filename='verifica.pdf')
    uploads_dir = os.path.join(app.config['UPLOADS_PATH'], 'email')
    os.makedirs(uploads_dir, exist_ok=True)
    email_monitor._process_email(
        _Casella(msg.as_bytes()), b'1', None, cfg_ia,
        uploads_dir, app.config['DATABASE_PATH'], 'casella@i.it',
        app_config={'single_struttura': False}, struttura_id=scenario['struttura'])


def test_email_riga_senza_divisione_utente(app, scenario, ia, pdf_verifiche_sintetico):
    _processa_email(app, scenario, pdf_verifiche_sintetico, CFG_PRINCIPALE)
    r = _righe(app)
    assert len(r) == 1
    riga = r[0]
    assert (riga['origine'], riga['divisione_id'], riga['utente_id']) == ('email', None, None)
    assert riga['struttura_id'] == scenario['struttura']
    assert riga['modello'] == CFG_PRINCIPALE['model_email']
    assert riga['pagine'] == 3
    # classificazione + analisi del documento intero
    assert (riga['token_input'], riga['token_output']) == (200, 40)
    conn = _connessione(app)
    try:
        ultimo = conn.execute('SELECT id FROM import_history ORDER BY id DESC LIMIT 1').fetchone()[0]
    finally:
        conn.close()
    assert riga['import_id'] == ultimo


def test_email_chiave_propria_nessuna_riga(app, scenario, ia, pdf_verifiche_sintetico):
    _processa_email(app, scenario, pdf_verifiche_sintetico, CFG_PROPRIA)
    assert ia.chiamate and _righe(app) == []


def test_email_locale_registra_il_modello_locale(app, scenario, ia, pdf_verifiche_sintetico):
    """M1, lato posta: il registro riporta local_model, non model_email."""
    _processa_email(app, scenario, pdf_verifiche_sintetico, CFG_LOCALE_PRINCIPALE)
    r = _righe(app)
    assert len(r) == 1
    assert (r[0]['provider'], r[0]['modello']) == ('ollama', 'llama-locale')


# --- ciclo di vita ---------------------------------------------------------

def test_cancellazione_struttura_porta_via_il_registro(app, scenario):
    import struttura_service
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.execute('PRAGMA foreign_keys = ON')
    try:
        conn.execute("INSERT INTO uso_ia_principale (struttura_id, divisione_id, utente_id, "
                     "origine, provider, modello, pagine) VALUES (?, ?, ?, 'import', 'a', 'm', 1)",
                     (scenario['struttura'], scenario['divisione'], scenario['utente']))
        conn.commit()
        struttura_service.rimuovi_strutture(conn, [scenario['struttura']])
        conn.commit()
        assert conn.execute('SELECT COUNT(*) FROM uso_ia_principale').fetchone()[0] == 0
    finally:
        conn.close()


def test_registro_non_esce_con_l_archivio_della_struttura():
    """E' un dato del deployment (chi paga), non della struttura."""
    import struttura_service
    assert 'uso_ia_principale' in struttura_service.TABELLE_DEPLOYMENT_SORGENTE


def test_ia_principale_consentita_struttura_inesistente_e_falso(app):
    """La politica fallisce chiusa."""
    import models
    with app.app_context():
        assert models.ia_principale_consentita(99999) is False
