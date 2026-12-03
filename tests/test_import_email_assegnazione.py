"""Import email senza struttura: assegnazione, struttura nuova, divisione (3.0.0).

L'analisi gira in modo sincrono (`coda_import.avvia` sostituito) e l'IA e'
finta: nessuna chiamata esce dal processo.
"""
import json
import os
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

import ai_service
import coda_import
from ai_service import MESSAGGIO_PRINCIPALE_NON_CONSENTITO, RispostaIA

CSV = ("Studio Nuovo - inventario\n"
       "descrizione,marca,modello,matricola\n"
       "Monitor,ACME,M1,N-200\n")
INVENTARIO = [{'descrizione': 'Monitor', 'marca': 'ACME', 'modello': 'M1',
               'matricola': 'N-200'}]
DATI_LETTI = {'denominazione': 'Studio Nuovo', 'indirizzo': 'Via Roma 1',
              'citta': 'Bergamo', 'partita_iva': '01234567890'}


def entra(client, email):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


def _avvia_sincrono(struttura_id, target, args=(), nome=None):
    try:
        target(*args)
    finally:
        coda_import.rilascia(struttura_id)


@pytest.fixture
def amb(app, monkeypatch):
    from models import execute

    def _ia(cfg_ia, sistema, testo_utente, *, modello, max_tokens, pdf_path=None,
            timeout=None):
        assert sistema == ai_service.INVENTORY_SYSTEM_PROMPT
        return RispostaIA(json.dumps(INVENTARIO), 100, 20, 'end_turn', False)

    monkeypatch.setattr(ai_service, '_chiama_ia', _ia)
    monkeypatch.setattr(coda_import, 'avvia', _avvia_sincrono)
    app.config['APP_CONFIG'].update({
        'default_ai_provider': 'anthropic',
        'default_anthropic_api_key': 'chiave-finta-di-test',
        'default_ai_email_model': 'claude-test-email',
        'default_ai_import_model': 'claude-test-import',
    })
    coda_import.azzera()
    pw = generate_password_hash('Passw0rd!')
    with app.app_context():
        alfa = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Ospedale Alfa','ALFA',1)").lastrowid
        a1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A1','A1',?)",
                     (alfa,)).lastrowid
        beta = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Clinica Beta','BETA',1)").lastrowid
        b1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('B1','B1',?)",
                     (beta,)).lastrowid
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tec@ditta.it',?,'Tino','Tecnico','tecnico',0)", (pw,)).lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                (tec, alfa))
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
                "primo_accesso) VALUES ('admin@alfa.it',?,'A','A','admin',?,0)", (pw, alfa))
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('super@sys.it',?,'S','S','superadmin',0)", (pw,))
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
                "primo_accesso) VALUES ('admin@beta.it',?,'A','B','admin',?,0)", (pw, beta))
        ute = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
            "primo_accesso) VALUES ('utente@alfa.it',?,'U','A','utente',?,0)",
            (pw, alfa)).lastrowid
        execute("INSERT INTO utenti_divisioni (utente_id,divisione_id,ruolo_divisione) "
                "VALUES (?,?,'utente')", (ute, a1))
    yield {'alfa': alfa, 'a1': a1, 'beta': beta, 'b1': b1, 'tec': tec}
    coda_import.azzera()


def _import(app, amb, struttura=None, divisione=None, stato='pending', errori=None,
            dati_letti=None, motivo='nessuna struttura corrisponde', proposta=None,
            tipo='inventario'):
    """Un import email con il suo file sotto uploads; restituisce l'id."""
    from models import execute
    uploads = app.config['UPLOADS_PATH']
    if struttura is None:
        cartella, relativo = os.path.join(uploads, 'email_senza_struttura'), \
            'email_senza_struttura/inv.csv'
    else:
        cartella = os.path.join(uploads, 'strutture', str(struttura), 'import')
        relativo = f'strutture/{struttura}/import/inv.csv'
    os.makedirs(cartella, exist_ok=True)
    with open(os.path.join(cartella, 'inv.csv'), 'w', encoding='utf-8') as f:
        f.write(CSV)
    ric = {'struttura_id': proposta, 'divisione_id': None, 'sicurezza_struttura': 'bassa',
           'sicurezza_divisione': 'bassa', 'tipo': 'inventario', 'motivo': motivo,
           'dati_letti': DATI_LETTI if dati_letti is None else dati_letti}
    with app.app_context():
        return execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, tipo_documento, "
            "divisione_id, struttura_id, email_from, email_subject, stato, errori_dettaglio, "
            "imported_by, riconoscimento) VALUES (?,'inv.csv',?,'csv',?,?,"
            "'tec@ditta.it','Inventario',?,?,?,?)",
            (tipo, relativo, divisione, struttura, stato, errori, amb['tec'],
             json.dumps(ric))).lastrowid


def _q(app, sql, params=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _rec(app, iid):
    return _q(app, "SELECT * FROM import_history WHERE id = ?", (iid,))[0]


def _n_preview(app, iid):
    return _q(app, "SELECT COUNT(*) n FROM import_preview WHERE import_id = ?", (iid,))[0]['n']


# ---------------------------------------------------------------------------


def test_admin_non_vede_import_senza_struttura(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'admin@alfa.it')
    pagina = client.get(f'/import/{iid}/preview', follow_redirects=True).get_data(as_text=True)
    assert 'Import non trovato.' in pagina
    client.post(f'/import/{iid}/assegna-struttura',
                data={'struttura_id': amb['alfa'], 'divisione_id': amb['a1']})
    assert _rec(app, iid)['struttura_id'] is None


def test_tecnico_non_assegna_import_senza_struttura(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'tec@ditta.it')
    pagina = client.get(f'/import/{iid}/preview', follow_redirects=True).get_data(as_text=True)
    assert 'Import non trovato.' in pagina
    client.post(f'/import/{iid}/assegna-struttura',
                data={'struttura_id': amb['alfa'], 'divisione_id': amb['a1']})
    rec = _rec(app, iid)
    assert rec['struttura_id'] is None and rec['filepath'].startswith('email_senza_struttura/')


def test_superadmin_vede_il_riquadro_con_testi_escapati(client, app, amb):
    iid = _import(app, amb, motivo='<script>alert(1)</script>')
    entra(client, 'super@sys.it')
    pagina = client.get(f'/import/{iid}/preview').get_data(as_text=True)
    assert 'Struttura da assegnare' in pagina
    assert f'/strutture/nuova?da_import={iid}' in pagina
    assert '<script>alert(1)</script>' not in pagina
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in pagina
    assert 'Ospedale Alfa' in pagina and 'Clinica Beta' in pagina


def test_superadmin_assegna_struttura_esistente_e_parte_l_analisi(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'super@sys.it')
    risposta = client.post(f'/import/{iid}/assegna-struttura',
                           data={'struttura_id': amb['alfa'], 'divisione_id': amb['a1']})
    assert f'/import/{iid}/attendi' in risposta.headers['Location']
    rec = _rec(app, iid)
    alfa = amb['alfa']
    assert rec['struttura_id'] == alfa and rec['divisione_id'] == amb['a1']
    assert rec['filepath'].startswith(f'strutture/{alfa}/import/')
    uploads = app.config['UPLOADS_PATH']
    assert os.path.isfile(os.path.join(uploads, rec['filepath']))
    assert not os.listdir(os.path.join(uploads, 'email_senza_struttura'))
    assert rec['stato'] == 'completed' and rec['completed_at'] is None
    assert rec['conferma_automatica'] == 0 and _n_preview(app, iid) == 1
    uso = _q(app, "SELECT * FROM uso_ia_principale WHERE import_id = ?", (iid,))
    assert len(uso) == 1 and uso[0]['origine'] == 'email'
    log = _q(app, "SELECT * FROM log_attivita WHERE azione = 'import_assegnato'")
    assert len(log) == 1 and log[0]['struttura_id'] == alfa and log[0]['entita_id'] == iid


def test_assegna_divisione_di_altra_struttura_rifiutata(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'super@sys.it')
    pagina = client.post(f'/import/{iid}/assegna-struttura',
                         data={'struttura_id': amb['alfa'], 'divisione_id': amb['b1']},
                         follow_redirects=True).get_data(as_text=True)
    assert 'Divisione non valida' in pagina
    rec = _rec(app, iid)
    assert rec['struttura_id'] is None and rec['filepath'].startswith('email_senza_struttura/')
    assert rec['stato'] == 'pending'


def test_assegna_divisione_disattivata_rifiutata(client, app, amb):
    from models import execute
    with app.app_context():
        execute("UPDATE divisioni SET attiva = 0 WHERE id = ?", (amb['a1'],))
    iid = _import(app, amb)
    entra(client, 'super@sys.it')
    client.post(f'/import/{iid}/assegna-struttura',
                data={'struttura_id': amb['alfa'], 'divisione_id': amb['a1']})
    assert _rec(app, iid)['struttura_id'] is None


def test_form_nuova_struttura_precompilato(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'super@sys.it')
    pagina = client.get(f'/strutture/nuova?da_import={iid}').get_data(as_text=True)
    assert 'Studio Nuovo' in pagina and '01234567890' in pagina
    assert 'Via Roma 1, Bergamo' in pagina
    assert f'value="{iid}"' in pagina


def test_form_nuova_struttura_precompilato_escapato(client, app, amb):
    iid = _import(app, amb, dati_letti={'denominazione': 'Studio "><b>x</b>'})
    entra(client, 'super@sys.it')
    pagina = client.get(f'/strutture/nuova?da_import={iid}').get_data(as_text=True)
    assert '"><b>x</b>' not in pagina
    assert '&#34;&gt;&lt;b&gt;x&lt;/b&gt;' in pagina or '&quot;&gt;&lt;b&gt;' in pagina


def test_tecnico_non_usa_da_import(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'tec@ditta.it')
    pagina = client.get(f'/strutture/nuova?da_import={iid}').get_data(as_text=True)
    assert 'Studio Nuovo' not in pagina and f'value="{iid}"' not in pagina


def test_creazione_struttura_da_import_prosegue(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'super@sys.it')
    risposta = client.post('/strutture/nuova', data={
        'nome': 'Studio Nuovo', 'tipo': 'ambulatorio', 'da_import': iid})
    assert f'/import/{iid}/attendi' in risposta.headers['Location']
    nuova = _q(app, "SELECT id FROM strutture WHERE nome = 'Studio Nuovo'")[0]['id']
    predefinita = _q(app, "SELECT id FROM divisioni WHERE struttura_id = ?", (nuova,))
    assert len(predefinita) == 1
    rec = _rec(app, iid)
    assert rec['struttura_id'] == nuova and rec['divisione_id'] == predefinita[0]['id']
    assert rec['filepath'].startswith(f'strutture/{nuova}/import/')
    assert _n_preview(app, iid) > 0 and rec['completed_at'] is None


def test_tecnico_crea_struttura_senza_toccare_l_import(client, app, amb):
    iid = _import(app, amb)
    entra(client, 'tec@ditta.it')
    client.post('/strutture/nuova', data={'nome': 'Studio Tecnico', 'da_import': iid})
    assert _q(app, "SELECT id FROM strutture WHERE nome = 'Studio Tecnico'")
    assert _rec(app, iid)['struttura_id'] is None


def test_scelta_divisione_per_inventario_senza_divisione(client, app, amb):
    iid = _import(app, amb, struttura=amb['alfa'], stato='completed')
    entra(client, 'admin@alfa.it')
    pagina = client.get(f'/import/{iid}/preview').get_data(as_text=True)
    assert f'/import/{iid}/divisione' in pagina
    client.post(f'/import/{iid}/divisione', data={'divisione_id': amb['b1']})
    assert _rec(app, iid)['divisione_id'] is None
    client.post(f'/import/{iid}/divisione', data={'divisione_id': amb['a1']})
    assert _rec(app, iid)['divisione_id'] == amb['a1']


def test_avvia_analisi_con_coda_piena_avvisa(client, app, amb, monkeypatch):
    iid = _import(app, amb, struttura=amb['alfa'], divisione=amb['a1'],
                  errori='qualcosa')
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: False)
    entra(client, 'admin@alfa.it')
    pagina = client.post(f'/import/{iid}/avvia-analisi',
                         follow_redirects=True).get_data(as_text=True)
    rec = _rec(app, iid)
    assert 'troppe analisi' in pagina and rec['stato'] == 'pending'
    assert rec['errori_dettaglio'] == 'Analisi non avviata: troppe analisi in corso. Riprova.'
    assert _n_preview(app, iid) == 0


def test_avvia_analisi_dopo_riaccensione_ia(client, app, amb):
    from models import execute
    with app.app_context():
        execute("UPDATE strutture SET ia_principale_consentita = 0 WHERE id = ?",
                (amb['alfa'],))
    iid = _import(app, amb, struttura=amb['alfa'], divisione=amb['a1'],
                  errori=MESSAGGIO_PRINCIPALE_NON_CONSENTITO)
    entra(client, 'admin@alfa.it')
    pagina = client.get(f'/import/{iid}/preview').get_data(as_text=True)
    assert 'Avvia analisi' in pagina and MESSAGGIO_PRINCIPALE_NON_CONSENTITO in pagina
    client.post(f'/import/{iid}/avvia-analisi')
    assert _rec(app, iid)['stato'] == 'pending' and _n_preview(app, iid) == 0

    with app.app_context():
        execute("UPDATE strutture SET ia_principale_consentita = 1 WHERE id = ?",
                (amb['alfa'],))
    risposta = client.post(f'/import/{iid}/avvia-analisi')
    assert f'/import/{iid}/attendi' in risposta.headers['Location']
    rec = _rec(app, iid)
    assert rec['stato'] == 'completed' and _n_preview(app, iid) > 0
    assert rec['completed_at'] is None and rec['conferma_automatica'] == 0


def test_verbale_email_senza_righe_non_si_rianalizza(client, app, amb):
    iid = _import(app, amb, struttura=amb['alfa'], divisione=amb['a1'],
                  tipo='verbale_email', errori='In attesa di revisione manuale')
    entra(client, 'admin@alfa.it')
    pagina = client.get(f'/import/{iid}/preview').get_data(as_text=True)
    assert 'Avvia analisi' not in pagina
    client.post(f'/import/{iid}/avvia-analisi')
    from import_email import avvia_analisi_email
    with app.app_context():
        assert avvia_analisi_email(app, iid) is False
    rec = _rec(app, iid)
    assert (rec['stato'], rec['tipo_import']) == ('pending', 'verbale_email')
    assert _n_preview(app, iid) == 0


def test_pending_senza_motivo_non_e_fermo(client, app, amb):
    iid = _import(app, amb, struttura=amb['alfa'], divisione=amb['a1'])
    entra(client, 'admin@alfa.it')
    assert 'Avvia analisi' not in client.get(f'/import/{iid}/preview').get_data(as_text=True)
    client.post(f'/import/{iid}/avvia-analisi')
    assert _rec(app, iid)['stato'] == 'pending' and _n_preview(app, iid) == 0


@pytest.mark.parametrize('email', ['admin@beta.it', 'utente@alfa.it'])
def test_altri_rifiutati_su_divisione_e_avvio(client, app, amb, email):
    senza_div = _import(app, amb, struttura=amb['alfa'], stato='completed')
    fermo = _import(app, amb, struttura=amb['alfa'], divisione=amb['a1'], errori='coda')
    entra(client, email)
    client.post(f'/import/{senza_div}/divisione', data={'divisione_id': amb['a1']})
    client.post(f'/import/{fermo}/avvia-analisi')
    assert _rec(app, senza_div)['divisione_id'] is None
    assert _rec(app, fermo)['stato'] == 'pending' and _n_preview(app, fermo) == 0


def test_divisione_rifiutata_su_import_confermato(client, app, amb):
    from models import execute
    iid = _import(app, amb, struttura=amb['alfa'], stato='completed')
    with app.app_context():
        execute("UPDATE import_history SET completed_at = datetime('now') WHERE id = ?",
                (iid,))
    entra(client, 'admin@alfa.it')
    client.post(f'/import/{iid}/divisione', data={'divisione_id': amb['a1']})
    assert _rec(app, iid)['divisione_id'] is None


def test_avvio_che_solleva_non_lascia_processing(client, app, amb, monkeypatch):
    from import_email import MESSAGGIO_AVVIO_FALLITO

    def _esplode(*a, **k):
        raise RuntimeError('thread non avviato')
    monkeypatch.setattr(coda_import, 'avvia', _esplode)
    iid = _import(app, amb, struttura=amb['alfa'], divisione=amb['a1'], errori='coda')
    entra(client, 'admin@alfa.it')
    client.post(f'/import/{iid}/avvia-analisi')
    rec = _rec(app, iid)
    assert (rec['stato'], rec['errori_dettaglio']) == ('pending', MESSAGGIO_AVVIO_FALLITO)
    assert coda_import.stato() == (0, {})
