"""3.0.0 - pipeline di analisi riusabile dalla posta.

- `analizza_import` con `tipo_noto` salta la sola classificazione.
- `_registra_uso_import` con origine 'email'; `_run_import_async` accetta
  `origine`, `tipo_noto` e un `uso` preesistente (riconoscimento + analisi
  finiscono in una sola riga del registro).
- `riabbina_anteprima` aggancia le righe agli apparecchi creati dopo l'analisi.
- Helper di ai_service: intestazione, prima pagina, riconoscimento.

L'AI e' sempre sostituita: nessuna rete.
"""
import json
import os
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

import ai_service
import import_bp
from ai_service import RispostaIA, UsoIA

CFG = {
    'provider': 'anthropic', 'api_key': 'sk-ant-finta', 'gemini_api_key': '',
    'openai_api_key': '', 'model_import': 'modello-import',
    'model_email': 'modello-email', 'local_base_url': '', 'local_model': '',
    'local_url_allowlist': [],
}
CFG_PRINCIPALE = dict(CFG, usa_principale=True)

VERIFICA_JSON = ('[{"matricola": "SN-TEST-1", "data_verifica": "2026-01-10", '
                 '"esito": "positivo"}, {"matricola": "SN-TEST-2", '
                 '"data_verifica": "2026-01-11", "esito": "positivo"}]')


def _esplode(*a, **k):
    raise AssertionError('la classificazione non doveva essere chiamata')


@pytest.fixture
def scenario(app):
    from models import execute
    with app.app_context():
        s = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica E','IE',1)").lastrowid
        d = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div E','DVE',?)",
                    (s,)).lastrowid
        u = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('admine@i.it',?,'A','E','admin',?,0)",
            (generate_password_hash('Passw0rd!'), s)).lastrowid
    return {'struttura': s, 'divisione': d, 'utente': u}


def _conn(app):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    return conn


def _nuovo_import(app, scenario, percorso):
    from models import execute
    with app.app_context():
        return execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
            "struttura_id, stato, imported_by) VALUES ('inventario', ?, ?, ?, ?, 'processing', ?)",
            (os.path.basename(percorso), percorso, scenario['divisione'],
             scenario['struttura'], scenario['utente'])).lastrowid


def _csv(tmp_path, testo='matricola;esito\nSN-TEST-1;ok\n'):
    f = tmp_path / 'doc.csv'
    f.write_text(testo, encoding='utf-8')
    return str(f)


def _analizza(app, scenario, f, iid, **extra):
    with app.app_context():
        import_bp.analizza_import(
            iid, f, 'csv', 'doc.csv', 'doc.csv', scenario['divisione'], CFG, 'ts',
            scenario['utente'], '127.0.0.1', app.config['UPLOADS_PATH'],
            scenario['struttura'], UsoIA(), **extra)


def test_tipo_noto_salta_la_classificazione(app, scenario, tmp_path, monkeypatch):
    monkeypatch.setattr(ai_service, 'classify_document_type', _esplode)
    monkeypatch.setattr(ai_service, 'classify_document_type_from_pdf', _esplode)
    monkeypatch.setattr(ai_service, 'analyze_verifiche_with_ai',
                        lambda *a, **k: (json.loads(VERIFICA_JSON), VERIFICA_JSON))
    f = _csv(tmp_path)
    iid = _nuovo_import(app, scenario, f)
    _analizza(app, scenario, f, iid, tipo_noto='verifica_elettrica')
    conn = _conn(app)
    rec = conn.execute('SELECT tipo_import, stato FROM import_history WHERE id=?', (iid,)).fetchone()
    n = conn.execute('SELECT COUNT(*) FROM import_preview WHERE import_id=?', (iid,)).fetchone()[0]
    conn.close()
    assert rec['tipo_import'] == 'verifica_elettrica' and rec['stato'] == 'completed' and n == 2


def test_tipo_noto_assente_classifica_come_oggi(app, scenario, tmp_path, monkeypatch):
    chiamate = []

    def classifica(*a, **k):
        chiamate.append(1)
        return 'verifica_elettrica'
    monkeypatch.setattr(ai_service, 'classify_document_type', classifica)
    monkeypatch.setattr(ai_service, 'analyze_verifiche_with_ai',
                        lambda *a, **k: (json.loads(VERIFICA_JSON), VERIFICA_JSON))
    f = _csv(tmp_path)
    iid = _nuovo_import(app, scenario, f)
    _analizza(app, scenario, f, iid)
    assert chiamate == [1]


def test_registro_uso_con_origine_email(app, scenario, tmp_path):
    uso = UsoIA()
    uso.aggiungi(RispostaIA('x', 10, 5, 'end_turn', False))
    f = _csv(tmp_path)
    iid = _nuovo_import(app, scenario, f)
    with app.app_context():
        import_bp._registra_uso_import(
            CFG_PRINCIPALE, uso, iid, f, 'csv', scenario['struttura'],
            scenario['divisione'], scenario['utente'], origine='email')
    conn = _conn(app)
    righe = conn.execute('SELECT * FROM uso_ia_principale').fetchall()
    conn.close()
    assert len(righe) == 1 and righe[0]['origine'] == 'email'


def test_run_import_async_accumula_uso_preesistente(app, scenario, tmp_path, monkeypatch):
    """Riconoscimento + analisi: una sola riga, token sommati, origine email."""
    def chiamata(cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        return RispostaIA(VERIFICA_JSON, 100, 20, 'end_turn', False)
    monkeypatch.setattr(ai_service, '_chiama_ia', chiamata)
    monkeypatch.setattr(ai_service, 'classify_document_type', _esplode)
    uso = UsoIA()
    uso.aggiungi(RispostaIA('x', 10, 5, 'end_turn', False))   # riconoscimento
    f = _csv(tmp_path)
    iid = _nuovo_import(app, scenario, f)
    import_bp._run_import_async(
        app, iid, f, 'csv', 'doc.csv', 'doc.csv', scenario['divisione'],
        CFG_PRINCIPALE, 'ts', scenario['utente'], '127.0.0.1',
        app.config['UPLOADS_PATH'], scenario['struttura'],
        uso=uso, origine='email', tipo_noto='verifica_elettrica')
    conn = _conn(app)
    righe = conn.execute('SELECT * FROM uso_ia_principale').fetchall()
    stato = conn.execute('SELECT stato FROM import_history WHERE id=?', (iid,)).fetchone()[0]
    conn.close()
    assert stato == 'completed'
    assert len(righe) == 1 and righe[0]['origine'] == 'email'
    assert (righe[0]['token_input'], righe[0]['token_output']) == (110, 25)


def _preview(app, scenario, f, righe):
    from models import execute
    iid = _nuovo_import(app, scenario, f)
    with app.app_context():
        for i, dati in enumerate(righe, 1):
            execute("INSERT INTO import_preview (import_id, riga_numero, dati_estratti, "
                    "match_confidence, stato) VALUES (?,?,?,0,'pending')",
                    (iid, i, json.dumps(dati)))
    return iid


def test_riabbina_anteprima_aggancia_apparecchi_nuovi(app, scenario, tmp_path):
    from models import execute
    iid = _preview(app, scenario, _csv(tmp_path), [{'matricola': 'SN-X'}])
    with app.app_context():
        nuovo = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
            "VALUES (?,?,'SN-X','ACME','P1','funzionante')",
            (scenario['divisione'], scenario['struttura'])).lastrowid
        assert import_bp.riabbina_anteprima(iid, scenario['struttura']) == 0
    conn = _conn(app)
    riga = conn.execute('SELECT * FROM import_preview WHERE import_id=?', (iid,)).fetchone()
    conn.close()
    assert riga['apparecchio_match_id'] == nuovo and riga['match_confidence'] == 1.0


def test_riabbina_ignora_le_righe_con_errore(app, scenario, tmp_path):
    iid = _preview(app, scenario, _csv(tmp_path),
                   [{'matricola': 'SN-Y'}, {'matricola': '', '_errore': 'pagina illeggibile'}])
    with app.app_context():
        assert import_bp.riabbina_anteprima(iid, scenario['struttura']) == 1


def test_intestazione_csv_prime_righe(tmp_path):
    f = tmp_path / 'lungo.csv'
    f.write_text('\n'.join(f'riga {i}\tx' for i in range(100)), encoding='utf-8')
    testo = ai_service.intestazione_documento(str(f), 'csv')
    assert 'riga 39' in testo and 'riga 40' not in testo


def test_intestazione_pdf_prima_pagina(pdf_verifiche_sintetico):
    testo = ai_service.intestazione_documento(pdf_verifiche_sintetico, 'pdf')
    assert 'INV-0001' in testo and 'INV-0002' not in testo


def test_intestazione_pdf_illeggibile_e_vuota(tmp_path):
    f = tmp_path / 'rotto.pdf'
    f.write_bytes(b'non un pdf')
    assert ai_service.intestazione_documento(str(f), 'pdf') == ''


def test_prima_pagina_pdf_scrive_una_pagina(pdf_verifiche_sintetico, tmp_path):
    out = ai_service.prima_pagina_pdf(pdf_verifiche_sintetico, str(tmp_path))
    assert ai_service.get_pdf_page_count(out) == 1


def test_riconosci_documento_usa_model_email_e_conta_uso(monkeypatch):
    visti = []

    def chiamata(cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        visti.append(modello)
        return RispostaIA('{"x": 1}', 10, 5, 'end_turn', False)
    monkeypatch.setattr(ai_service, '_chiama_ia', chiamata)
    uso = UsoIA()
    testo = ai_service.riconosci_documento(CFG, 'sistema', 'testo', uso=uso)
    assert testo == '{"x": 1}' and visti == ['modello-email']
    assert uso.chiamate == 1 and uso.token_input == 10
