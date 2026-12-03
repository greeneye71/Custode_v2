"""Client HTTP della Bot API di Telegram (Flask-free).

Il token sta nell'URL di ogni richiesta: per questo gli URL si costruiscono
solo qui dentro, i logger di httpx/httpcore stanno a WARNING (a INFO scrivono
l'URL) e ogni errore e' rilanciato `from None`, cosi' l'eccezione originale
(il cui messaggio contiene l'URL) non resta ne' in `__cause__` ne' nel
contesto implicito.
"""
import logging
import os
from typing import Mapping

import httpx

# A INFO httpx scrive l'URL della richiesta, che contiene il token.
logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)

TOKEN_ENV = 'MEDINVENTORY_TELEGRAM_TOKEN'
MAX_BYTE_FILE = 20 * 1024 * 1024
_BASE = 'https://api.telegram.org'
_MSG_TROPPO_GRANDE = 'File troppo grande (oltre 20 MB).'


def token_da_ambiente(env: Mapping | None = None) -> str | None:
    """Token del bot dalla variabile d'ambiente; spazi tolti, vuoto => None."""
    if env is None:
        env = os.environ
    valore = (env.get(TOKEN_ENV) or '').strip()
    return valore or None


class ErroreTelegram(Exception):
    """Errore leggibile, in italiano, mai con il token dentro."""

    def __init__(self, messaggio: str, codice: int | None = None):
        super().__init__(messaggio)
        self.messaggio = messaggio
        self.codice = codice

    def __str__(self) -> str:
        return self.messaggio


class TelegramAPI:
    def __init__(self, token: str, *, transport: httpx.BaseTransport | None = None,
                 timeout: float = 15.0):
        self._token = token
        self._timeout = timeout
        self._client = httpx.Client(transport=transport, timeout=timeout)

    # -- interni -----------------------------------------------------------

    def _url(self, metodo: str) -> str:
        return f'{_BASE}/bot{self._token}/{metodo}'

    def _errore_rete(self, e: Exception) -> ErroreTelegram:
        return ErroreTelegram(f'Telegram non raggiungibile ({type(e).__name__})')

    def _errore_api(self, codice, descrizione) -> ErroreTelegram:
        try:
            codice = int(codice)
        except (TypeError, ValueError):
            codice = None
        if codice == 401:
            return ErroreTelegram('Token del bot rifiutato da Telegram.', 401)
        if codice == 409:
            return ErroreTelegram(
                'Un altro processo legge gli aggiornamenti del bot '
                '(webhook o seconda istanza).', 409)
        if (isinstance(descrizione, str) and descrizione.strip()
                and self._token not in descrizione):
            return ErroreTelegram(descrizione.strip(), codice)
        if codice is None:
            return ErroreTelegram('Risposta di Telegram non valida.')
        return ErroreTelegram(f'Errore Telegram {codice}', codice)

    def _chiama(self, metodo: str, parametri: dict | None = None,
                timeout: float | None = None):
        try:
            r = self._client.post(self._url(metodo), json=parametri or {},
                                  timeout=timeout if timeout is not None else self._timeout)
        except Exception as e:  # anche InvalidURL/StreamError: portano l'URL
            raise self._errore_rete(e) from None
        try:
            corpo = r.json()
        except ValueError:
            corpo = None
        if not isinstance(corpo, dict):
            raise self._errore_api(r.status_code, None) from None
        if not corpo.get('ok'):
            raise self._errore_api(corpo.get('error_code', r.status_code),
                                   corpo.get('description')) from None
        return corpo.get('result')

    # -- metodi pubblici ---------------------------------------------------

    def get_me(self) -> dict:
        return self._chiama('getMe')

    def get_updates(self, offset: int | None, timeout: int) -> list[dict]:
        parametri = {'timeout': timeout, 'limit': 100,
                     'allowed_updates': ['message', 'callback_query']}
        if offset is not None:
            parametri['offset'] = offset
        return self._chiama('getUpdates', parametri, timeout=timeout + 10) or []

    def send_message(self, chat_id: int, testo: str,
                     tastiera: list[list[dict]] | None = None) -> dict:
        parametri = {'chat_id': chat_id, 'text': testo}
        if tastiera:
            parametri['reply_markup'] = {'inline_keyboard': tastiera}
        return self._chiama('sendMessage', parametri)

    def answer_callback(self, callback_id: str, testo: str | None = None) -> None:
        parametri = {'callback_query_id': callback_id}
        if testo:
            parametri['text'] = testo
        self._chiama('answerCallbackQuery', parametri)

    def rimuovi_tastiera(self, chat_id: int, message_id: int) -> None:
        self._chiama('editMessageReplyMarkup', {
            'chat_id': chat_id, 'message_id': message_id,
            'reply_markup': {'inline_keyboard': []}})

    def scarica(self, file_id: str, massimo: int = MAX_BYTE_FILE) -> bytes:
        info = self._chiama('getFile', {'file_id': file_id}) or {}
        dimensione = info.get('file_size')
        if isinstance(dimensione, int) and dimensione > massimo:
            raise ErroreTelegram(_MSG_TROPPO_GRANDE)
        percorso = info.get('file_path')
        if not percorso:
            raise ErroreTelegram('Telegram non ha indicato il file da scaricare.')
        url = f'{_BASE}/file/bot{self._token}/{percorso}'
        dati = bytearray()
        try:
            with self._client.stream('GET', url) as r:
                if r.status_code != 200:
                    raise self._errore_api(r.status_code, None)
                for pezzo in r.iter_bytes():
                    dati += pezzo
                    if len(dati) > massimo:
                        raise ErroreTelegram(_MSG_TROPPO_GRANDE)
        except ErroreTelegram:
            raise
        except Exception as e:
            raise self._errore_rete(e) from None
        return bytes(dati)
