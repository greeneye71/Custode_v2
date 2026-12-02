"""Esito della diagnosi su file e regole di notifica (stato_sistema.py)."""
import os
from datetime import datetime

import stato_sistema


def _esito(errori=(), avvisi=(), origine='manuale', il='2026-12-03 10:00:00'):
    esiti = [{'gravita': 'errore', 'titolo': t, 'dettaglio': d, 'rimedio': 'r'} for t, d in errori]
    esiti += [{'gravita': 'avviso', 'titolo': t, 'dettaglio': d, 'rimedio': 'r'} for t, d in avvisi]
    return {'eseguita_il': il, 'origine': origine, 'esiti': esiti,
            'errori': len(errori), 'avvisi': len(avvisi)}


def _utente(conn, email, ruolo, struttura_id=None, attivo=1, eliminato_il=None):
    conn.execute(
        """INSERT INTO utenti (email, password_hash, nome, cognome, ruolo,
                               struttura_id, attivo, eliminato_il)
           VALUES (?, 'x', 'N', 'C', ?, ?, ?, ?)""",
        (email, ruolo, struttura_id, attivo, eliminato_il))
    conn.commit()


def test_esito_salvato_e_riletto(tmp_path):
    p = str(tmp_path / 'stato_sistema.json')
    stato_sistema.salva_esito(p, _esito(errori=[('A', 'x')], origine='notturna', il='2026-12-03 02:05:00'))
    s = stato_sistema.leggi_stato(p)
    assert s['ultima']['errori'] == 1 and s['notturna_del'] == '2026-12-03'


def test_esito_manuale_non_sposta_la_notturna(tmp_path):
    p = str(tmp_path / 'stato_sistema.json')
    stato_sistema.salva_esito(p, _esito(origine='notturna', il='2026-12-03 02:05:00'))
    stato_sistema.salva_esito(p, _esito(origine='manuale', il='2026-12-04 09:00:00'))
    s = stato_sistema.leggi_stato(p)
    assert s['notturna_del'] == '2026-12-03'
    assert s['ultima']['eseguita_il'] == '2026-12-04 09:00:00'


def test_stato_illeggibile_vale_vuoto(tmp_path):
    (tmp_path / 'stato_sistema.json').write_text('{non json', encoding='utf-8')
    assert stato_sistema.leggi_stato(str(tmp_path / 'stato_sistema.json')) == {}
    assert stato_sistema.leggi_stato(str(tmp_path / 'manca.json')) == {}


def test_salvataggio_conserva_la_notifica(tmp_path):
    p = str(tmp_path / 'stato_sistema.json')
    stato_sistema.segna_notifica(p, 'abc')
    stato_sistema.salva_esito(p, _esito())
    assert stato_sistema.leggi_stato(p)['notifica']['impronta'] == 'abc'


def test_percorso_stato_accanto_al_database():
    assert stato_sistema.percorso_stato(os.path.join('x', 'data', 'db.sqlite')) == \
        os.path.join('x', 'data', 'stato_sistema.json')


def test_impronta_ignora_gli_avvisi():
    a = _esito(errori=[('A', 'x')], avvisi=[('W', '1')])
    b = _esito(errori=[('A', 'x')], avvisi=[('W', '2')])
    assert stato_sistema.impronta_errori(a) == stato_sistema.impronta_errori(b)
    assert stato_sistema.impronta_errori(_esito(avvisi=[('W', '1')])) is None


def test_impronta_cambia_se_cambia_il_dettaglio():
    assert stato_sistema.impronta_errori(_esito(errori=[('A', 'Alfa')])) != \
        stato_sistema.impronta_errori(_esito(errori=[('A', 'Alfa, Beta')]))


def test_da_notificare_solo_con_errori_nuovi():
    e = _esito(errori=[('A', 'x')])
    assert stato_sistema.da_notificare({}, e)
    assert not stato_sistema.da_notificare(
        {'notifica': {'impronta': stato_sistema.impronta_errori(e)}}, e)
    assert not stato_sistema.da_notificare({}, _esito(avvisi=[('W', '1')]))


def test_notturna_dovuta():
    assert not stato_sistema.notturna_dovuta({}, datetime(2026, 12, 3, 1, 59))
    assert stato_sistema.notturna_dovuta({}, datetime(2026, 12, 3, 2, 0))
    assert not stato_sistema.notturna_dovuta({'notturna_del': '2026-12-03'}, datetime(2026, 12, 3, 23, 0))
    assert stato_sistema.notturna_dovuta({'notturna_del': '2026-12-03'}, datetime(2026, 12, 4, 9, 0))


def test_componi_mail_elenca_errori_e_rimedi():
    oggetto, testo = stato_sistema.componi_mail(
        _esito(errori=[('Struttura senza amministratore attivo', 'Alfa')], avvisi=[('W', '1')]))
    assert '1 errore' in oggetto and '1 errori' not in oggetto
    assert 'Struttura senza amministratore attivo' in testo and 'Alfa' in testo
    assert '/admin/stato-sistema' in testo
    oggetto2, _ = stato_sistema.componi_mail(_esito(errori=[('A', 'x'), ('B', 'y')]))
    assert '2 errori' in oggetto2


def test_destinatari_superadmin_attivi(conn, scenario_base):
    sid = scenario_base['struttura_id']
    _utente(conn, 'super@x.it', 'superadmin')
    _utente(conn, 'spento@x.it', 'superadmin', attivo=0)
    _utente(conn, 'tomba@x.it', 'superadmin', eliminato_il='2026-01-01 00:00:00')
    _utente(conn, 'admin@alfa.it', 'admin', sid)
    assert stato_sistema.destinatari(conn, False) == ['super@x.it']
    assert stato_sistema.destinatari(conn, True) == ['super@x.it']


def test_destinatari_single_ricadono_sugli_admin(conn, scenario_base):
    _utente(conn, 'admin@alfa.it', 'admin', scenario_base['struttura_id'])
    conn.execute("INSERT INTO strutture (nome, codice) VALUES ('Beta', 'beta')")
    assert stato_sistema.destinatari(conn, True) == ['admin@alfa.it']
    assert stato_sistema.destinatari(conn, False) == []


def test_esegui_diagnosi_su_database_assente_non_crea_il_file(tmp_path):
    db = tmp_path / 'data' / 'manca.sqlite'
    esito = stato_sistema.esegui_diagnosi(str(db), {}, uploads_path=str(tmp_path), backups_path=str(tmp_path))
    assert esito['errori'] == 1 and esito['esiti'][0]['titolo'] == 'Database non apribile'
    assert not db.exists()


def test_esegui_diagnosi_usa_l_ora_passata(tmp_path):
    db = tmp_path / 'manca.sqlite'
    esito = stato_sistema.esegui_diagnosi(
        str(db), {}, uploads_path=str(tmp_path), backups_path=str(tmp_path),
        origine='notturna', adesso=datetime(2026, 12, 3, 3, 0, 0))
    assert esito['eseguita_il'] == '2026-12-03 03:00:00' and esito['origine'] == 'notturna'


def test_esegui_diagnosi_riporta_struttura_senza_admin(app, conn, scenario_base):
    _utente(conn, 'super@x.it', 'superadmin')
    esito = stato_sistema.esegui_diagnosi(
        app.config['DATABASE_PATH'], app.config['APP_CONFIG'],
        uploads_path=app.config['UPLOADS_PATH'], backups_path=app.config['BACKUPS_PATH'])
    assert any(e['titolo'] == 'Struttura senza amministratore attivo' and e['gravita'] == 'errore'
               for e in esito['esiti'])
    assert esito['errori'] >= 1
    assert set(esito['esiti'][0]) == {'gravita', 'titolo', 'dettaglio', 'rimedio'}


def test_destinatari_una_sola_struttura_ricade_sugli_admin(conn, scenario_base):
    """Come auth._installazione_singola_struttura: flag spento ma una sola struttura."""
    _utente(conn, 'admin@alfa.it', 'admin', scenario_base['struttura_id'])
    assert stato_sistema.destinatari(conn, False) == ['admin@alfa.it']


def test_leggi_stato_attende_il_blocco(tmp_path):
    import threading
    percorso = str(tmp_path / 'stato_sistema.json')
    fatto = threading.Event()
    with stato_sistema._BLOCCO:
        t = threading.Thread(target=lambda: (stato_sistema.leggi_stato(percorso), fatto.set()))
        t.start()
        assert not fatto.wait(0.3)
    t.join(2)
    assert fatto.is_set()


def test_conteggi_diagnosi_singolare():
    assert stato_sistema.conteggi_diagnosi({'errori': 1, 'avvisi': 2}) == '1 errore, 2 avvisi'
    assert stato_sistema.conteggi_diagnosi({'errori': 0, 'avvisi': 1}) == '0 errori, 1 avviso'
