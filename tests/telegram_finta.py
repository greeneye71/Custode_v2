"""Supporto condiviso dai test Telegram (3.1.0).

Niente rete: qui vivono gli oggetti finti e i contesti che i test del bot
usano al posto dell'API vera e del thread di lavoro.
"""
import itertools
import sqlite3
import time

import ai_service
from import_email import ContestoMessaggio
from riconoscimento_struttura import perimetro, trova_mittente
from telegram_api import MAX_BYTE_FILE, ErroreTelegram


class FintaAPI:
    """Stessa interfaccia di `TelegramAPI`, senza rete.

    - `aggiornamenti`: gli update che Telegram consegnerebbe; `get_updates`
      con un offset scarta (conferma) quelli precedenti, come Telegram.
    - `errore_prossimo`: sollevato dalla prossima chiamata, qualunque sia.
    - Registri: `inviati` (chat_id, testo, tastiera), `scaricati` (file_id),
      `risposte_callback` (callback_id, testo), `tastiere_rimosse`
      (chat_id, message_id), `timeout_usati` (timeout di ogni getUpdates).
    - `pausa_vuota`: secondi di attesa di un getUpdates senza risultati con
      timeout > 0, per i test che fanno girare davvero il thread di polling.
    """

    def __init__(self, username='custode_bot'):
        self.username = username
        self.aggiornamenti: list[dict] = []
        self.inviati: list[tuple] = []
        self.scaricati: list[str] = []
        self.risposte_callback: list[tuple] = []
        self.tastiere_rimosse: list[tuple] = []
        self.timeout_usati: list[int] = []
        self.file: dict[str, bytes] = {}
        self.errore_prossimo: ErroreTelegram | None = None
        self.pausa_vuota = 0.0
        self._message_id = itertools.count(1000)

    def _forse_errore(self):
        errore, self.errore_prossimo = self.errore_prossimo, None
        if errore is not None:
            raise errore

    def get_me(self) -> dict:
        self._forse_errore()
        return {'id': 1, 'is_bot': True, 'username': self.username}

    def get_updates(self, offset, timeout) -> list[dict]:
        self._forse_errore()
        self.timeout_usati.append(timeout)
        if offset is not None:
            self.aggiornamenti = [u for u in self.aggiornamenti if u['update_id'] >= offset]
        risultato = list(self.aggiornamenti)
        if not risultato and timeout > 0 and self.pausa_vuota:
            time.sleep(self.pausa_vuota)
        return risultato

    def send_message(self, chat_id, testo, tastiera=None) -> dict:
        self._forse_errore()
        self.inviati.append((chat_id, testo, tastiera))
        return {'message_id': next(self._message_id), 'chat': {'id': chat_id}}

    def answer_callback(self, callback_id, testo=None) -> None:
        self._forse_errore()
        self.risposte_callback.append((callback_id, testo))

    def rimuovi_tastiera(self, chat_id, message_id) -> None:
        self._forse_errore()
        self.tastiere_rimosse.append((chat_id, message_id))

    def scarica(self, file_id, massimo=MAX_BYTE_FILE) -> bytes:
        self._forse_errore()
        self.scaricati.append(file_id)
        if file_id not in self.file:
            raise ErroreTelegram('Telegram non ha indicato il file da scaricare.')
        dati = self.file[file_id]
        if len(dati) > massimo:
            raise ErroreTelegram('File troppo grande (oltre 20 MB).')
        return dati


def _chat(telegram_id, chat):
    return {'id': telegram_id if chat == 'private' else -telegram_id, 'type': chat}


def update_messaggio(update_id, telegram_id, campi, *, chat='private', date=None) -> dict:
    """Un update `message` con i campi dati (testo, documento, foto...).

    `date` (secondi unix, come Telegram): adesso, se non indicata.
    """
    messaggio = {'message_id': update_id, 'date': _data(date),
                 'from': {'id': telegram_id, 'is_bot': False, 'first_name': 'T'},
                 'chat': _chat(telegram_id, chat)}
    messaggio.update(campi)
    return {'update_id': update_id, 'message': messaggio}


def _data(date):
    return int(time.time()) if date is None else date


def update_documento(update_id, telegram_id, nome, *, file_id=None, dimensione=None,
                     chat='private', date=None) -> dict:
    documento = {'file_id': file_id or f'file-{update_id}', 'file_name': nome}
    if dimensione is not None:
        documento['file_size'] = dimensione
    return update_messaggio(update_id, telegram_id, {'document': documento}, chat=chat,
                            date=date)


def update_testo(update_id, telegram_id, testo, *, chat='private', date=None) -> dict:
    return update_messaggio(update_id, telegram_id, {'text': testo}, chat=chat, date=date)


def update_callback(update_id, telegram_id, data, *, message_id=1000,
                    chat='private', callback_id=None, date=None) -> dict:
    """Un bottone premuto; `date` e' quella del messaggio con la tastiera."""
    return {'update_id': update_id, 'callback_query': {
        'id': callback_id or f'cb-{update_id}',
        'from': {'id': telegram_id, 'is_bot': False, 'first_name': 'T'},
        'message': {'message_id': message_id, 'date': _data(date),
                    'chat': _chat(telegram_id, chat)},
        'data': data}}


def contesto(app, email: str, *, canale='telegram',
             chiedi_divisione=True) -> ContestoMessaggio:
    """Il contesto di un invio dell'utente `email`, come lo costruisce la mail.

    Perimetro e configurazione IA del riconoscimento come in
    `import_email.elabora_messaggio` (installazione multi-struttura), oggetto
    'Telegram' e indirizzo = email dell'account collegato.
    """
    app_config = app.config['APP_CONFIG']
    db_path = app.config['DATABASE_PATH']
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        mittente = trova_mittente(conn, email)
        assert mittente is not None, f"{email} non e' un mittente ammesso"
        strutture = perimetro(conn, mittente, None)
    finally:
        conn.close()
    with app.app_context():
        cfg_sistema = ai_service.get_ai_config(struttura_id=None, config=app_config)
    return ContestoMessaggio(
        mittente=mittente, perimetro=strutture, oggetto='Telegram', indirizzo=email,
        app_config=app_config, cfg_sistema=cfg_sistema, struttura_fissa=None,
        uploads_path=app.config['UPLOADS_PATH'], db_path=db_path,
        canale=canale, chiedi_divisione=chiedi_divisione)
