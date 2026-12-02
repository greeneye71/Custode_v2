"""Anomalie bloccanti e conferma automatica di un import (3.0.0)."""
import json
from dataclasses import replace

import pytest

from conferma_automatica import (Anomalia, anomalie_bloccanti, conferma,
                                 solo_matricole_mancanti)
from import_esecuzione import Esecutore
from riconoscimento_struttura import Riconoscimento

VALIDO_INV = {'marca': 'Beta', 'modello': 'B1', 'matricola': 'N-1'}
VALIDA_VER = {'matricola': 'ESI-001', 'data_verifica': '2026-01-10', 'esito': 'positivo'}


@pytest.fixture
def amb(app):
    from models import execute
    with app.app_context():
        sid = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica','CA',1)").lastrowid
        d1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('D1','CD1',?)", (sid,)).lastrowid
        d2 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('D2','CD2',?)", (sid,)).lastrowid
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tecca@i.it','x','T','A','tecnico',0)").lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)", (tec, sid))
        a1 = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
            "VALUES (?,?,'ESI-001','Acme','Uno','funzionante')", (d1, sid)).lastrowid
        a2 = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
            "VALUES (?,?,'ESI-002','Acme','Due','funzionante')", (d2, sid)).lastrowid
    return {'sid': sid, 'd1': d1, 'd2': d2, 'tec': tec, 'a1': a1, 'a2': a2}


def _anteprima(app, amb, tipo, righe):
    """righe: lista di (dati, match_id, confidenza)."""
    from models import execute, query_one
    with app.app_context():
        iid = execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
            "struttura_id, stato, imported_by) VALUES (?, 'f.csv', 'x/f.csv', ?, ?, 'completed', ?)",
            (tipo, amb['d1'], amb['sid'], amb['tec'])).lastrowid
        for n, (dati, match, conf) in enumerate(righe, start=1):
            execute(
                "INSERT INTO import_preview (import_id, riga_numero, dati_estratti, "
                "apparecchio_match_id, match_confidence, stato) VALUES (?,?,?,?,?,'pending')",
                (iid, n, json.dumps(dati), match, conf))
        return query_one("SELECT * FROM import_history WHERE id = ?", (iid,))


def _r(amb, tipo, **kw):
    base = Riconoscimento(amb['sid'], amb['d1'], 'alta', 'alta', tipo, 'ok', {})
    return replace(base, **kw)


def _codici(a):
    return {x.codice for x in a}


def _calcola(app, rec, r, **kw):
    with app.app_context():
        return anomalie_bloccanti(rec, r, **kw)


def test_nessuna_anomalia_con_sicurezza_alta(app, amb):
    rec = _anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)])
    assert _calcola(app, rec, _r(amb, 'inventario')) == []


def test_inventario_con_sole_righe_nuove_non_ha_anomalie(app, amb):
    righe = [(dict(VALIDO_INV, matricola=f'N-{i}'), None, 0) for i in range(3)]
    rec = _anteprima(app, amb, 'inventario', righe)
    assert _calcola(app, rec, _r(amb, 'inventario')) == []


def test_sicurezza_non_alta_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)])
    a = _calcola(app, rec, _r(amb, 'inventario', sicurezza_divisione='media'))
    assert _codici(a) == {'sicurezza_divisione'}
    a = _calcola(app, rec, _r(amb, 'inventario', sicurezza_struttura='media'))
    assert _codici(a) == {'sicurezza_struttura'}


def test_matricole_non_abbinate_sono_l_unica_anomalia(app, amb):
    rec = _anteprima(app, amb, 'verifica_elettrica',
                     [(dict(VALIDA_VER, matricola='MAT-X'), None, 0)])
    a = _calcola(app, rec, _r(amb, 'verifica_elettrica'))
    assert solo_matricole_mancanti(a) and 'MAT-X' in a[0].testo


def test_elenco_matricole_limitato_a_venti(app, amb):
    righe = [(dict(VALIDA_VER, matricola=f'M{i:02d}'), None, 0) for i in range(25)]
    rec = _anteprima(app, amb, 'verifica_elettrica', righe)
    a = _calcola(app, rec, _r(amb, 'verifica_elettrica'))
    assert 'M19' in a[0].testo and 'M20' not in a[0].testo and 'e altre 5' in a[0].testo


def test_solo_matricole_mancanti_falso_se_ci_sono_altre_anomalie():
    assert not solo_matricole_mancanti([])
    assert not solo_matricole_mancanti([Anomalia('matricole_non_abbinate', 'x'),
                                        Anomalia('nessuna_riga', 'y')])


def test_riga_con_errore_di_pagina_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [({'_errore': True}, None, 0)])
    assert 'errori_analisi' in _codici(_calcola(app, rec, _r(amb, 'inventario')))


def test_riga_non_valida_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [({'modello': 'B1', 'matricola': 'N-1'}, None, 0)])
    assert 'righe_non_valide' in _codici(_calcola(app, rec, _r(amb, 'inventario')))


def test_pdf_non_verificato_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)])
    a = _calcola(app, rec, _r(amb, 'inventario'), pdf_non_verificato=True)
    assert 'pdf_non_verificato' in _codici(a)


def test_apparecchio_di_altra_divisione_blocca(app, amb):
    rec = _anteprima(app, amb, 'verifica_elettrica',
                     [(dict(VALIDA_VER, matricola='ESI-002'), amb['a2'], 1.0)])
    assert 'apparecchio_altra_divisione' in _codici(_calcola(app, rec, _r(amb, 'verifica_elettrica')))


def test_abbinamento_per_descrizione_blocca(app, amb):
    rec = _anteprima(app, amb, 'verifica_elettrica', [(VALIDA_VER, amb['a1'], 0.5)])
    assert 'abbinamento_incerto' in _codici(_calcola(app, rec, _r(amb, 'verifica_elettrica')))


def test_riga_abbinata_con_confidenza_08_e_incerta(app, amb):
    rec = _anteprima(app, amb, 'verifica_elettrica', [(VALIDA_VER, amb['a1'], 0.8)])
    assert _codici(_calcola(app, rec, _r(amb, 'verifica_elettrica'))) == {'abbinamento_incerto'}


def test_abbinamento_certo_non_blocca(app, amb):
    rec = _anteprima(app, amb, 'verifica_elettrica', [(VALIDA_VER, amb['a1'], 1.0)])
    assert _calcola(app, rec, _r(amb, 'verifica_elettrica')) == []


def test_match_ambiguo_blocca(app, amb):
    dati = dict(VALIDO_INV, _match_ambiguo=[{'id': amb['a1']}, {'id': amb['a2']}])
    rec = _anteprima(app, amb, 'inventario', [(dati, None, 0)])
    assert 'abbinamento_incerto' in _codici(_calcola(app, rec, _r(amb, 'inventario')))


def test_nessuna_riga_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [])
    assert _codici(_calcola(app, rec, _r(amb, 'inventario'))) == {'nessuna_riga'}


def test_anomalie_bloccanti_non_scrive(app, amb):
    from models import query_all
    rec = _anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)])
    _calcola(app, rec, _r(amb, 'inventario'))
    with app.app_context():
        assert query_all("SELECT id FROM apparecchi WHERE import_id = ?", (rec['id'],)) == []


def test_conferma_inserisce_tutte_le_righe_e_chiude(app, amb):
    from models import query_one
    rec = _anteprima(app, amb, 'inventario', [
        (VALIDO_INV, None, 0), (dict(VALIDO_INV, matricola='N-2'), None, 0)])
    with app.app_context():
        esito = conferma(rec, Esecutore(amb['tec'], 'tecnico', amb['sid']),
                         uploads_path=app.config['UPLOADS_PATH'])
        dopo = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
    assert esito.importate == 2
    assert dopo['conferma_automatica'] == 1 and dopo['completed_at']


def test_struttura_del_record_diversa_dal_riconoscimento_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)])
    a = _calcola(app, rec, _r(amb, 'inventario', struttura_id=amb['sid'] + 99))
    assert 'riconoscimento_incoerente' in _codici(a)


def test_divisione_del_record_diversa_dal_riconoscimento_blocca(app, amb):
    rec = _anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)])
    a = _calcola(app, rec, _r(amb, 'inventario', divisione_id=amb['d2']))
    assert 'riconoscimento_incoerente' in _codici(a)


def test_divisione_del_record_nulla_blocca(app, amb):
    rec = dict(_anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)]), divisione_id=None)
    assert 'sicurezza_divisione' in _codici(_calcola(app, rec, _r(amb, 'inventario')))


def test_import_fallito_blocca(app, amb):
    rec = dict(_anteprima(app, amb, 'inventario', [(VALIDO_INV, None, 0)]), stato='failed')
    assert 'analisi_fallita' in _codici(_calcola(app, rec, _r(amb, 'inventario')))
