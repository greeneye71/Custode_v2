"""Elenco dei riferimenti ad allegati mancanti e protezione dal volume non montato.

Si trovano, si descrivono e (solo su conferma esplicita) si rimuovono dal database.
"""
import os

import pytest

import allegati_mancanti
from struttura_service import COLONNE_ALLEGATI


def _scenario(conn, base, uploads):
    """Una riga mancante per ogni tabella di COLONNE_ALLEGATI + 11 foto presenti.

    8 mancanti su 19 riferimenti: sotto la soglia del 50 %.
    """
    sid, did = base['struttura_id'], base['divisione_id']
    mancante = lambda t: f'strutture/{sid}/{t}/mancante.pdf'  # noqa: E731

    conn.execute("UPDATE strutture SET logo_path = ? WHERE id = ?",
                 (mancante('strutture'), sid))
    cur = conn.execute(
        """INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca,
                                   modello, foto_path)
           VALUES (?, ?, 'M1', 'Marca', 'Modello', ?)""",
        (did, sid, mancante('apparecchi')))
    app_id = cur.lastrowid
    conn.execute(
        "INSERT INTO documenti (apparecchio_id, tipo, filename, filepath) "
        "VALUES (?, 'manuale', 'man.pdf', ?)", (app_id, mancante('documenti')))
    conn.execute(
        "INSERT INTO manutenzioni (apparecchio_id, tipo, data_intervento, verbale_path) "
        "VALUES (?, 'preventiva', '2026-01-10', ?)", (app_id, mancante('manutenzioni')))
    conn.execute(
        "INSERT INTO verifiche (apparecchio_id, data_verifica, esito, documento_path) "
        "VALUES (?, '2026-02-10', 'positivo', ?)", (app_id, mancante('verifiche')))
    conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id) "
        "VALUES ('inventario', 'inv.xlsx', ?, ?)", (mancante('import_history'), sid))
    imp = conn.execute(
        "INSERT INTO impianti (struttura_id, divisione_id, nome) VALUES (?, ?, 'Centrale')",
        (sid, did)).lastrowid
    conn.execute(
        "INSERT INTO impianti_documenti (impianto_id, tipo, filename, filepath) "
        "VALUES (?, 'altro', 'prog.pdf', ?)", (imp, mancante('impianti_documenti')))
    conn.execute(
        "INSERT INTO impianti_interventi (impianto_id, data_intervento, verbale_path) "
        "VALUES (?, '2026-03-10', ?)", (imp, mancante('impianti_interventi')))

    cartella = uploads / 'strutture' / str(sid) / 'foto'
    cartella.mkdir(parents=True, exist_ok=True)
    for n in range(11):
        (cartella / f'presente_{n}.jpg').write_bytes(b'x')
        conn.execute(
            """INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca,
                                       modello, foto_path)
               VALUES (?, ?, ?, 'M', 'P', ?)""",
            (did, sid, f'P{n}', f'strutture/{sid}/foto/presente_{n}.jpg'))
    conn.commit()
    return {'struttura_id': sid, 'apparecchio_id': app_id}


def test_le_tabelle_di_effetto_coprono_colonne_allegati():
    assert set(allegati_mancanti.EFFETTI) == {t for t, _c, _d in COLONNE_ALLEGATI}


def test_trova_i_riferimenti_mancanti_con_struttura_e_scheda(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    mancanti = allegati_mancanti.trova_mancanti(conn, str(tmp_path))
    assert {(m.tabella, m.colonna) for m in mancanti} == {
        (t, c) for t, c, _ in COLONNE_ALLEGATI}
    assert all(m.struttura_nome == 'Alfa' for m in mancanti)
    assert all(m.struttura_id == scenario_base['struttura_id'] for m in mancanti)
    assert all(m.scheda for m in mancanti)
    primo = mancanti[0]
    assert primo.chiave == (f"{primo.tabella}|{primo.colonna}|{primo.riga_id}|"
                            f"{primo.percorso}")
    assert primo.effetto == allegati_mancanti.EFFETTI[primo.tabella]


def test_file_presente_non_e_mancante(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    mancanti = allegati_mancanti.trova_mancanti(conn, str(tmp_path))
    assert not any('presente_' in m.percorso for m in mancanti)


def test_maiuscole_confrontate_come_sono(conn, scenario_base, tmp_path, monkeypatch):
    """Il controllo di esistenza vede il percorso con le maiuscole originali.

    os.path.exists finto e case-sensitive: conosce solo il percorso scritto
    come nel database. Con una normalizzazione in minuscolo il file risulterebbe
    mancante (e' il bug di percorsi_referenziati su Linux).
    """
    sid = scenario_base['struttura_id']
    conn.execute(
        """INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca,
                                   modello, foto_path)
           VALUES (?, ?, 'C1', 'M', 'C', ?)""",
        (scenario_base['divisione_id'], sid, f'strutture/{sid}/foto/Foto.JPG'))
    conn.commit()
    monkeypatch.setattr(allegati_mancanti.os.path, 'exists',
                        lambda p: p.endswith('Foto.JPG'))
    mancanti = allegati_mancanti.trova_mancanti(conn, str(tmp_path))
    assert not any(m.percorso.endswith('Foto.JPG') for m in mancanti)


def test_valori_vuoti_e_null_ignorati(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    sid = scenario_base['struttura_id']
    conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id) "
        "VALUES ('inventario', 'vuoto.xlsx', '', ?)", (sid,))
    conn.execute(
        """INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca,
                                   modello, foto_path)
           VALUES (?, ?, 'N1', 'M', 'N', NULL)""", (scenario_base['divisione_id'], sid))
    conn.commit()
    mancanti = allegati_mancanti.trova_mancanti(conn, str(tmp_path))
    assert all(m.percorso for m in mancanti)
    assert len(mancanti) == len(COLONNE_ALLEGATI)


def test_conta_riferimenti(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    assert allegati_mancanti.conta_riferimenti(conn) == len(COLONNE_ALLEGATI) + 11


def test_rifiuto_cartella_assente(tmp_path):
    assert 'non esiste' in allegati_mancanti.motivo_rifiuto(
        str(tmp_path / 'manca'), 1, 10)


def test_rifiuto_cartella_vuota(tmp_path):
    (tmp_path / 'u' / 'strutture').mkdir(parents=True)  # solo cartelle, nessun file
    assert 'vuota' in allegati_mancanti.motivo_rifiuto(str(tmp_path / 'u'), 1, 10)


def test_rifiuto_quota_anomala(tmp_path):
    u = tmp_path / 'u'
    u.mkdir()
    (u / 'uno.pdf').write_bytes(b'x')  # cartella con un file: ne' assente ne' vuota
    motivo = allegati_mancanti.motivo_rifiuto(str(u), 6, 10)
    assert '60' in motivo
    assert 'volume' in motivo
    assert 'vuota' not in motivo
    assert 'non esiste' not in motivo


def test_nessun_rifiuto_sotto_soglia(tmp_path):
    u = tmp_path / 'u'
    u.mkdir()
    (u / 'uno.pdf').write_bytes(b'x')
    assert allegati_mancanti.motivo_rifiuto(str(u), 5, 10) is None
    assert allegati_mancanti.motivo_rifiuto(str(u), 2, 3) is None  # pochi su pochi


def test_la_fotografia_usa_lo_stesso_elenco(conn, scenario_base, tmp_path):
    from manutenzione_lib import stato
    _scenario(conn, scenario_base, tmp_path)
    foto = stato.raccogli(conn, {'uploads_path': str(tmp_path)}, str(tmp_path))
    assert foto['uploads']['mancanti'] == sorted(
        m.percorso for m in allegati_mancanti.trova_mancanti(conn, str(tmp_path)))


# --- rimozione dei riferimenti mostrati ------------------------------------

def _chiavi(conn, uploads):
    return [m.chiave for m in allegati_mancanti.trova_mancanti(conn, str(uploads))]


def test_rimozione_effetti_per_tipo(conn, scenario_base, tmp_path):
    ids = _scenario(conn, scenario_base, tmp_path)
    tutte = _chiavi(conn, tmp_path)
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), tutte)
    conn.commit()
    assert len(esito.rimossi) == len(COLONNE_ALLEGATI) and esito.ignorate == 0
    assert conn.execute('SELECT COUNT(*) FROM documenti').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM impianti_documenti').fetchone()[0] == 0
    assert conn.execute('SELECT foto_path FROM apparecchi WHERE id=?',
                        (ids['apparecchio_id'],)).fetchone()[0] is None
    for tab, col in [('manutenzioni', 'verbale_path'), ('verifiche', 'documento_path'),
                     ('impianti_interventi', 'verbale_path'), ('strutture', 'logo_path')]:
        assert conn.execute(f'SELECT {col} FROM {tab}').fetchone()[0] is None  # la scheda resta
    assert conn.execute('SELECT filepath FROM import_history').fetchone()[0] == ''
    assert allegati_mancanti.trova_mancanti(conn, str(tmp_path)) == []
    # le foto presenti non sono state toccate
    assert conn.execute(
        "SELECT COUNT(*) FROM apparecchi WHERE foto_path LIKE '%presente_%'"
    ).fetchone()[0] == 11


def test_rimozione_solo_le_chiavi_mostrate(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    sola = [k for k in _chiavi(conn, tmp_path) if k.startswith('manutenzioni|')]
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), sola)
    conn.commit()
    assert [m.tabella for m in esito.rimossi] == ['manutenzioni']
    assert conn.execute('SELECT verbale_path FROM manutenzioni').fetchone()[0] is None
    assert conn.execute('SELECT documento_path FROM verifiche').fetchone()[0] is not None


def test_chiavi_duplicate_contate_una_volta(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    k = [x for x in _chiavi(conn, tmp_path) if x.startswith('manutenzioni|')][0]
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), [k, k])
    assert len(esito.rimossi) == 1


def test_chiave_non_piu_mancante_ignorata(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    k = [x for x in _chiavi(conn, tmp_path) if x.startswith('verifiche|')][0]
    percorso = k.split('|', 3)[3]
    destinazione = tmp_path / percorso
    destinazione.parent.mkdir(parents=True, exist_ok=True)
    destinazione.write_bytes(b'x')
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), [k])
    assert esito.rimossi == [] and esito.ignorate == 1
    assert conn.execute('SELECT documento_path FROM verifiche').fetchone()[0] == percorso


def test_valore_cambiato_ignorato(conn, scenario_base, tmp_path):
    ids = _scenario(conn, scenario_base, tmp_path)
    k = [x for x in _chiavi(conn, tmp_path) if x.startswith('apparecchi|')][0]
    nuovo = 'strutture/1/foto/altro_mancante.jpg'
    conn.execute('UPDATE apparecchi SET foto_path = ? WHERE id = ?',
                 (nuovo, ids['apparecchio_id']))
    conn.commit()
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), [k])
    assert esito.rimossi == [] and esito.ignorate == 1
    assert conn.execute('SELECT foto_path FROM apparecchi WHERE id=?',
                        (ids['apparecchio_id'],)).fetchone()[0] == nuovo


def test_chiave_inventata_ignorata(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    esito = allegati_mancanti.rimuovi_riferimenti(
        conn, str(tmp_path),
        ['utenti|password_hash|1|x', 'apparecchi|foto_path|1 OR 1=1|x', 'spazzatura'])
    assert esito.rimossi == [] and esito.ignorate == 3
    assert conn.execute(
        'SELECT COUNT(*) FROM utenti WHERE password_hash IS NULL').fetchone()[0] == 0
    assert len(allegati_mancanti.trova_mancanti(conn, str(tmp_path))) == len(COLONNE_ALLEGATI)


def test_rimozione_rifiutata_con_cartella_vuota(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    vuota = tmp_path / 'vuota'
    (vuota / 'strutture' / '1').mkdir(parents=True)
    with pytest.raises(allegati_mancanti.RimozioneRifiutata):
        allegati_mancanti.rimuovi_riferimenti(conn, str(vuota), ['manutenzioni|verbale_path|1|x'])
    assert conn.execute('SELECT verbale_path FROM manutenzioni').fetchone()[0] is not None
    assert conn.execute('SELECT COUNT(*) FROM documenti').fetchone()[0] == 1


def test_rimozione_non_fa_commit(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    tutte = _chiavi(conn, tmp_path)
    allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), tutte)
    conn.rollback()
    assert len(allegati_mancanti.trova_mancanti(conn, str(tmp_path))) == len(COLONNE_ALLEGATI)


def _foto_con_maiuscole_diverse(conn, base, monkeypatch):
    """DB: Verbale_X.pdf; disco (finto, case-sensitive): solo verbale_x.pdf."""
    sid = base['struttura_id']
    percorso = f'strutture/{sid}/foto/Verbale_X.pdf'
    conn.execute(
        """INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca,
                                   modello, foto_path)
           VALUES (?, ?, 'CM', 'M', 'C', ?)""",
        (base['divisione_id'], sid, percorso))
    conn.commit()
    monkeypatch.setattr(allegati_mancanti.os.path, 'exists',
                        lambda p: p.endswith('verbale_x.pdf'))
    monkeypatch.setattr(allegati_mancanti.os, 'listdir',
                        lambda p: ['verbale_x.pdf'])
    return percorso


def test_file_con_maiuscole_diverse_e_segnalato(conn, scenario_base, tmp_path, monkeypatch):
    percorso = _foto_con_maiuscole_diverse(conn, scenario_base, monkeypatch)
    m = next(x for x in allegati_mancanti.trova_mancanti(conn, str(tmp_path))
             if x.percorso == percorso)
    assert m.maiuscole_diverse is True


def test_file_assente_davvero_non_ha_il_segnale(conn, scenario_base, tmp_path):
    _scenario(conn, scenario_base, tmp_path)
    assert not any(m.maiuscole_diverse
                   for m in allegati_mancanti.trova_mancanti(conn, str(tmp_path)))


def test_rimozione_ignora_il_riferimento_con_maiuscole_diverse(
        conn, scenario_base, tmp_path, monkeypatch):
    percorso = _foto_con_maiuscole_diverse(conn, scenario_base, monkeypatch)
    monkeypatch.setattr(allegati_mancanti, 'motivo_rifiuto', lambda *a: None)
    m = next(x for x in allegati_mancanti.trova_mancanti(conn, str(tmp_path))
             if x.percorso == percorso)
    esito = allegati_mancanti.rimuovi_riferimenti(conn, str(tmp_path), [m.chiave])
    assert esito.rimossi == [] and esito.ignorate == 1
    assert conn.execute("SELECT foto_path FROM apparecchi WHERE matricola='CM'"
                        ).fetchone()[0] == percorso
