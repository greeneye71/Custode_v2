"""Pagina Stato del sistema: diagnosi, riepilogo e conferma della rimozione.

La rimozione dei riferimenti a file mancanti non e' mai automatica: pulsante,
pagina di riepilogo, secondo pulsante. Qui si prova ogni passo e l'isolamento.
"""
import os
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

from allegati_mancanti import trova_mancanti
from models import get_db


def _utente(conn, email, ruolo, struttura):
    conn.execute(
        "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
        "VALUES (?,?,'N','C',?,?,0)",
        (email, generate_password_hash('Passw0rd!'), ruolo, struttura))


@pytest.fixture
def scenario(app, conn, scenario_base):
    a = scenario_base['struttura_id']
    did = scenario_base['divisione_id']
    b = conn.execute("INSERT INTO strutture (nome, codice) VALUES ('Beta', 'beta')").lastrowid
    _utente(conn, 'super@x.it', 'superadmin', None)
    _utente(conn, 'admin@alfa.it', 'admin', a)
    cartella = os.path.join(app.config['UPLOADS_PATH'], 'strutture', str(a), 'foto')
    os.makedirs(cartella, exist_ok=True)
    for n in range(12):
        with open(os.path.join(cartella, f'presente_{n}.jpg'), 'wb') as f:
            f.write(b'x')
        conn.execute(
            "INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca, modello, foto_path) "
            "VALUES (?, ?, ?, 'M', 'P', ?)",
            (did, a, f'P{n}', f'strutture/{a}/foto/presente_{n}.jpg'))
    for n in (1, 2):
        conn.execute(
            "INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca, modello, foto_path) "
            "VALUES (?, ?, ?, 'M', 'Q', ?)",
            (did, a, f'Q{n}', f'strutture/{a}/foto/manca{n}.jpg'))
    conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id) "
        "VALUES ('inventario', 'inv.xlsx', ?, ?)", (f'strutture/{a}/import/manca.xlsx', a))
    conn.commit()
    return {'a': a, 'b': b, 'did': did, 'app': app}


def entra(client, email):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


def _leggi(scenario, sql):
    c = sqlite3.connect(scenario['app'].config['DATABASE_PATH'])
    c.row_factory = sqlite3.Row
    try:
        return c.execute(sql).fetchone()
    finally:
        c.close()


def _foto_mancanti_in_db(scenario):
    return _leggi(scenario,
                  "SELECT COUNT(*) FROM apparecchi WHERE foto_path LIKE '%manca%'")[0]


def _chiavi(scenario):
    app = scenario['app']
    with app.app_context():
        return [m.chiave for m in trova_mancanti(get_db(), app.config['UPLOADS_PATH'])]


def _chiave_di(scenario, nome):
    return next(k for k in _chiavi(scenario) if nome in k)


def test_superadmin_vede_la_pagina(client, scenario):
    entra(client, 'super@x.it')
    r = client.get('/admin/stato-sistema')
    assert r.status_code == 200 and 'Nessuna diagnosi ancora eseguita'.encode() in r.data
    assert b'manca1.jpg' in r.data and b'Alfa' in r.data and b'Rimuovi riferimenti' in r.data


@pytest.mark.parametrize('metodo,url', [
    ('get', '/admin/stato-sistema'), ('post', '/admin/stato-sistema/esegui'),
    ('post', '/admin/stato-sistema/riferimenti/riepilogo'),
    ('post', '/admin/stato-sistema/riferimenti/rimuovi')])
def test_admin_di_struttura_respinto(client, scenario, metodo, url):
    entra(client, 'admin@alfa.it')
    r = getattr(client, metodo)(url, data={'chiave': _chiavi(scenario)})
    assert r.status_code == 302
    assert _foto_mancanti_in_db(scenario) == 2        # nulla rimosso


def test_esegui_ora_salva_e_mostra_l_esito(client, scenario):
    entra(client, 'super@x.it')
    client.post('/admin/stato-sistema/esegui')
    r = client.get('/admin/stato-sistema')
    assert b'Allegati mancanti sul disco' in r.data and b'manuale' in r.data
    riga = _leggi(scenario, "SELECT * FROM log_attivita WHERE azione='diagnosi'")
    assert riga is not None and riga['struttura_id'] is None


def test_esegui_ora_singolare_per_uno(client, scenario, monkeypatch):
    import stato_sistema as ss
    monkeypatch.setattr(ss, 'esegui_diagnosi', lambda *a, **k: {
        'errori': 1, 'avvisi': 1, 'esiti': [], 'origine': 'manuale',
        'eseguita_il': '2026-12-02 02:00:00'})
    monkeypatch.setattr(ss, 'salva_esito', lambda *a, **k: None)
    entra(client, 'super@x.it')
    r = client.post('/admin/stato-sistema/esegui', follow_redirects=True)
    assert 'Diagnosi eseguita: 1 errore, 1 avviso.'.encode() in r.data
    riga = _leggi(scenario, "SELECT * FROM log_attivita WHERE azione='diagnosi'")
    assert riga['dettagli'] == 'Diagnosi manuale: 1 errore, 1 avviso'


def test_riepilogo_mostra_solo_le_chiavi_inviate_ancora_mancanti(client, scenario):
    entra(client, 'super@x.it')
    r = client.post('/admin/stato-sistema/riferimenti/riepilogo',
                    data={'chiave': [_chiave_di(scenario, 'manca1.jpg'), 'inventata|x|1|y']})
    assert b'manca1.jpg' in r.data and b'manca2.jpg' not in r.data
    assert b'Conferma rimozione' in r.data and 'campo svuotato'.encode() in r.data
    assert 'non è più mancante o è cambiato'.encode() in r.data
    assert _foto_mancanti_in_db(scenario) == 2    # il riepilogo non scrive


def test_conferma_rimuove_e_registra_nel_log(client, scenario):
    entra(client, 'super@x.it')
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi',
                    data={'chiave': [_chiave_di(scenario, 'manca1.jpg')]},
                    follow_redirects=True)
    assert 'Rimosso 1 riferimento.'.encode() in r.data
    assert _foto_mancanti_in_db(scenario) == 1
    log = _leggi(scenario, "SELECT * FROM log_attivita "
                           "WHERE azione='rimozione_riferimenti_mancanti'")
    assert log['struttura_id'] is None and 'manca1.jpg' in log['dettagli']


def test_conferma_plurale(client, scenario):
    entra(client, 'super@x.it')
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi',
                    data={'chiave': _chiavi(scenario)}, follow_redirects=True)
    assert 'Rimossi 3 riferimenti.'.encode() in r.data


def test_cartella_vuota_nasconde_il_pulsante_e_rifiuta_la_conferma(app, client, scenario):
    for radice, _cartelle, nomi in os.walk(app.config['UPLOADS_PATH']):
        for nome in nomi:
            os.remove(os.path.join(radice, nome))
    entra(client, 'super@x.it')
    assert b'Rimuovi riferimenti' not in client.get('/admin/stato-sistema').data
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi',
                    data={'chiave': [_chiave_di(scenario, 'manca1.jpg')]},
                    follow_redirects=True)
    assert b'volume' in r.data and _foto_mancanti_in_db(scenario) == 2


def test_get_sulla_rimozione_non_rimuove(client, scenario):
    entra(client, 'super@x.it')
    assert client.get('/admin/stato-sistema/riferimenti/rimuovi').status_code == 405


def test_conferma_senza_chiavi(client, scenario):
    entra(client, 'super@x.it')
    r = client.post('/admin/stato-sistema/riferimenti/rimuovi', data={}, follow_redirects=True)
    assert 'Nessun riferimento selezionato'.encode() in r.data


def test_admin_single_struttura_accede(app, client, scenario):
    app.config['APP_CONFIG']['single_struttura'] = True
    entra(client, 'admin@alfa.it')
    assert client.get('/admin/stato-sistema').status_code == 200


def test_file_mancante_in_uploads_mostra_messaggio(client, scenario):
    entra(client, 'super@x.it')
    r = client.get(f"/uploads/strutture/{scenario['a']}/foto/manca1.jpg")
    assert r.status_code == 404 and 'non è più disponibile'.encode() in r.data


def test_file_presente_viene_servito(client, scenario):
    entra(client, 'super@x.it')
    r = client.get(f"/uploads/strutture/{scenario['a']}/foto/presente_0.jpg")
    assert r.status_code == 200


def test_file_mancante_di_altra_struttura_resta_403(client, scenario):
    entra(client, 'admin@alfa.it')
    assert client.get(
        f"/uploads/strutture/{scenario['b']}/foto/qualunque.jpg").status_code == 403


def test_storico_segnala_file_non_disponibile(client, conn, scenario):
    conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id) "
        "VALUES ('inventario', 'perso.xlsx', '', ?)", (scenario['a'],))
    conn.commit()
    entra(client, 'admin@alfa.it')
    assert 'file non più disponibile'.encode() in client.get('/import/storico').data


def test_maiuscole_diverse_elencato_senza_chiave(client, scenario, monkeypatch):
    import allegati_mancanti
    a, did = scenario['a'], scenario['did']
    c = sqlite3.connect(scenario['app'].config['DATABASE_PATH'])
    c.execute(
        "INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca, modello, foto_path) "
        "VALUES (?, ?, 'CM', 'M', 'C', ?)", (did, a, f'strutture/{a}/foto/Maiusc_Z.jpg'))
    c.commit()
    c.close()
    reale = os.path.exists
    monkeypatch.setattr(allegati_mancanti.os.path, 'exists',
                        lambda p: False if p.endswith('Maiusc_Z.jpg') else reale(p))
    monkeypatch.setattr(allegati_mancanti.os, 'listdir',
                        lambda p: ['maiusc_z.jpg'])
    entra(client, 'super@x.it')
    pagina = client.get('/admin/stato-sistema').data.decode('utf-8')
    assert 'Maiusc_Z.jpg' in pagina
    assert 'maiuscole diverse' in pagina
    assert '|Maiusc_Z.jpg"' not in pagina


def test_storico_email_senza_allegato_non_segnala_file_perso(client, conn, scenario):
    conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id) "
        "VALUES ('verbale_email', 'mail.pdf', '', ?)", (scenario['a'],))
    conn.commit()
    entra(client, 'admin@alfa.it')
    assert 'file non più disponibile'.encode() not in client.get('/import/storico').data


def test_riepilogo_singolare_per_un_riferimento(client, scenario):
    entra(client, 'super@x.it')
    r = client.post('/admin/stato-sistema/riferimenti/riepilogo',
                    data={'chiave': [_chiave_di(scenario, 'manca1.jpg')]})
    assert 'questo riferimento'.encode() in r.data
    assert b'1 riferimenti' not in r.data


# --- riga "Bot Telegram" -----------------------------------------------------------

TOKEN_BOT_FINTO = '123456789:' + 'A' * 35


def _pagina_con_bot(client, scenario, monkeypatch, valore):
    import telegram_bot
    monkeypatch.setattr(telegram_bot, 'stato', lambda: valore)
    entra(client, 'super@x.it')
    return client.get('/admin/stato-sistema').get_data(as_text=True)


def test_riga_bot_attivo(client, scenario, monkeypatch):
    html = _pagina_con_bot(client, scenario, monkeypatch,
                           {'stato': 'attivo', 'username': 'custode_bot', 'errore': None})
    assert 'Bot Telegram' in html and 'attivo come @custode_bot' in html


def test_riga_bot_non_configurato(client, scenario, monkeypatch):
    html = _pagina_con_bot(client, scenario, monkeypatch,
                           {'stato': 'non_configurato', 'username': None, 'errore': None})
    assert 'Bot Telegram' in html and 'non configurato' in html


def test_riga_bot_in_avvio(client, scenario, monkeypatch):
    html = _pagina_con_bot(client, scenario, monkeypatch,
                           {'stato': 'avvio', 'username': None, 'errore': None})
    assert 'In avvio' in html and 'non configurato' not in html


def test_riga_bot_errore_escapata(client, scenario, monkeypatch):
    monkeypatch.setenv('MEDINVENTORY_TELEGRAM_TOKEN', TOKEN_BOT_FINTO)
    html = _pagina_con_bot(
        client, scenario, monkeypatch,
        {'stato': 'errore', 'username': None,
         'errore': f'<b>guasto</b> {TOKEN_BOT_FINTO}'})
    assert 'errore: &lt;b&gt;guasto&lt;/b&gt;' in html
    assert '<b>guasto</b>' not in html
    assert TOKEN_BOT_FINTO not in html
