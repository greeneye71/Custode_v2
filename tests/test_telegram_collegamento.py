"""Collegamento account-Telegram (3.1.0): codice monouso e pagina "Il mio account"."""
import hashlib
import re
from datetime import datetime, timedelta

import pytest
from werkzeug.security import generate_password_hash

from telegram_collegamento import (collega, genera_codice, scollega,
                                   scollega_telegram_id, stato, utente_collegato)

ADESSO = datetime(2026, 12, 3, 10, 0, 0)
PW = 'Passw0rd!'


def _utente(conn, email, ruolo, struttura_id=None, attivo=1):
    uid = conn.execute(
        "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,attivo,"
        "primo_accesso) VALUES (?,?,'N','C',?,?,?,0)",
        (email, generate_password_hash(PW), ruolo, struttura_id, attivo)).lastrowid
    conn.commit()
    return uid


@pytest.fixture
def tecnico(conn, scenario_base):
    uid = _utente(conn, 'tec@x.it', 'tecnico')
    conn.execute("INSERT INTO tecnici_strutture (tecnico_id, struttura_id) VALUES (?,?)",
                 (uid, scenario_base['struttura_id']))
    conn.commit()
    return uid


@pytest.fixture
def admin(conn, scenario_base):
    return _utente(conn, 'adm@x.it', 'admin', scenario_base['struttura_id'])


@pytest.fixture
def utente_semplice(conn, scenario_base):
    return _utente(conn, 'ut@x.it', 'utente', scenario_base['struttura_id'])


def _tg(conn, uid):
    return conn.execute('SELECT telegram_id FROM utenti WHERE id=?', (uid,)).fetchone()[0]


def test_codice_otto_cifre_solo_hash_nel_db(conn, tecnico):
    codice = genera_codice(conn, tecnico, ADESSO)
    assert re.fullmatch(r'\d{8}', codice)
    riga = conn.execute('SELECT * FROM utenti WHERE id=?', (tecnico,)).fetchone()
    assert riga['telegram_codice_hash'] == hashlib.sha256(codice.encode()).hexdigest()
    assert codice not in [str(v) for v in tuple(riga)]


def test_nuovo_codice_sostituisce_il_precedente(conn, tecnico):
    primo = genera_codice(conn, tecnico, ADESSO)
    secondo = genera_codice(conn, tecnico, ADESSO)
    if primo != secondo:
        assert collega(conn, 555, primo, ADESSO) is None
    assert collega(conn, 555, secondo, ADESSO).id == tecnico


def test_collega_con_codice_valido_e_monouso(conn, tecnico):
    codice = genera_codice(conn, tecnico, ADESSO)
    assert collega(conn, 555, f'{codice[:4]} {codice[4:]}', ADESSO).id == tecnico
    assert collega(conn, 555, codice, ADESSO) is None
    assert stato(conn, tecnico)['collegato'] is True


def test_codice_scaduto(conn, tecnico):
    codice = genera_codice(conn, tecnico, ADESSO)
    assert collega(conn, 555, codice, ADESSO + timedelta(minutes=11)) is None
    assert _tg(conn, tecnico) is None


def test_codice_sbagliato_o_malformato(conn, tecnico):
    genera_codice(conn, tecnico, ADESSO)
    assert collega(conn, 555, 'abc', ADESSO) is None
    assert collega(conn, 555, '', ADESSO) is None
    assert collega(conn, 555, None, ADESSO) is None


def test_telegram_id_spostato_sul_nuovo_utente(conn, tecnico, admin):
    collega(conn, 555, genera_codice(conn, tecnico, ADESSO), ADESSO)
    assert _tg(conn, tecnico) == 555
    assert collega(conn, 555, genera_codice(conn, admin, ADESSO), ADESSO).id == admin
    assert _tg(conn, tecnico) is None
    assert _tg(conn, admin) == 555


def test_ruolo_utente_non_si_collega(conn, utente_semplice):
    codice = genera_codice(conn, utente_semplice, ADESSO)
    assert collega(conn, 555, codice, ADESSO) is None
    assert _tg(conn, utente_semplice) is None


def test_disattivato_resta_collegato_ma_sconosciuto(conn, tecnico):
    collega(conn, 555, genera_codice(conn, tecnico, ADESSO), ADESSO)
    assert utente_collegato(conn, 555).id == tecnico
    conn.execute('UPDATE utenti SET attivo=0 WHERE id=?', (tecnico,))
    conn.commit()
    assert utente_collegato(conn, 555) is None
    assert _tg(conn, tecnico) == 555


def test_scollega(conn, tecnico):
    collega(conn, 555, genera_codice(conn, tecnico, ADESSO), ADESSO)
    assert scollega_telegram_id(conn, 555) == tecnico
    assert scollega_telegram_id(conn, 555) is None
    assert scollega(conn, tecnico) is False
    assert stato(conn, tecnico) == {'collegato': False, 'collegato_il': None}


# --- rotte -----------------------------------------------------------------

def _entra(client, email):
    r = client.post('/login', data={'email': email, 'password': PW})
    assert r.status_code in (302, 200)


def test_codice_mostrato_una_volta(client, conn, tecnico):
    _entra(client, 'tec@x.it')
    risposta = client.post('/account/telegram/codice')
    assert risposta.status_code == 200
    html = risposta.get_data(as_text=True)
    codice = re.search(r'font-monospace[^>]*>\s*(\d{8})\s*<', html).group(1)
    assert '/collega' in html
    assert codice not in client.get('/account').get_data(as_text=True)


def test_codice_non_finisce_nel_log(client, conn, tecnico):
    _entra(client, 'tec@x.it')
    html = client.post('/account/telegram/codice').get_data(as_text=True)
    codice = re.search(r'\b(\d{8})\b', html).group(1)
    righe = conn.execute("SELECT azione, dettagli FROM log_attivita").fetchall()
    assert any(r['azione'] == 'telegram_codice_generato' for r in righe)
    assert codice not in ' '.join(f"{r['azione']} {r['dettagli']}" for r in righe)


def test_utente_semplice_non_genera_codice(client, conn, utente_semplice):
    _entra(client, 'ut@x.it')
    assert client.post('/account/telegram/codice').status_code == 403
    html = client.get('/account').get_data(as_text=True)
    assert 'Collega Telegram' not in html


def test_scollega_dal_profilo(client, conn, tecnico):
    collega(conn, 555, genera_codice(conn, tecnico, ADESSO), ADESSO)
    _entra(client, 'tec@x.it')
    r = client.post('/account/telegram/scollega')
    assert r.status_code == 302 and r.headers['Location'].endswith('/account')
    assert _tg(conn, tecnico) is None
    assert conn.execute("SELECT 1 FROM log_attivita WHERE azione='telegram_scollegato'").fetchone()


def test_admin_scollega_solo_nella_sua_struttura(client, conn, admin, scenario_base):
    mio = _utente(conn, 'u1@x.it', 'admin', scenario_base['struttura_id'])
    altra = conn.execute("INSERT INTO strutture (nome, codice) VALUES ('Beta','beta')").lastrowid
    altrui = _utente(conn, 'u2@x.it', 'admin', altra)
    conn.execute("UPDATE utenti SET telegram_id=1, telegram_collegato_il='2026-12-01 09:00:00' WHERE id=?", (mio,))
    conn.execute("UPDATE utenti SET telegram_id=2, telegram_collegato_il='2026-12-01 09:00:00' WHERE id=?", (altrui,))
    conn.commit()
    _entra(client, 'adm@x.it')
    client.post(f'/admin/utenti/{altrui}/telegram/scollega')
    assert _tg(conn, altrui) == 2
    client.post(f'/admin/utenti/{mio}/telegram/scollega')
    assert _tg(conn, mio) is None


def test_solo_superadmin_scollega_un_tecnico(client, conn, admin, tecnico):
    conn.execute("UPDATE utenti SET telegram_id=7, telegram_collegato_il='2026-12-01 09:00:00' WHERE id=?", (tecnico,))
    _utente(conn, 'sup@x.it', 'superadmin')
    conn.commit()
    _entra(client, 'adm@x.it')
    client.post(f'/admin/tecnici/{tecnico}/telegram/scollega')
    assert _tg(conn, tecnico) == 7
    client.get('/logout')
    _entra(client, 'sup@x.it')
    client.post(f'/admin/tecnici/{tecnico}/telegram/scollega')
    assert _tg(conn, tecnico) is None


def test_schede_mostrano_lo_stato(client, conn, tecnico, scenario_base):
    uid = _utente(conn, 'u3@x.it', 'admin', scenario_base['struttura_id'])
    conn.execute("UPDATE utenti SET telegram_id=7, telegram_collegato_il='2026-12-01 09:00:00' WHERE id=?", (tecnico,))
    _utente(conn, 'sup@x.it', 'superadmin')
    conn.commit()
    _entra(client, 'sup@x.it')
    html = client.get(f'/admin/tecnici/{tecnico}/modifica').get_data(as_text=True)
    assert 'collegato dal 01/12/2026' in html and 'csrf_token' in html
    html = client.get(f'/admin/utenti/{uid}/modifica').get_data(as_text=True)
    assert 'Telegram: non collegato' in html


def test_menu_ha_il_mio_account(client, conn, tecnico):
    _entra(client, 'tec@x.it')
    html = client.get('/account').get_data(as_text=True)
    assert 'href="/account"' in html and 'Il mio account' in html


def test_monouso_atomico_se_il_codice_cambia_a_meta(conn, tecnico, monkeypatch):
    import telegram_collegamento as tc
    codice = genera_codice(conn, tecnico, ADESSO)
    originale = tc.trova_mittente

    def concorrente(c, email):
        # Un'altra richiesta consuma il codice tra il controllo e la scrittura.
        c.execute("UPDATE utenti SET telegram_codice_hash=NULL WHERE id=?", (tecnico,))
        return originale(c, email)
    monkeypatch.setattr(tc, 'trova_mittente', concorrente)
    assert collega(conn, 555, codice, ADESSO) is None
    assert _tg(conn, tecnico) is None


def test_eliminato_non_e_riconosciuto(conn, tecnico):
    collega(conn, 555, genera_codice(conn, tecnico, ADESSO), ADESSO)
    conn.execute("UPDATE utenti SET eliminato_il='2026-12-01 10:00:00' WHERE id=?", (tecnico,))
    conn.commit()
    assert utente_collegato(conn, 555) is None


@pytest.mark.parametrize('email,ruolo', [('tec@x.it', 'tecnico'), ('ut@x.it', 'utente')])
def test_tecnico_e_utente_non_scollegano_da_admin(client, conn, tecnico, utente_semplice, email, ruolo):
    conn.execute("UPDATE utenti SET telegram_id=9 WHERE id=?", (utente_semplice,))
    conn.commit()
    _entra(client, email)
    client.post(f'/admin/utenti/{utente_semplice}/telegram/scollega')
    assert _tg(conn, utente_semplice) == 9


def test_scheda_utente_mostra_collegato(client, conn, scenario_base):
    uid = _utente(conn, 'u4@x.it', 'admin', scenario_base['struttura_id'])
    conn.execute("UPDATE utenti SET telegram_id=7, telegram_collegato_il='2026-12-01 09:00:00' WHERE id=?", (uid,))
    _utente(conn, 'sup@x.it', 'superadmin')
    conn.commit()
    _entra(client, 'sup@x.it')
    html = client.get(f'/admin/utenti/{uid}/modifica').get_data(as_text=True)
    assert 'Telegram: collegato dal 01/12/2026' in html


def test_data_locale_e_ora_scadenza_locale(client, conn, tecnico):
    import telegram_collegamento as tc
    locale = tc.utc_a_locale(ADESSO)
    assert tc.data_locale('2026-12-03 10:00:00') == locale.strftime('%d/%m/%Y %H:%M')
    assert tc.data_locale(None) == '-'
    _entra(client, 'tec@x.it')
    html = client.post('/account/telegram/codice').get_data(as_text=True)
    ora = re.search(r'fino alle (\d\d:\d\d)', html).group(1)
    atteso = tc.utc_a_locale(datetime.now(__import__('datetime').timezone.utc).replace(tzinfo=None)
                             + tc.VALIDITA_CODICE)
    scarto = abs(datetime.strptime(ora, '%H:%M').hour * 60 + datetime.strptime(ora, '%H:%M').minute
                 - (atteso.hour * 60 + atteso.minute))
    assert min(scarto, 1440 - scarto) <= 2
