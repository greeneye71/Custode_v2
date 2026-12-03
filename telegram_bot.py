"""Bot Telegram di Custode (3.1.0): polling, comandi, coda di lavoro, stato.

Due thread daemon, avviati e fermati insieme allo scheduler:

- `telegram-polling` chiama `getUpdates`, smista ogni aggiornamento
  (`gestisci_update`) e chiude gli invii completi (`chiudi_invii_pronti`). Non
  analizza nulla, così resta reattivo anche durante un'analisi lunga.
- `telegram-lavoro` prende dalla coda (`accoda`) un lavoro alla volta e lo
  esegue (`lavora_una_volta`); i tipi di lavoro (invii, scelte) li aggiunge il
  task successivo.

L'offset di `getUpdates` si conferma solo fino all'aggiornamento aperto più
vecchio (`RegistroOffset`): con aggiornamenti aperti Telegram li
riconsegnerebbe subito a ogni chiamata, quindi il giro usa `timeout=0` e una
pausa di `PAUSA_CON_APERTI` secondi invece del long polling.

Il token non compare mai: né nei log (delle eccezioni si scrive solo il nome
del tipo, mai `exc_info`), né nello stato, né nei testi della chat.
"""
import logging
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

import telegram_collegamento
from telegram_api import ErroreTelegram, TelegramAPI, token_da_ambiente
from telegram_logica import (TESTO_AIUTO, TESTO_CODICE_ERRATO, TESTO_NON_COLLEGATO,
                             TESTO_SOLO_FILE, TESTO_TROPPI_TENTATIVI, Documento,
                             InvioRaccolto, LimiteFrequenza, Raccoglitore,
                             RegistroOffset)

logger = logging.getLogger(__name__)

PAUSA_CON_APERTI = 2.0
TIMEOUT_LUNGO = 50
ATTESA_ERRORE = 5.0
ATTESA_MASSIMA = 300.0
# Il thread di lavoro ricontrolla la coda almeno ogni tanto: un lavoro
# rimandato (`non_prima_di`) non lo sveglia nessuno.
ATTESA_LAVORO = 1.0

CODICI_ERRATI_MASSIMI = 5
FINESTRA_CODICI = 3600
INTERVALLO_RISPOSTA_NON_COLLEGATO = 60
INTERVALLO_LOG_NON_COLLEGATO = 3600

# Foto e altri media: si chiede di mandare il documento come file. Vengono
# controllati prima di `document` perché un'animazione porta anche quel campo.
TIPI_MEDIA = ('photo', 'video', 'audio', 'voice', 'sticker', 'video_note', 'animation')


def _adesso_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _una_riga(valore, massimo=200):
    return ' '.join(str(valore or '').split())[:massimo]


class Lavoro:
    """Un lavoro della coda del thread di lavoro.

    `esegui(bot)` fa il lavoro; per rimandarlo imposta `non_prima_di` (secondi
    dell'orologio del bot) e si rimette in coda con `bot.accoda(self)`.
    `update_ids()` sono gli aggiornamenti che il lavoro tiene aperti: se
    `esegui` solleva un'eccezione imprevista si concludono, così l'offset non
    resta fermo.
    """

    non_prima_di: float = 0.0

    def esegui(self, bot: 'Bot') -> None:
        raise NotImplementedError

    def update_ids(self) -> list[int]:
        return []


class Bot:
    def __init__(self, app, api, *, orologio: Callable[[], float] = time.monotonic):
        self.app = app
        self.api = api
        self.orologio = orologio
        self.registro = RegistroOffset()
        self.raccoglitore = Raccoglitore()
        self.username: str | None = None
        self._limite_codici = LimiteFrequenza(CODICI_ERRATI_MASSIMI, FINESTRA_CODICI)
        self._risposte_non_collegato = LimiteFrequenza(1, INTERVALLO_RISPOSTA_NON_COLLEGATO)
        self._log_non_collegato = LimiteFrequenza(1, INTERVALLO_LOG_NON_COLLEGATO)
        self._errori_consecutivi = 0
        self._ferma = threading.Event()
        self._coda: deque = deque()
        self._condizione = threading.Condition()
        self._thread_polling: threading.Thread | None = None
        self._thread_lavoro: threading.Thread | None = None

    # -- thread ------------------------------------------------------------

    def avvia(self) -> None:
        self._thread_polling = threading.Thread(
            target=self._ciclo_polling, name='telegram-polling', daemon=True)
        self._thread_lavoro = threading.Thread(
            target=self._ciclo_lavoro, name='telegram-lavoro', daemon=True)
        self._thread_polling.start()
        self._thread_lavoro.start()
        logger.info("Bot Telegram avviato.")

    def ferma(self, attesa: float = 5.0) -> None:
        self._ferma.set()
        with self._condizione:
            self._condizione.notify_all()
        for thread in (self._thread_polling, self._thread_lavoro):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=attesa)
        logger.info("Bot Telegram fermato.")

    def _ciclo_polling(self) -> None:
        while not self._ferma.is_set():
            self._ferma.wait(self.giro_sicuro())

    def _ciclo_lavoro(self) -> None:
        while not self._ferma.is_set():
            if self.lavora_una_volta():
                continue
            with self._condizione:
                if not self._ferma.is_set():
                    self._condizione.wait(ATTESA_LAVORO)

    # -- polling -----------------------------------------------------------

    def parametri_giro(self) -> tuple[int, float]:
        """(timeout di getUpdates, pausa prima del giro dopo)."""
        if self.registro.ha_aperti():
            # Telegram restituirebbe subito gli stessi aggiornamenti.
            return 0, PAUSA_CON_APERTI
        return TIMEOUT_LUNGO, 0.0

    def giro_sicuro(self) -> float:
        """Un giro di polling; i secondi da attendere prima del successivo."""
        try:
            if self.username is None:
                io = self.api.get_me() or {}
                self.username = str(io.get('username') or '')
            timeout, _ = self.parametri_giro()
            aggiornamenti = self.api.get_updates(self.registro.offset(), timeout)
            if self._ferma.is_set():
                # Fermato durante l'attesa: niente risposte né conferme,
                # Telegram li riconsegnerà al prossimo avvio.
                return 0.0
            for update in aggiornamenti:
                self.gestisci_update(update)
            self.chiudi_invii_pronti()
            self._errori_consecutivi = 0
            self._stato('attivo', None)
            # La pausa si decide dopo aver smistato: se ora c'è un invio
            # aperto, il giro dopo non deve tornare subito da Telegram.
            return self.parametri_giro()[1]
        except ErroreTelegram as e:
            self._errori_consecutivi += 1
            logger.warning("Bot Telegram: %s", e.messaggio)
            self._stato('errore', e.messaggio)
            if e.codice == 401:
                return ATTESA_MASSIMA
            return min(ATTESA_ERRORE * 2 ** (self._errori_consecutivi - 1), ATTESA_MASSIMA)
        except Exception as e:  # noqa: BLE001 - il ciclo non deve morire
            nome = type(e).__name__
            logger.error("Bot Telegram: errore imprevisto nel polling (%s)", nome)
            self._stato('errore', f'Errore imprevisto nel bot ({nome}).')
            return ATTESA_ERRORE

    def _stato(self, stato: str, errore: str | None) -> None:
        _imposta_stato_da(self, stato, self.username or None, errore)

    def chiudi_invii_pronti(self) -> None:
        for invio in self.raccoglitore.pronti(self.orologio()):
            try:
                self._invio_chiuso(invio)
            except Exception as e:  # noqa: BLE001
                logger.error("Bot Telegram: invio non accodato (%s)", type(e).__name__)
                self.registro.concludi(invio.update_ids)

    def _invio_chiuso(self, invio: InvioRaccolto) -> None:
        """Un invio completo. Il task 9 lo mette nella coda del thread di lavoro;
        fino ad allora si conclude senza elaborarlo."""
        self.registro.concludi(invio.update_ids)

    # -- smistamento -------------------------------------------------------

    def gestisci_update(self, update: dict) -> None:
        update_id = update.get('update_id') if isinstance(update, dict) else None
        if not isinstance(update_id, int) or isinstance(update_id, bool):
            return
        if not self.registro.prendi(update_id):
            return
        try:
            concluso = self._smista(update_id, update)
        except Exception as e:  # noqa: BLE001 - l'offset non deve fermarsi
            logger.error("Bot Telegram: aggiornamento %s non gestito (%s)",
                         update_id, type(e).__name__)
            concluso = True
        if concluso:
            self.registro.concludi([update_id])

    def _smista(self, update_id: int, update: dict) -> bool:
        """Gestisce l'aggiornamento; True se è concluso, False se resta aperto."""
        if 'callback_query' in update:
            return self._gestisci_callback(update_id, update['callback_query'])
        messaggio = update.get('message')
        if not isinstance(messaggio, dict):
            return True  # edited_message e tipi sconosciuti
        chat = messaggio.get('chat') or {}
        if chat.get('type') != 'private':
            return True
        telegram_id = (messaggio.get('from') or {}).get('id')
        chat_id = chat.get('id')
        if not isinstance(telegram_id, int) or not isinstance(chat_id, int):
            return True

        if any(tipo in messaggio for tipo in TIPI_MEDIA):
            collegato = self._collegato(telegram_id) is not None
            self._invia(chat_id, TESTO_SOLO_FILE if collegato else TESTO_AIUTO)
            return True
        if isinstance(messaggio.get('document'), dict):
            return self._documento(update_id, telegram_id, chat_id, messaggio['document'])
        testo = messaggio.get('text')
        if isinstance(testo, str):
            self._testo(telegram_id, chat_id, testo)
            return True
        self._invia(chat_id, TESTO_AIUTO)
        return True

    def _gestisci_callback(self, update_id: int, callback: dict) -> bool:
        """Bottoni inline: li gestisce il task 9. Fino ad allora conclusi."""
        return True

    def _testo(self, telegram_id: int, chat_id: int, testo: str) -> None:
        testo = testo.strip()
        if not testo.startswith('/'):
            self._invia(chat_id, TESTO_AIUTO)
            return
        parti = testo.split(maxsplit=1)
        comando = parti[0][1:].split('@', 1)[0].lower()
        argomento = parti[1].strip() if len(parti) > 1 else ''
        if comando == 'collega' and argomento:
            self._collega(telegram_id, chat_id, argomento)
        elif comando == 'scollega':
            self._scollega(telegram_id, chat_id)
        else:
            # /start, /aiuto, /collega senza codice, comandi sconosciuti.
            self._invia(chat_id, TESTO_AIUTO)

    def _collega(self, telegram_id: int, chat_id: int, codice: str) -> None:
        adesso = self.orologio()
        if self._limite_codici.bloccato(telegram_id, adesso):
            self._invia(chat_id, TESTO_TROPPI_TENTATIVI)
            return
        from models import get_db, log_attivita
        with self.app.app_context():
            try:
                mittente = telegram_collegamento.collega(
                    get_db(), telegram_id, codice, _adesso_utc())
            except sqlite3.IntegrityError:
                # Lo stesso telegram_id collegato da un'altra richiesta nello
                # stesso istante: come un codice non andato a buon fine.
                mittente = None
            if mittente is not None:
                log_attivita(mittente.id, 'telegram_collegato', 'utenti', mittente.id,
                             f'utente Telegram {telegram_id}', struttura_id=None)
        if mittente is None:
            self._limite_codici.registra(telegram_id, adesso)
            self._invia(chat_id, TESTO_CODICE_ERRATO)
        else:
            self._invia(chat_id, f"Account collegato: {mittente.nome or mittente.email}.")

    def _scollega(self, telegram_id: int, chat_id: int) -> None:
        from models import get_db, log_attivita
        with self.app.app_context():
            uid = telegram_collegamento.scollega_telegram_id(get_db(), telegram_id)
            if uid is not None:
                log_attivita(uid, 'telegram_scollegato', 'utenti', uid,
                             f'utente Telegram {telegram_id}', struttura_id=None)
        self._invia(chat_id, "Account scollegato." if uid is not None
                    else "Nessun account collegato.")

    def _collegato(self, telegram_id: int):
        from models import get_db
        with self.app.app_context():
            return telegram_collegamento.utente_collegato(get_db(), telegram_id)

    def _documento(self, update_id: int, telegram_id: int, chat_id: int,
                   documento: dict) -> bool:
        nome = _una_riga(documento.get('file_name')) or 'documento'
        if self._collegato(telegram_id) is None:
            # Nessun download: il file di uno sconosciuto non si tocca.
            adesso = self.orologio()
            if self._risposte_non_collegato.consenti(telegram_id, adesso):
                self._invia(chat_id, TESTO_NON_COLLEGATO)
            if self._log_non_collegato.consenti(telegram_id, adesso):
                from models import log_attivita
                with self.app.app_context():
                    log_attivita(None, 'telegram_non_collegato', 'telegram', None,
                                 f'utente Telegram {telegram_id}: {nome}',
                                 struttura_id=None)
            return True
        dimensione = documento.get('file_size')
        doc = Documento(update_id, str(documento.get('file_id') or ''), nome,
                        dimensione if isinstance(dimensione, int) else None)
        # Prima si chiudono gli invii fermi da oltre 5 s: un documento arrivato
        # dopo la pausa apre un invio nuovo anche se il giro non li ha ancora chiusi.
        self.chiudi_invii_pronti()
        self.raccoglitore.aggiungi(telegram_id, chat_id, doc, self.orologio())
        return False

    def _invia(self, chat_id: int, testo: str, tastiera=None):
        """Manda un messaggio; un errore si registra e non ferma nulla."""
        try:
            return self.api.send_message(chat_id, testo, tastiera)
        except ErroreTelegram as e:
            logger.warning("Bot Telegram: messaggio non inviato: %s", e.messaggio)
        except Exception as e:  # noqa: BLE001
            logger.warning("Bot Telegram: messaggio non inviato (%s)", type(e).__name__)
        return None

    # -- coda del thread di lavoro -----------------------------------------

    def accoda(self, lavoro: Lavoro) -> None:
        with self._condizione:
            self._coda.append(lavoro)
            self._condizione.notify()

    def _prossimo_lavoro(self) -> Lavoro | None:
        """Il primo lavoro pronto; gli altri restano in coda nel loro ordine."""
        adesso = self.orologio()
        with self._condizione:
            for i, lavoro in enumerate(self._coda):
                if getattr(lavoro, 'non_prima_di', 0.0) <= adesso:
                    del self._coda[i]
                    return lavoro
        return None

    def lavora_una_volta(self) -> bool:
        """Esegue un lavoro pronto; False se non ce n'è."""
        lavoro = self._prossimo_lavoro()
        if lavoro is None:
            return False
        try:
            lavoro.esegui(self)
        except Exception as e:  # noqa: BLE001 - il thread non deve morire
            logger.error("Bot Telegram: lavoro non riuscito (%s)", type(e).__name__)
            try:
                self.registro.concludi(lavoro.update_ids())
            except Exception as e2:  # noqa: BLE001
                logger.error("Bot Telegram: aggiornamenti non conclusi (%s)",
                             type(e2).__name__)
        return True


# ---------------------------------------------------------------------------
# Bot del processo
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_bot: Bot | None = None
_STATO_INIZIALE = {'stato': 'non_configurato', 'username': None, 'errore': None}
_stato_corrente = dict(_STATO_INIZIALE)


def _imposta_stato_da(bot: Bot, stato_: str, username, errore) -> None:
    """Aggiorna lo stato, ma non per un bot fermato o sostituito."""
    global _stato_corrente
    with _lock:
        if bot._ferma.is_set() or (_bot is not None and _bot is not bot):
            return
        _stato_corrente = {'stato': stato_, 'username': username, 'errore': errore}


def stato() -> dict:
    with _lock:
        return dict(_stato_corrente)


def bot_attivo() -> Bot | None:
    return _bot


def avvia(app) -> Bot | None:
    """Avvia il bot se c'è il token; un bot già avviato si ferma prima."""
    global _bot, _stato_corrente
    ferma()
    token = token_da_ambiente()
    if token is None:
        return None
    bot = Bot(app, TelegramAPI(token))
    with _lock:
        _bot = bot
        _stato_corrente = {'stato': 'avvio', 'username': None, 'errore': None}
    bot.avvia()
    return bot


def ferma() -> None:
    global _bot, _stato_corrente
    with _lock:
        bot, _bot = _bot, None
    if bot is not None:
        bot.ferma()
    with _lock:
        _stato_corrente = dict(_STATO_INIZIALE)
