"""Bot Telegram (3.1.0): polling, comandi, collegamento in chat, avvio e arresto.

API Telegram sempre finta (`FintaAPI`), orologio finto: nessuna rete, nessuna
attesa vera tranne nel test che fa girare i thread.
"""
import os
import sqlite3
import time
from datetime import datetime, timezone

import pytest

# P10: la variabile si imposta all'import del modulo, prima di ogni fixture.
# La fixture autouse di conftest.py deve toglierla dentro ogni test.
TOKEN = '123456:token-finto-del-modulo-di-test'
os.environ['MEDINVENTORY_TELEGRAM_TOKEN'] = TOKEN

import telegram_bot  # noqa: E402
import telegram_collegamento  # noqa: E402
from telegram_api import ErroreTelegram  # noqa: E402
from telegram_finta import (FintaAPI, update_callback, update_documento,  # noqa: E402
                            update_messaggio, update_testo)
from telegram_logica import (TESTO_AIUTO, TESTO_CODICE_ERRATO,  # noqa: E402
                             TESTO_NON_COLLEGATO, TESTO_SOLO_FILE,
                             TESTO_TROPPI_TENTATIVI)

TEC_TG = 424242
SCONOSCIUTO_TG = 999001
PW = 'Passw0rd!'


class Orologio:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def api():
    return FintaAPI()


@pytest.fixture
def orologio():
    return Orologio()


@pytest.fixture
def bot(app, api, orologio):
    b = telegram_bot.Bot(app, api, orologio=orologio)
    yield b
    telegram_bot.ferma()


@pytest.fixture
def amb(app):
    from werkzeug.security import generate_password_hash
    from models import execute
    with app.app_context():
        alfa = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Ospedale Alfa','ALFA',1)").lastrowid
        execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A1','A1',?)",
                (alfa,))
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tecnico@ditta.it',?,'Tino','Tecnico','tecnico',0)",
            (generate_password_hash(PW),)).lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                (tec, alfa))
    return {'alfa': alfa, 'tec': tec}


@pytest.fixture
def collegato(app, amb):
    _sql(app, "UPDATE utenti SET telegram_id = ?, telegram_collegato_il = "
              "'2026-12-01 10:00:00' WHERE id = ?", (TEC_TG, amb['tec']))
    return amb['tec']


def _sql(app, sql, parametri=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        righe = conn.execute(sql, parametri).fetchall()
        conn.commit()
        return righe
    finally:
        conn.close()


def _log(app, azione):
    return _sql(app, "SELECT * FROM log_attivita WHERE azione = ?", (azione,))


def _testi(api):
    return [t for _, t, _ in api.inviati]


# --- variabile d'ambiente, avvio e arresto ---------------------------------

def test_conftest_toglie_la_variabile():
    assert 'MEDINVENTORY_TELEGRAM_TOKEN' not in os.environ


def test_senza_token_non_parte(app):
    assert telegram_bot.avvia(app) is None
    assert telegram_bot.stato() == {'stato': 'non_configurato', 'username': None,
                                    'errore': None}
    assert telegram_bot.bot_attivo() is None


def _aspetta(condizione, entro=3.0):
    limite = time.monotonic() + entro
    while time.monotonic() < limite:
        if condizione():
            return True
        time.sleep(0.02)
    return condizione()


def test_con_token_parte_e_si_ferma(app, monkeypatch):
    finte = []

    def _api(token):
        assert token == 'token-di-prova'
        finta = FintaAPI()
        finta.pausa_vuota = 0.02
        finte.append(finta)
        return finta
    monkeypatch.setenv('MEDINVENTORY_TELEGRAM_TOKEN', '  token-di-prova  ')
    monkeypatch.setattr(telegram_bot, 'TelegramAPI', _api)
    try:
        primo = telegram_bot.avvia(app)
        assert primo is not None and telegram_bot.bot_attivo() is primo
        assert _aspetta(lambda: telegram_bot.stato()['stato'] == 'attivo')
        assert telegram_bot.stato()['username'] == 'custode_bot'
        assert primo._thread_polling.name == 'telegram-polling'
        assert primo._thread_lavoro.name == 'telegram-lavoro'
        assert primo._thread_polling.daemon and primo._thread_lavoro.daemon

        # Un secondo avvio (init_scheduler chiamato due volte) ferma il primo.
        secondo = telegram_bot.avvia(app)
        assert secondo is not primo and telegram_bot.bot_attivo() is secondo
        assert not primo._thread_polling.is_alive()
        assert not primo._thread_lavoro.is_alive()
    finally:
        telegram_bot.ferma()
    assert not secondo._thread_polling.is_alive()
    assert not secondo._thread_lavoro.is_alive()
    assert telegram_bot.bot_attivo() is None
    assert telegram_bot.stato()['stato'] == 'non_configurato'


def test_scheduler_avvia_e_ferma_il_bot(app, monkeypatch):
    import scheduler
    chiamate = []

    class SchedulerFinto:
        def __init__(self, app):
            pass

        def start(self):
            chiamate.append('scheduler.start')

        def stop(self):
            chiamate.append('scheduler.stop')
    monkeypatch.setattr(scheduler, 'BackgroundScheduler', SchedulerFinto)
    monkeypatch.setattr(telegram_bot, 'avvia', lambda a: chiamate.append(('avvia', a)))
    monkeypatch.setattr(telegram_bot, 'ferma', lambda: chiamate.append('ferma'))
    monkeypatch.setattr(scheduler, '_scheduler', None)
    scheduler.init_scheduler(app)
    scheduler.stop_scheduler()
    assert chiamate == ['scheduler.start', ('avvia', app), 'scheduler.stop', 'ferma']


# --- ciclo di polling ------------------------------------------------------

def test_parametri_giro(bot, collegato):
    assert bot.parametri_giro() == (50, 0.0)
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv'))
    assert bot.parametri_giro() == (0, 2.0)


def test_con_aggiornamenti_aperti_niente_long_polling(bot, api, collegato):
    assert bot.giro_sicuro() == 0.0
    assert api.timeout_usati[-1] == 50
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv'))
    assert bot.giro_sicuro() == 2.0
    assert api.timeout_usati[-1] == 0


def test_giro_legge_username_e_gestisce_gli_update(bot, api, amb):
    api.aggiornamenti = [update_testo(5, SCONOSCIUTO_TG, '/aiuto')]
    assert bot.giro_sicuro() == 0.0
    assert telegram_bot.stato() == {'stato': 'attivo', 'username': 'custode_bot',
                                    'errore': None}
    assert _testi(api) == [TESTO_AIUTO]
    assert bot.registro.offset() == 6
    bot.giro_sicuro()
    assert api.aggiornamenti == [] and _testi(api) == [TESTO_AIUTO]


def test_errore_di_polling_stato_senza_token(bot, api):
    api.errore_prossimo = ErroreTelegram('Token del bot rifiutato da Telegram.', 401)
    assert bot.giro_sicuro() == 300
    assert telegram_bot.stato()['stato'] == 'errore'
    assert TOKEN not in telegram_bot.stato()['errore']
    assert telegram_bot.stato()['errore'] == 'Token del bot rifiutato da Telegram.'


def test_errori_consecutivi_attesa_raddoppiata(bot, api):
    attese = []
    for _ in range(8):
        api.errore_prossimo = ErroreTelegram('Telegram non raggiungibile (ConnectError)')
        attese.append(bot.giro_sicuro())
    assert attese == [5, 10, 20, 40, 80, 160, 300, 300]
    assert bot.giro_sicuro() == 0.0
    assert telegram_bot.stato()['stato'] == 'attivo'
    api.errore_prossimo = ErroreTelegram('Telegram non raggiungibile (ConnectError)')
    assert bot.giro_sicuro() == 5


def test_errore_imprevisto_nel_giro(bot, api, monkeypatch, caplog):
    def _rotto(offset, timeout):
        raise RuntimeError(f'dettaglio con {TOKEN}')
    monkeypatch.setattr(api, 'get_updates', _rotto)
    assert bot.giro_sicuro() == 5.0
    stato = telegram_bot.stato()
    assert stato['stato'] == 'errore' and TOKEN not in stato['errore']
    assert 'RuntimeError' in caplog.text and TOKEN not in caplog.text


def test_handler_che_fallisce_conclude_l_update(bot, api, collegato, monkeypatch, caplog):
    def _rotto(conn, telegram_id):
        raise RuntimeError(f'segreto {TOKEN}')
    monkeypatch.setattr(telegram_collegamento, 'utente_collegato', _rotto)
    api.aggiornamenti = [update_documento(10, TEC_TG, 'a.csv')]
    assert bot.giro_sicuro() == 0.0
    assert bot.registro.offset() == 11 and not bot.registro.ha_aperti()
    assert 'RuntimeError' in caplog.text and TOKEN not in caplog.text


# --- smistamento -----------------------------------------------------------

def test_chat_di_gruppo_ignorata(bot, api):
    bot.gestisci_update(update_testo(1, 99, '/aiuto', chat='group'))
    assert api.inviati == [] and bot.registro.offset() == 2


def test_modifiche_e_tipi_sconosciuti_ignorati(bot, api):
    bot.gestisci_update({'update_id': 1, 'edited_message': {
        'from': {'id': 99}, 'chat': {'id': 99, 'type': 'private'}, 'text': '/aiuto'}})
    bot.gestisci_update({'update_id': 2, 'channel_post': {}})
    assert api.inviati == [] and bot.registro.offset() == 3


def test_aiuto_non_nomina_strutture(bot, api, amb):
    for n, testo in enumerate(['/start', '/aiuto', 'ciao', '/aiuto@custode_bot'], 1):
        bot.gestisci_update(update_testo(n, SCONOSCIUTO_TG, testo))
        assert api.inviati[-1][0] == SCONOSCIUTO_TG
        assert api.inviati[-1][1] == TESTO_AIUTO
        assert 'Ospedale Alfa' not in api.inviati[-1][1] and '/collega' in api.inviati[-1][1]
    assert bot.registro.offset() == 5


def _codice(app, uid):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return telegram_collegamento.genera_codice(
            conn, uid, datetime.now(timezone.utc).replace(tzinfo=None))
    finally:
        conn.close()


def test_collega_con_codice(bot, api, app, amb):
    codice = _codice(app, amb['tec'])
    bot.gestisci_update(update_testo(1, TEC_TG, f'/collega {codice}'))
    assert api.inviati[-1][1] == 'Account collegato: Tino Tecnico.'
    riga = _sql(app, "SELECT telegram_id FROM utenti WHERE id = ?", (amb['tec'],))[0]
    assert riga['telegram_id'] == TEC_TG
    log = _log(app, 'telegram_collegato')
    assert len(log) == 1 and log[0]['utente_id'] == amb['tec']
    assert log[0]['dettagli'] == f'utente Telegram {TEC_TG}'
    assert log[0]['struttura_id'] is None and codice not in (log[0]['dettagli'] or '')
    assert bot.registro.offset() == 2


def test_collega_codice_errato(bot, api, app, amb):
    _codice(app, amb['tec'])
    bot.gestisci_update(update_testo(1, TEC_TG, '/collega 00000000'))
    assert api.inviati[-1][1] == TESTO_CODICE_ERRATO
    assert _log(app, 'telegram_collegato') == []


def test_sesto_codice_errato_non_verificato(bot, api, monkeypatch):
    for n in range(1, 6):
        bot.gestisci_update(update_testo(n, TEC_TG, '/collega 00000000'))
        assert api.inviati[-1][1] == TESTO_CODICE_ERRATO

    def _vietata(*a, **k):
        pytest.fail('collega() non doveva essere chiamata')
    monkeypatch.setattr(telegram_collegamento, 'collega', _vietata)
    bot.gestisci_update(update_testo(6, TEC_TG, '/collega 12345678'))
    assert api.inviati[-1][1] == 'Troppi tentativi, riprova più tardi.'
    assert api.inviati[-1][1] == TESTO_TROPPI_TENTATIVI
    # Il limite e' per utente Telegram: un altro utente prova ancora.
    monkeypatch.undo()
    bot.gestisci_update(update_testo(7, SCONOSCIUTO_TG, '/collega 00000000'))
    assert api.inviati[-1][1] == TESTO_CODICE_ERRATO


def test_limite_codici_dopo_un_ora(bot, api, orologio):
    for n in range(1, 6):
        bot.gestisci_update(update_testo(n, TEC_TG, '/collega 00000000'))
    orologio.t += 3601
    bot.gestisci_update(update_testo(6, TEC_TG, '/collega 00000000'))
    assert api.inviati[-1][1] == TESTO_CODICE_ERRATO


def test_collega_integrity_error_e_un_fallimento(bot, api, monkeypatch):
    def _conflitto(conn, telegram_id, codice, adesso):
        assert adesso.tzinfo is None
        raise sqlite3.IntegrityError('UNIQUE constraint failed: utenti.telegram_id')
    monkeypatch.setattr(telegram_collegamento, 'collega', _conflitto)
    bot.gestisci_update(update_testo(1, TEC_TG, '/collega 12345678'))
    assert api.inviati[-1][1] == TESTO_CODICE_ERRATO
    assert bot.registro.offset() == 2


def test_collega_senza_codice_non_conta_come_tentativo(bot, api, monkeypatch):
    monkeypatch.setattr(telegram_collegamento, 'collega',
                        lambda *a: pytest.fail('nessun codice da verificare'))
    for n in range(1, 8):
        bot.gestisci_update(update_testo(n, TEC_TG, '/collega'))
        assert api.inviati[-1][1] == TESTO_AIUTO


def test_scollega(bot, api, app, collegato):
    bot.gestisci_update(update_testo(1, TEC_TG, '/scollega'))
    assert api.inviati[-1][1] == 'Account scollegato.'
    riga = _sql(app, "SELECT telegram_id FROM utenti WHERE id = ?", (collegato,))[0]
    assert riga['telegram_id'] is None
    log = _log(app, 'telegram_scollegato')
    assert len(log) == 1 and log[0]['utente_id'] == collegato
    bot.gestisci_update(update_testo(2, TEC_TG, '/scollega'))
    assert api.inviati[-1][1] == 'Nessun account collegato.'
    assert len(_log(app, 'telegram_scollegato')) == 1


# --- aggiornamenti riconsegnati dopo un riavvio ---------------------------

def test_comandi_anteriori_all_avvio_conclusi_senza_azione(bot, api, app, collegato):
    vecchia = int(bot.avviato_il) - 3600
    bot.gestisci_update(update_testo(1, TEC_TG, '/scollega', date=vecchia))
    bot.gestisci_update(update_testo(2, TEC_TG, '/collega 00000000', date=vecchia))
    bot.gestisci_update(update_testo(3, TEC_TG, '/aiuto', date=vecchia))
    assert api.inviati == []
    assert bot.registro.offset() == 4
    riga = _sql(app, "SELECT telegram_id FROM utenti WHERE id = ?", (collegato,))[0]
    assert riga['telegram_id'] == TEC_TG
    assert _log(app, 'telegram_scollegato') == []
    # Il /collega vecchio non e' un tentativo: altri cinque codici errati
    # ricevono ancora "codice non valido", non "troppi tentativi".
    for n in range(4, 9):
        bot.gestisci_update(update_testo(n, TEC_TG, '/collega 00000000'))
        assert api.inviati[-1][1] == TESTO_CODICE_ERRATO


def test_comando_appena_prima_dell_avvio_nella_tolleranza(bot, api):
    # Pochi secondi di differenza fra l'orologio locale e quello di Telegram.
    data = int(bot.avviato_il) - telegram_bot.TOLLERANZA_OROLOGIO + 1
    bot.gestisci_update(update_testo(1, SCONOSCIUTO_TG, '/aiuto', date=data))
    assert api.inviati[-1][1] == TESTO_AIUTO


def test_documento_anteriore_all_avvio_non_scartato(bot, api, collegato):
    vecchia = int(bot.avviato_il) - 3600
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv', date=vecchia))
    # Raccolto nell'invio (resta aperto): ci pensa il doppione SHA-256.
    assert bot.registro.offset() == 10 and bot.registro.ha_aperti()


def test_file_da_sconosciuto_non_scaricato(bot, api, app, orologio):
    bot.gestisci_update(update_documento(1, SCONOSCIUTO_TG, 'a.pdf'))
    orologio.t += 1
    bot.gestisci_update(update_documento(2, SCONOSCIUTO_TG, 'b.pdf'))
    assert api.scaricati == []
    assert api.inviati[0][1] == 'Account non collegato: usa /collega'
    assert api.inviati[0][1] == TESTO_NON_COLLEGATO
    assert len(api.inviati) == 1
    log = _log(app, 'telegram_non_collegato')
    assert len(log) == 1 and log[0]['utente_id'] is None
    assert log[0]['dettagli'] == f'utente Telegram {SCONOSCIUTO_TG}: a.pdf'
    assert log[0]['entita'] == 'telegram' and log[0]['struttura_id'] is None
    assert bot.registro.offset() == 3 and not bot.registro.ha_aperti()
    # Dopo un minuto si risponde di nuovo, ma il log resta a una riga l'ora.
    orologio.t += 60
    bot.gestisci_update(update_documento(3, SCONOSCIUTO_TG, 'c.pdf'))
    assert len(api.inviati) == 2 and len(_log(app, 'telegram_non_collegato')) == 1
    orologio.t += 3600
    bot.gestisci_update(update_documento(4, SCONOSCIUTO_TG, 'd.pdf'))
    assert len(_log(app, 'telegram_non_collegato')) == 2


def test_file_da_utente_disattivato_come_sconosciuto(bot, api, app, collegato):
    _sql(app, "UPDATE utenti SET attivo = 0 WHERE id = ?", (collegato,))
    bot.gestisci_update(update_documento(1, TEC_TG, 'a.csv'))
    assert _testi(api) == [TESTO_NON_COLLEGATO] and not bot.registro.ha_aperti()


def test_foto_da_collegato_chiede_il_file(bot, api, collegato):
    for n, campi in enumerate([{'photo': [{'file_id': 'f'}]}, {'video': {}}, {'audio': {}},
                               {'voice': {}}, {'sticker': {}}], 1):
        bot.gestisci_update(update_messaggio(n, TEC_TG, campi))
        assert api.inviati[-1][1] == TESTO_SOLO_FILE
    assert api.scaricati == [] and bot.registro.offset() == 6


def test_foto_da_non_collegato_risposta_d_aiuto(bot, api, amb):
    bot.gestisci_update(update_messaggio(1, SCONOSCIUTO_TG, {'photo': [{'file_id': 'f'}]}))
    bot.gestisci_update(update_messaggio(2, SCONOSCIUTO_TG, {'location': {}}))
    assert _testi(api) == [TESTO_AIUTO, TESTO_AIUTO]
    assert api.scaricati == [] and bot.registro.offset() == 3


def test_stesso_update_una_sola_volta(bot, api):
    bot.gestisci_update(update_testo(1, TEC_TG, '/aiuto'))
    bot.gestisci_update(update_testo(1, TEC_TG, '/aiuto'))
    assert len(api.inviati) == 1


def test_offset_non_supera_un_invio_aperto(bot, api, collegato):
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv'))
    bot.gestisci_update(update_testo(11, TEC_TG, '/aiuto'))
    assert bot.registro.offset() == 10
    assert api.scaricati == []


def test_invio_si_chiude_dopo_cinque_secondi(bot, api, collegato, orologio, monkeypatch):
    chiusi = []
    monkeypatch.setattr(bot, '_invio_chiuso', chiusi.append)
    bot.gestisci_update(update_documento(10, TEC_TG, 'a.csv'))
    orologio.t += 3
    bot.gestisci_update(update_documento(11, TEC_TG, 'b.csv'))
    bot.chiudi_invii_pronti()
    assert chiusi == []
    # Oltre 5 s di pausa: il documento dopo apre un invio nuovo, anche se il
    # giro di polling non ha ancora chiuso il precedente.
    orologio.t += 6
    bot.gestisci_update(update_documento(12, TEC_TG, 'c.csv'))
    assert len(chiusi) == 1
    assert [d.nome for d in chiusi[0].documenti] == ['a.csv', 'b.csv']
    assert chiusi[0].update_ids == [10, 11] and chiusi[0].chat_id == TEC_TG
    orologio.t += 6
    bot.chiudi_invii_pronti()
    assert [d.nome for d in chiusi[1].documenti] == ['c.csv']


def test_invio_messaggio_fallito_non_blocca_l_offset(bot, api, caplog):
    api.errore_prossimo = ErroreTelegram('Telegram non raggiungibile (ReadTimeout)')
    bot.gestisci_update(update_testo(1, TEC_TG, '/aiuto'))
    assert api.inviati == [] and bot.registro.offset() == 2
    assert 'Telegram non raggiungibile' in caplog.text


def test_callback_conclusa(bot, api):
    bot.gestisci_update(update_callback(1, TEC_TG, 'x:1'))
    assert bot.registro.offset() == 2


# --- coda del thread di lavoro ---------------------------------------------

class LavoroFinto(telegram_bot.Lavoro):
    def __init__(self, registro, ids=(), non_prima_di=0.0, errore=None):
        self.registro = registro
        self.ids = list(ids)
        self.non_prima_di = non_prima_di
        self.errore = errore

    def esegui(self, bot):
        self.registro.append(self)
        if self.errore:
            raise self.errore

    def update_ids(self):
        return self.ids


def test_coda_vuota(bot):
    assert bot.lavora_una_volta() is False


def test_coda_rispetta_non_prima_di_e_l_ordine(bot, orologio):
    fatti = []
    dopo = LavoroFinto(fatti, non_prima_di=orologio.t + 60)
    primo, secondo = LavoroFinto(fatti), LavoroFinto(fatti)
    bot.accoda(dopo)
    bot.accoda(primo)
    bot.accoda(secondo)
    assert bot.lavora_una_volta() and bot.lavora_una_volta()
    assert fatti == [primo, secondo]
    assert bot.lavora_una_volta() is False
    orologio.t += 61
    assert bot.lavora_una_volta() and fatti[-1] is dopo


def test_lavoro_che_fallisce_conclude_i_suoi_update(bot, caplog):
    bot.registro.prendi(7)
    bot.accoda(LavoroFinto([], ids=[7], errore=RuntimeError(f'x {TOKEN}')))
    assert bot.lavora_una_volta() is True
    assert bot.registro.offset() == 8
    assert 'RuntimeError' in caplog.text and TOKEN not in caplog.text


# --- pagina "Il mio account" -----------------------------------------------

def test_pagina_account_mostra_lo_username(client, bot, api, amb):
    client.post('/login', data={'email': 'tecnico@ditta.it', 'password': PW})
    html = client.get('/account').get_data(as_text=True)
    assert '@custode_bot' not in html
    bot.giro_sicuro()
    assert telegram_bot.stato()['stato'] == 'attivo'
    html = client.get('/account').get_data(as_text=True)
    assert '@custode_bot' in html
    html = client.post('/account/telegram/codice').get_data(as_text=True)
    assert 'Apri @custode_bot su Telegram' in html
