"""Verifiche in attesa dell'inventario (3.0.0).

Le verifiche ferme solo per matricole sconosciute aspettano fino a 24 ore un
inventario della stessa struttura e divisione; lo scheduler le riprende.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

import import_email
from import_email import controlla_attese
from riconoscimento_struttura import Riconoscimento

MATRICOLE = ('MAT-X', 'MAT-Y')
FMT = '%Y-%m-%d %H:%M:%S'


def _q(app, sql, params=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


@pytest.fixture
def amb(app):
    from models import execute
    with app.app_context():
        alfa = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Ospedale Alfa','ALFA',1)").lastrowid
        a1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A1','A1',?)",
                     (alfa,)).lastrowid
        a2 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A2','A2',?)",
                     (alfa,)).lastrowid
        pw = generate_password_hash('Passw0rd!')
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tec@ditta.it',?,'Tino','Tecnico','tecnico',0)", (pw,)).lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                (tec, alfa))
        admin = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('admin@alfa.it',?,'Ada','Admin','admin',?,0)", (pw, alfa)).lastrowid
    creato = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(minutes=5)
    return {'alfa': alfa, 'a1': a1, 'a2': a2, 'tec': tec, 'admin': admin, 'creato': creato}


def _ric(amb, divisione='a1'):
    return Riconoscimento(amb['alfa'], amb[divisione], 'alta', 'alta',
                          'verifica_elettrica', 'test').in_json()


def _attesa(app, amb, divisione='a1'):
    """Un import di verifiche (2 righe, matricole sconosciute) in attesa."""
    from models import execute
    creato = amb['creato']
    with app.app_context():
        import_id = execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, divisione_id, struttura_id, stato,
                imported_by, email_from, email_subject, riconoscimento,
                attesa_inventario_fino, errori_dettaglio, created_at)
               VALUES ('verifica_elettrica','v.csv','x/v.csv',?,?,'pending',?,
                       'tec@ditta.it','Verifiche Alfa',?,?,'In attesa',?)""",
            (amb[divisione], amb['alfa'], amb['tec'], _ric(amb, divisione),
             (creato + timedelta(hours=24)).strftime(FMT), creato.strftime(FMT))).lastrowid
        for n, matricola in enumerate(MATRICOLE, 1):
            dati = {'matricola': matricola, 'data_verifica': '2026-01-10',
                    'esito': 'positivo'}
            execute("INSERT INTO import_preview (import_id, riga_numero, dati_estratti, "
                    "stato) VALUES (?,?,?,'pending')",
                    (import_id, n, json.dumps(dati)))
    return import_id


def _inventario(app, amb, divisione='a1', confermato=True, annullato=False, righe=1):
    """Un inventario della coppia, con gli apparecchi mancanti inseriti."""
    from models import execute
    quando = (amb['creato'] + timedelta(minutes=1)).strftime(FMT)
    with app.app_context():
        inv = execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, divisione_id, struttura_id, stato,
                imported_by, righe_importate, completed_at, annullato_il, created_at)
               VALUES ('inventario','i.csv','x/i.csv',?,?,'completed',?,?,?,?,?)""",
            (amb[divisione], amb['alfa'], amb['tec'], righe,
             quando if confermato else None, quando if annullato else None,
             quando)).lastrowid
        for matricola in MATRICOLE:
            execute("INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,"
                    "modello,stato) VALUES (?,?,?,'Acme','Uno','funzionante')",
                    (amb[divisione], amb['alfa'], matricola))
    return inv


@pytest.fixture
def invii(monkeypatch):
    raccolti = []
    monkeypatch.setattr(import_email, 'invia_riepiloghi',
                        lambda config, conn, r, indirizzo: raccolti.append((r, indirizzo)))
    return raccolti


def _lancia(app, amb, ore):
    with app.app_context():
        return controlla_attese(app.config['APP_CONFIG'],
                                adesso=amb['creato'] + timedelta(hours=ore))


def _rec(app, import_id):
    return _q(app, "SELECT * FROM import_history WHERE id = ?", (import_id,))[0]


def _n_verifiche(app):
    return _q(app, "SELECT COUNT(*) n FROM verifiche")[0]['n']


def _entra_admin(client):
    client.post('/login', data={'email': 'admin@alfa.it', 'password': 'Passw0rd!'})


def test_inventario_confermato_dopo_sblocca_le_verifiche(app, amb, invii):
    attesa = _attesa(app, amb)
    _inventario(app, amb)
    riepiloghi = _lancia(app, amb, 1)
    rec = _rec(app, attesa)
    assert rec['conferma_automatica'] == 1 and _n_verifiche(app) == 2
    assert rec['stato'] == 'completed' and rec['completed_at'] is not None
    assert rec['attesa_inventario_fino'] is None
    assert riepiloghi[0].voci[0].esito == 'importato'
    assert riepiloghi[0].mittente == 'tec@ditta.it' and riepiloghi[0].oggetto == 'Verifiche Alfa'
    assert invii == [(riepiloghi[0], None)]
    assert riepiloghi[0].voci[0].conteggi['verifiche'] == 2


def test_conferma_manuale_dell_inventario_sblocca_le_verifiche(client, app, amb, invii):
    from models import execute
    attesa = _attesa(app, amb)
    with app.app_context():
        inv = execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, divisione_id, struttura_id, stato,
                imported_by, created_at)
               VALUES ('inventario','i.csv','x/i.csv',?,?,'completed',?,?)""",
            (amb['a1'], amb['alfa'], amb['admin'],
             (amb['creato'] + timedelta(minutes=1)).strftime(FMT))).lastrowid
        righe = [
            execute("INSERT INTO import_preview (import_id, riga_numero, dati_estratti, "
                    "stato) VALUES (?,?,?,'pending')",
                    (inv, n, json.dumps({'descrizione': 'Monitor', 'marca': 'Acme',
                                         'modello': 'M1', 'matricola': m}))).lastrowid
            for n, m in enumerate(MATRICOLE, 1)]
    _entra_admin(client)
    r = client.post(f'/import/{inv}/esegui', data={'selected': [str(i) for i in righe]})
    assert r.status_code == 302
    assert _rec(app, inv)['righe_importate'] == 2
    _lancia(app, amb, 1)
    assert _rec(app, attesa)['conferma_automatica'] == 1 and _n_verifiche(app) == 2


def test_inventario_di_altra_divisione_non_sblocca(app, amb, invii):
    attesa = _attesa(app, amb)
    _inventario(app, amb, divisione='a2')
    riepiloghi = _lancia(app, amb, 1)
    assert _rec(app, attesa)['stato'] == 'pending' and riepiloghi == []
    assert _n_verifiche(app) == 0 and invii == []


def test_attesa_scaduta_va_in_anteprima(app, amb, invii):
    attesa = _attesa(app, amb)
    riepiloghi = _lancia(app, amb, 25)
    rec = _rec(app, attesa)
    assert (rec['stato'], rec['completed_at'], rec['attesa_inventario_fino']) == (
        'completed', None, None)
    assert '24 ore' in rec['errori_dettaglio'] and invii
    assert riepiloghi[0].voci[0].esito == 'da_confermare'
    assert riepiloghi[0].voci[0].nota == rec['errori_dettaglio']
    assert _n_verifiche(app) == 0


def test_attesa_non_scaduta_resta_senza_mail(app, amb, invii):
    attesa = _attesa(app, amb)
    assert _lancia(app, amb, 23) == [] and invii == []
    assert _rec(app, attesa)['stato'] == 'pending'


def test_mittente_disattivato_durante_attesa_va_in_anteprima(app, amb, invii):
    from models import execute
    attesa = _attesa(app, amb)
    _inventario(app, amb)
    with app.app_context():
        execute("UPDATE utenti SET attivo = 0 WHERE id = ?", (amb['tec'],))
    riepiloghi = _lancia(app, amb, 1)
    rec = _rec(app, attesa)
    assert rec['conferma_automatica'] == 0 and rec['stato'] == 'completed'
    assert rec['completed_at'] is None and rec['attesa_inventario_fino'] is None
    assert riepiloghi[0].voci[0].esito == 'da_confermare' and _n_verifiche(app) == 0


def test_inventario_annullato_non_sblocca(app, amb, invii):
    attesa = _attesa(app, amb)
    _inventario(app, amb, annullato=True)
    assert _lancia(app, amb, 1) == []
    assert _rec(app, attesa)['stato'] == 'pending'


def test_inventario_non_confermato_non_sblocca(app, amb, invii):
    attesa = _attesa(app, amb)
    _inventario(app, amb, confermato=False)
    assert _lancia(app, amb, 1) == []
    assert _rec(app, attesa)['stato'] == 'pending'


def test_inventario_con_matricole_ancora_mancanti_aspetta(app, amb, invii):
    from models import execute
    attesa = _attesa(app, amb)
    _inventario(app, amb)
    with app.app_context():
        execute("UPDATE apparecchi SET matricola = 'ALTRA' WHERE matricola = 'MAT-Y'")
    assert _lancia(app, amb, 1) == []
    assert _rec(app, attesa)['stato'] == 'pending'


def test_conferma_manuale_durante_attesa_esce_dal_giro(client, app, amb, invii):
    from import_bp import riabbina_anteprima
    from models import query_all
    attesa = _attesa(app, amb)
    _inventario(app, amb)
    with app.app_context():
        riabbina_anteprima(attesa, amb['alfa'])
        ids = [r['id'] for r in query_all(
            "SELECT id FROM import_preview WHERE import_id = ?", (attesa,))]
    _entra_admin(client)
    r = client.post(f'/import/{attesa}/esegui', data={'selected': [str(i) for i in ids]})
    assert r.status_code == 302
    rec = _rec(app, attesa)
    assert rec['attesa_inventario_fino'] is None and rec['conferma_automatica'] == 0
    assert _lancia(app, amb, 25) == [] and invii == []


def test_lo_scheduler_controlla_le_attese_anche_con_imap_spento(app, monkeypatch):
    from scheduler import BackgroundScheduler
    chiamate = []
    monkeypatch.setattr(import_email, 'controlla_attese',
                        lambda *a, **k: chiamate.append(1))
    BackgroundScheduler(app)._check_emails()
    assert chiamate == [1]


def test_un_errore_di_controlla_attese_non_ferma_lo_scheduler(app, monkeypatch):
    from scheduler import BackgroundScheduler

    def _esplode(*a, **k):
        raise RuntimeError('boom')
    monkeypatch.setattr(import_email, 'controlla_attese', _esplode)
    BackgroundScheduler(app)._check_emails()


def test_errore_persistente_non_salta_la_scadenza(app, amb, invii, monkeypatch):
    """Un'eccezione a ogni giro non deve lasciare l'import in attesa per sempre."""
    attesa = _attesa(app, amb)

    def _esplode(rec):
        raise RuntimeError('guasto persistente')
    monkeypatch.setattr(import_email, '_inventario_arrivato', _esplode)
    assert _lancia(app, amb, 1) == [] and invii == []
    assert _rec(app, attesa)['stato'] == 'pending'

    riepiloghi = _lancia(app, amb, 25)
    rec = _rec(app, attesa)
    assert (rec['stato'], rec['attesa_inventario_fino']) == ('completed', None)
    assert '24 ore' in rec['errori_dettaglio']
    assert [v.esito for v in riepiloghi[0].voci] == ['da_confermare']
    assert len(invii) == 1
    assert _lancia(app, amb, 26) == [] and len(invii) == 1


def test_errore_dopo_una_conferma_riuscita_non_la_dichiara_da_confermare(
        app, amb, invii, monkeypatch):
    """3.0.1: l'inventario arriva allo scadere, la conferma riesce e poi
    qualcosa esplode. La scadenza non deve riscrivere un import confermato
    ne' mandare un riepilogo 'da confermare'."""
    attesa = _attesa(app, amb)
    _inventario(app, amb)

    def _esplode(*a, **k):
        raise RuntimeError('guasto dopo la conferma')
    monkeypatch.setattr(import_email, '_voce_importato', _esplode)
    riepiloghi = _lancia(app, amb, 25)
    rec = _rec(app, attesa)
    assert rec['conferma_automatica'] == 1 and rec['completed_at'] is not None
    assert '24 ore' not in (rec['errori_dettaglio'] or '')
    assert all(v.esito != 'da_confermare' for r in riepiloghi for v in r.voci)
    assert _n_verifiche(app) == 2
