"""Apparecchi di una divisione non presenti in un inventario (3.0.3)."""
import json

import pytest

from inventario_assenti import (Apparecchio, Assenti, calcola, normalizza_matricola,
                                quasi_uguali, righe_testo)


def _apparecchio(conn, divisione_id, struttura_id, matricola, marca='Acme',
                 modello='M1', stato='funzionante', import_id=None):
    return conn.execute(
        "INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca, modello, "
        "stato, import_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (divisione_id, struttura_id, matricola, marca, modello, stato, import_id)).lastrowid


def _import(conn, divisione_id, struttura_id):
    return conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
        "struttura_id, stato) VALUES ('inventario', 'inv.csv', 'x/inv.csv', ?, ?, "
        "'completed')", (divisione_id, struttura_id)).lastrowid


def _riga(conn, import_id, n, match_id=None, matricola=None, dati=None):
    if dati is None:
        dati = json.dumps({'matricola': matricola})
    conn.execute(
        "INSERT INTO import_preview (import_id, riga_numero, dati_estratti, "
        "apparecchio_match_id, stato) VALUES (?, ?, ?, ?, 'imported')",
        (import_id, n, dati, match_id))


@pytest.fixture
def db(conn, scenario_base):
    sid, d1 = scenario_base['struttura_id'], scenario_base['divisione_id']
    d2 = conn.execute("INSERT INTO divisioni (nome, codice, struttura_id) "
                      "VALUES ('Altro', 'ALT', ?)", (sid,)).lastrowid
    app = [_apparecchio(conn, d1, sid, f'SN-000{i}') for i in range(1, 7)]
    dismesso = _apparecchio(conn, d1, sid, 'SN-0099', stato='dismesso')
    altrove = [_apparecchio(conn, d2, sid, f'ALT-{i}') for i in range(2)]
    iid = _import(conn, d1, sid)
    for n, a in enumerate(app[:4], 1):
        _riga(conn, iid, n, match_id=a)
    conn.commit()

    class Db:
        pass
    x = Db()
    x.conn, x.sid, x.d1, x.d2, x.app, x.dismesso, x.altrove, x.iid = (
        conn, sid, d1, d2, app, dismesso, altrove, iid)
    return x


def test_normalizza():
    assert normalizza_matricola(' ab-12.3/4 x ') == 'AB1234X'
    assert normalizza_matricola(None) == ''


def test_quasi_uguali():
    assert quasi_uguali('AB1234', 'AB1284')
    assert quasi_uguali('AB1234', 'AB12345')
    assert quasi_uguali('AB12345', 'AB1245')
    assert quasi_uguali('XAB1234', 'AB1234')
    assert not quasi_uguali('AB12', 'AB13')
    assert not quasi_uguali('AB1234', 'AB1234')
    assert not quasi_uguali('AB1234', 'AB9934')
    assert not quasi_uguali('AB1234', 'AB123456')


def test_non_trovati_solo_della_divisione_e_attivi(db):
    a = calcola(db.conn, db.d1, [db.iid])
    assert {x.id for x in a.non_trovati} == set(db.app[4:])
    assert a.senza_matricola == [] and a.quasi_uguali == []
    assert not a.divisione_sbagliata and not a.vuota and a.totale == 2


def test_inseriti_dall_import_non_sono_assenti(db):
    nuovo = _apparecchio(db.conn, db.d1, db.sid, 'NEW-77777', import_id=db.iid)
    db.conn.commit()
    assert nuovo not in {x.id for x in calcola(db.conn, db.d1, [db.iid]).non_trovati}


def test_tutti_abbinati_segnalazione_vuota(db):
    for n, a in enumerate(db.app[4:], 10):
        _riga(db.conn, db.iid, n, match_id=a)
    db.conn.commit()
    assert calcola(db.conn, db.d1, [db.iid]).vuota


def test_unione_di_piu_import(db):
    altro = _import(db.conn, db.d1, db.sid)
    for n, a in enumerate(db.app[4:], 1):
        _riga(db.conn, altro, n, match_id=a)
    db.conn.commit()
    assert calcola(db.conn, db.d1, [db.iid]).totale == 2
    assert calcola(db.conn, db.d1, [db.iid, altro]).vuota


def test_senza_matricola_separati(db):
    vuota = _apparecchio(db.conn, db.d1, db.sid, '  ')
    db.conn.commit()
    a = calcola(db.conn, db.d1, [db.iid])
    assert [x.id for x in a.senza_matricola] == [vuota]
    assert vuota not in {x.id for x in a.non_trovati}


def test_quasi_uguale_tolto_dai_non_trovati(db):
    letto_male = _apparecchio(db.conn, db.d1, db.sid, 'AB-1234')
    _riga(db.conn, db.iid, 20, matricola='AB1284')
    db.conn.commit()
    a = calcola(db.conn, db.d1, [db.iid])
    assert [(q.apparecchio.id, q.matricola_inventario) for q in a.quasi_uguali] == [
        (letto_male, 'AB1284')]
    assert letto_male not in {x.id for x in a.non_trovati}


def test_uguale_dopo_normalizzazione_va_tra_i_simili(db):
    # L'abbinamento dell'import cerca la matricola esatta: 'sn 1234' non prende
    # 'SN-1234' e creerebbe un doppione.
    scheda = _apparecchio(db.conn, db.d1, db.sid, 'SN-1234')
    _riga(db.conn, db.iid, 21, matricola='sn 1234')
    db.conn.commit()
    a = calcola(db.conn, db.d1, [db.iid])
    assert [(q.apparecchio.id, q.matricola_inventario) for q in a.quasi_uguali] == [
        (scheda, 'sn 1234')]


def test_matricola_ambigua_due_schede_tra_i_simili(db):
    # Due schede con la stessa matricola: la riga resta senza abbinamento.
    prima = _apparecchio(db.conn, db.d1, db.sid, 'DUP-5555', modello='A')
    seconda = _apparecchio(db.conn, db.d1, db.sid, 'DUP-5555', modello='B')
    _riga(db.conn, db.iid, 22, matricola='DUP-5555')
    db.conn.commit()
    a = calcola(db.conn, db.d1, [db.iid])
    assert {q.apparecchio.id for q in a.quasi_uguali} == {prima, seconda}
    assert not {prima, seconda} & {x.id for x in a.non_trovati}


def test_divisione_sbagliata(db):
    vuoto = _import(db.conn, db.d1, db.sid)
    _riga(db.conn, vuoto, 1, matricola='ZZZ-1')
    db.conn.commit()
    a = calcola(db.conn, db.d1, [vuoto])
    assert a.divisione_sbagliata and len(a.non_trovati) == 6


def test_divisione_piccola_non_e_sbagliata(db):
    vuoto = _import(db.conn, db.d2, db.sid)
    db.conn.commit()
    a = calcola(db.conn, db.d2, [vuoto])
    assert not a.divisione_sbagliata and len(a.non_trovati) == 2


def test_divisione_none_o_nessun_import(db):
    assert calcola(db.conn, None, [db.iid]) is None
    assert calcola(db.conn, db.d1, []) is None


def test_matricole_null_e_json_rotto_non_sollevano(db):
    _riga(db.conn, db.iid, 30, dati='{non json')
    _riga(db.conn, db.iid, 31, dati='null')
    _riga(db.conn, db.iid, 32, dati='[1, 2]')
    _riga(db.conn, db.iid, 33, matricola=None)
    db.conn.commit()
    assert calcola(db.conn, db.d1, [db.iid]).totale == 2


def test_funziona_senza_row_factory(app, db):
    import sqlite3
    grezza = sqlite3.connect(app.config['DATABASE_PATH'])
    try:
        assert calcola(grezza, db.d1, [db.iid]).totale == 2
    finally:
        grezza.close()


def _app(i, matricola='SN'):
    return Apparecchio(i, 'Acme', 'M1', f'{matricola}{i}', 'Sala 1')


def test_righe_testo_limite():
    righe = righe_testo(Assenti(non_trovati=[_app(i) for i in range(53)]), limite=50)
    assert righe[0].strip() == 'Non trovati:'
    assert righe[-1].strip() == 'e altri 3'
    assert len(righe) == 52
    assert '/apparecchi/0' in righe[1] and 'Sala 1' in righe[1]


def test_righe_testo_gruppi_e_avviso():
    from inventario_assenti import QuasiUguale
    a = Assenti(non_trovati=[_app(1)], senza_matricola=[_app(2, matricola='')],
                quasi_uguali=[QuasiUguale(_app(3), 'SN8')], divisione_sbagliata=True)
    testo = '\n'.join(righe_testo(a))
    assert testo.index('Attenzione') < testo.index('Non trovati') \
        < testo.index('Matricola simile') < testo.index('Senza matricola')
    assert 'nel file: SN8' in testo


def test_righe_testo_senza_link():
    righe = righe_testo(Assenti(non_trovati=[_app(1)]), con_link=False)
    assert not any('/apparecchi/' in r for r in righe)
    assert any('Acme' in r and 'SN1' in r for r in righe)
