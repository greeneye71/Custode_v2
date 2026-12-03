"""Bot Telegram di Custode (3.1.0): polling, comandi, coda di lavoro, stato.

Due thread daemon, avviati e fermati insieme allo scheduler:

- `telegram-polling` chiama `getUpdates`, smista ogni aggiornamento
  (`gestisci_update`) e chiude gli invii completi (`chiudi_invii_pronti`). Non
  analizza nulla, così resta reattivo anche durante un'analisi lunga.
- `telegram-lavoro` prende dalla coda (`accoda`) un lavoro alla volta e lo
  esegue (`lavora_una_volta`): un invio chiuso (`_LavoroInvio`) o la scelta
  di un bottone da applicare (`_LavoroScelta`). Coda delle analisi piena: il
  lavoro torna in fondo alla coda e si riprova dopo `RITARDO_CODA_PIENA`
  secondi, senza fermare quelli degli altri.

Il mittente si rilegge dal database a ogni lavoro: disattivato, eliminato o
passato a un ruolo non ammesso fra l'arrivo e l'elaborazione e' uno
sconosciuto, e nulla viene salvato o scelto a suo nome. In chat solo l'esito
per file (`testo_esito`): mai motivi, anomalie, link o strutture fuori dal
suo perimetro.

L'offset di `getUpdates` si conferma solo fino all'aggiornamento aperto più
vecchio (`RegistroOffset`): con aggiornamenti aperti Telegram li
riconsegnerebbe subito a ogni chiamata, quindi il giro usa `timeout=0` e una
pausa di `PAUSA_CON_APERTI` secondi invece del long polling.

Il token non compare mai: né nei log (delle eccezioni si scrive solo il nome
del tipo, mai `exc_info`), né nello stato, né nei testi della chat.
"""
import hashlib
import io
import logging
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import telegram_collegamento
from riepilogo_import_email import RiepilogoMessaggio, VoceFile
from telegram_api import MAX_BYTE_FILE, ErroreTelegram, TelegramAPI, token_da_ambiente
from telegram_logica import (TESTO_AIUTO, TESTO_ALTRO, TESTO_CODA_PIENA,
                             TESTO_CODICE_ERRATO, TESTO_NON_COLLEGATO,
                             TESTO_NON_DISPONIBILE, TESTO_SCELTA_IN_CORSO,
                             TESTO_SCELTA_NON_VALIDA, TESTO_SOLO_FILE,
                             TESTO_TROPPI_TENTATIVI, Callback,
                             Documento, InvioRaccolto, LimiteFrequenza, Raccoglitore,
                             RegistroOffset, codifica_altro, codifica_divisione,
                             codifica_struttura, decodifica, dividi, tastiera,
                             testo_esito, testo_ricevuti)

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

# Comandi e bottoni piu' vecchi dell'avvio del bot non si eseguono: l'offset
# si conferma solo fino all'aggiornamento aperto piu' vecchio, quindi dopo un
# riavvio Telegram riconsegna anche aggiornamenti gia' conclusi (un /scollega,
# un /collega, un bottone). La `date` di Telegram e' in secondi unix, l'ora
# del server Telegram: qualche secondo di tolleranza per l'orologio locale.
TOLLERANZA_OROLOGIO = 5

# Foto e altri media: si chiede di mandare il documento come file. Vengono
# controllati prima di `document` perché un'animazione porta anche quel campo.
TIPI_MEDIA = ('photo', 'video', 'audio', 'voice', 'sticker', 'video_note', 'animation')

# Coda delle analisi piena: l'invio (o la scelta) si riprova dopo un minuto.
RITARDO_CODA_PIENA = 60.0
TESTO_ERRORE_IMPREVISTO = "Errore imprevisto: riprova più tardi."
NOTA_TROPPO_GRANDE = 'File troppo grande (oltre 20 MB).'
NOTA_DOWNLOAD_FALLITO = 'download non riuscito'
NOTA_FORMATO = 'formato non supportato'
NOTA_OLTRE = 'oltre i 10 file per invio'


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


def _ricevuto_il() -> str:
    return datetime.now().strftime('%d/%m/%Y %H:%M')


@dataclass(eq=False)
class _LavoroInvio(Lavoro):
    """Un invio chiuso: download, `elabora_allegati`, esito, scelte, riepilogo.

    `allegati` resta None fino al primo giro (download e controlli si fanno
    una volta sola); dopo una coda piena il lavoro si riprende con gli stessi
    allegati, e `concluse` tiene le voci gia' definitive dei giri precedenti.

    Memoria: un invio che aspetta uno slot di analisi tiene in memoria i suoi
    allegati, fino a 10 file da 20 MB (200 MB) per ogni mittente in attesa.
    Accettabile per pochi tecnici; con molti mittenti in coda andrebbero
    parcheggiati su disco.
    """
    invio: InvioRaccolto
    allegati: list | None = None
    voci_iniziali: list = field(default_factory=list)
    concluse: list = field(default_factory=list)
    avvisato_coda: bool = False
    non_prima_di: float = 0.0
    ricevuto_il: str = field(default_factory=_ricevuto_il)
    # Il mittente dell'ultimo giro: serve a chiudere le voci gia' concluse se
    # un giro successivo si ferma (utente scollegato, IA non piu' pronta).
    mittente: object = None

    def update_ids(self) -> list[int]:
        return list(self.invio.update_ids)

    def esegui(self, bot: 'Bot') -> None:
        try:
            bot._elabora_invio(self)
        except Exception as e:  # noqa: BLE001
            logger.error("Bot Telegram: invio non elaborato (%s)", type(e).__name__)
            bot._invia(self.invio.chat_id, TESTO_ERRORE_IMPREVISTO)
            bot.registro.concludi(self.update_ids())


@dataclass(eq=False)
class _LavoroScelta(Lavoro):
    """Una scelta dai bottoni: `applica_scelta` una volta, poi `rianalizza`.

    `update_id` e' la callback che resta aperta finche' la scelta non e'
    conclusa (None per una scelta automatica). La tastiera si toglie quando il
    lavoro entra in coda, non qui.
    """
    callback: Callback
    telegram_id: int
    chat_id: int
    update_id: int | None
    applicata: bool = False
    avvisato_coda: bool = False
    non_prima_di: float = 0.0
    ricevuto_il: str = field(default_factory=_ricevuto_il)

    def update_ids(self) -> list[int]:
        return [] if self.update_id is None else [self.update_id]

    def esegui(self, bot: 'Bot') -> None:
        try:
            bot._elabora_scelta(self)
        except Exception as e:  # noqa: BLE001
            logger.error("Bot Telegram: scelta non elaborata (%s)", type(e).__name__)
            bot._invia(self.chat_id, TESTO_ERRORE_IMPREVISTO)
            bot.registro.concludi(self.update_ids())


def _connessione(app) -> sqlite3.Connection:
    conn = sqlite3.connect(app.config['DATABASE_PATH'], timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _destinazioni(conn, voci) -> dict[int, tuple[str | None, str | None]]:
    """Struttura e divisione attuali degli import delle voci, dal database."""
    ids = sorted({v.import_id for v in voci if v.import_id is not None})
    if not ids:
        return {}
    righe = conn.execute(
        "SELECT ih.id, s.nome AS struttura, d.nome AS divisione FROM import_history ih "
        "LEFT JOIN strutture s ON s.id = ih.struttura_id "
        "LEFT JOIN divisioni d ON d.id = ih.divisione_id "
        f"WHERE ih.id IN ({','.join('?' * len(ids))})", ids).fetchall()
    return {r['id']: (r['struttura'], r['divisione']) for r in righe}


def _definitiva(voce) -> bool:
    """Dopo una coda piena: la voce resta com'e' o il file va ritentato?

    Restano le voci senza file (formato, dimensione, download) e quelle con
    un import vivo; un file fallito o rimandato si ritenta al giro dopo,
    cosi' l'esito finale non lo elenca due volte.
    """
    if voce.hash_sha256 is None:
        return True
    return voce.import_id is not None and voce.esito not in ('fallito', 'rimandato')


def _unisci(concluse, voci) -> list:
    """Le voci finali dell'invio: quelle dei giri precedenti, poi le nuove.

    Un file concluso a un giro precedente torna come "già ricevuto": quella
    voce si toglie (una per file concluso, a parita' di nome prima), cosi'
    resta un "già ricevuto" vero, come un doppione nello stesso invio.
    """
    da_togliere = [c for c in concluse if c.hash_sha256 is not None]
    finali = list(concluse)
    for v in voci:
        if v.esito == 'gia_ricevuto' and v.hash_sha256 is not None:
            uguali = [c for c in da_togliere if c.hash_sha256 == v.hash_sha256]
            scelta = next((c for c in uguali if c.filename == v.filename),
                          uguali[0] if uguali else None)
            if scelta is not None:
                da_togliere = [c for c in da_togliere if c is not scelta]
                continue
        finali.append(v)
    return finali


class Bot:
    def __init__(self, app, api, *, orologio: Callable[[], float] = time.monotonic,
                 avviato_il: float | None = None):
        self.app = app
        self.api = api
        self.orologio = orologio
        # Secondi unix (come la `date` di Telegram), non `orologio`.
        self.avviato_il = time.time() if avviato_il is None else avviato_il
        self.registro = RegistroOffset()
        self.raccoglitore = Raccoglitore()
        self.username: str | None = None
        self._limite_codici = LimiteFrequenza(CODICI_ERRATI_MASSIMI, FINESTRA_CODICI)
        self._risposte_non_collegato = LimiteFrequenza(1, INTERVALLO_RISPOSTA_NON_COLLEGATO)
        self._log_non_collegato = LimiteFrequenza(1, INTERVALLO_LOG_NON_COLLEGATO)
        self._errori_consecutivi = 0
        self._ferma = threading.Event()
        self._coda: deque = deque()
        # Il lavoro che il thread di lavoro sta eseguendo (fuori dalla coda).
        self._in_esecuzione: Lavoro | None = None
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
        """Un invio completo: conferma di ricezione, poi nella coda di lavoro.

        Gli aggiornamenti restano aperti finche' il lavoro non e' concluso.
        """
        self._invia(invio.chat_id, testo_ricevuti(len(invio.documenti) + len(invio.oltre)))
        self.accoda(_LavoroInvio(invio))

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

        if 'document' not in messaggio and self._precedente_all_avvio(messaggio.get('date')):
            # Riconsegnato dopo un riavvio: forse gia' eseguito, si chiude
            # senza fare nulla. I documenti no: li copre il doppione SHA-256.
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

    def _precedente_all_avvio(self, data) -> bool:
        """Vero per una `date` di Telegram anteriore all'avvio di questo bot."""
        if not isinstance(data, int) or isinstance(data, bool):
            return False
        return data < self.avviato_il - TOLLERANZA_OROLOGIO

    def _gestisci_callback(self, update_id: int, callback: dict) -> bool:
        """Un bottone premuto; True se concluso, False se la scelta e' in coda.

        Solo chat private (le altre si ignorano senza risposta). Chi preme
        deve essere il mittente collegato dell'import; ogni altro controllo
        (perimetro, 24 ore, import ancora da scegliere) lo rifanno
        `divisioni_da_chiedere` e `applica_scelta`. Qualsiasi controllo
        fallito: "Scelta non più valida.".
        """
        if not isinstance(callback, dict):
            return True
        messaggio = callback.get('message')
        chat = messaggio.get('chat') if isinstance(messaggio, dict) else None
        if not isinstance(chat, dict) or chat.get('type') != 'private':
            return True
        telegram_id = (callback.get('from') or {}).get('id')
        chat_id = chat.get('id')
        if not isinstance(telegram_id, int) or not isinstance(chat_id, int):
            return True
        callback_id = callback.get('id')
        message_id = messaggio.get('message_id')
        if not isinstance(message_id, int):
            message_id = None

        if self._precedente_all_avvio(messaggio.get('date')):
            # Tastiera mandata prima dell'avvio: la callback puo' essere una
            # riconsegna di una gia' conclusa, e la data della pressione non
            # c'e'. Nessuna azione; solo la risposta, che ferma l'attesa.
            self._rispondi(callback_id, TESTO_SCELTA_NON_VALIDA)
            return True

        scelta = decodifica(callback.get('data'))
        mittente = self._collegato(telegram_id) if scelta is not None else None
        rec = self._import_del_mittente(scelta.import_id, mittente.id) if mittente else None
        if rec is None:
            return self._scelta_non_valida(callback_id, chat_id)

        if scelta.tipo in ('s', 'd') and self._scelta_in_coda(scelta.import_id):
            # Doppio tocco: la prima scelta e' gia' in coda o in elaborazione.
            self._rispondi(callback_id, TESTO_SCELTA_IN_CORSO)
            return True

        if scelta.tipo == 'x':
            # "Altro" vale solo per un import che aspetta ancora la scelta e
            # che non ha gia' una scelta in coda: se no il log mentirebbe.
            if not self._aspetta_scelta(rec) or self._scelta_in_coda(scelta.import_id):
                return self._scelta_non_valida(callback_id, chat_id)
            self._rispondi(callback_id)
            self._togli_tastiera(chat_id, message_id)
            self._invia(chat_id, TESTO_ALTRO)
            from models import log_attivita
            with self.app.app_context():
                log_attivita(mittente.id, 'telegram_scelta_altro', 'import_history',
                             scelta.import_id, f"{rec['filename']}: lasciato all'amministratore",
                             struttura_id=rec['struttura_id'])
            return True

        if scelta.tipo == 's':
            from import_email import SceltaNonValida, divisioni_da_chiedere
            with self.app.app_context():
                try:
                    divisioni = divisioni_da_chiedere(scelta.import_id, mittente.id,
                                                      scelta.struttura_id)
                except SceltaNonValida:
                    return self._scelta_non_valida(callback_id, chat_id)
                if divisioni:
                    self._rispondi(callback_id)
                    self._togli_tastiera(chat_id, message_id)
                    conn = _connessione(self.app)
                    try:
                        self._tastiera_divisioni(conn, chat_id, scelta.import_id,
                                                 scelta.struttura_id, rec['filename'],
                                                 divisioni)
                    finally:
                        conn.close()
                    return True
            # Nessuna divisione da chiedere: la scelta si applica cosi'.
            scelta = Callback('s', scelta.import_id, scelta.struttura_id, None)

        self._rispondi(callback_id)
        # La tastiera sparisce subito: un secondo tocco non accoda di nuovo.
        self._togli_tastiera(chat_id, message_id)
        self.accoda(_LavoroScelta(scelta, telegram_id, chat_id, update_id))
        return False

    def _import_del_mittente(self, import_id: int, utente_id: int):
        """L'import Telegram di `utente_id`, o None (di un altro, o inesistente)."""
        conn = _connessione(self.app)
        try:
            return conn.execute(
                "SELECT * FROM import_history "
                "WHERE id = ? AND imported_by = ? AND canale = 'telegram'",
                (import_id, utente_id)).fetchone()
        finally:
            conn.close()

    def _aspetta_scelta(self, rec) -> bool:
        """L'import aspetta ancora il mittente: da assegnare (ancora fermo,
        non annullato) o inventario in attesa della divisione (`import_email`)."""
        from import_email import _in_attesa_divisione
        if rec['annullato_il'] is not None:
            return False
        if rec['struttura_id'] is None:
            return rec['stato'] == 'pending' and rec['completed_at'] is None
        with self.app.app_context():
            return _in_attesa_divisione(rec)

    def _scelta_in_coda(self, import_id: int) -> bool:
        """Una scelta per l'import e' in coda o la sta eseguendo il thread di lavoro."""
        with self._condizione:
            lavori = list(self._coda)
            if self._in_esecuzione is not None:
                lavori.append(self._in_esecuzione)
            return any(isinstance(l, _LavoroScelta) and l.callback.import_id == import_id
                       for l in lavori)

    def _passo(self, nome: str, funzione, *args) -> None:
        """Un passo finale indipendente dagli altri: un errore si registra
        (solo il tipo) e non ferma i passi dopo, ne' contraddice l'esito gia' mandato."""
        try:
            funzione(*args)
        except Exception as e:  # noqa: BLE001
            logger.error("Bot Telegram: %s non riuscito (%s)", nome, type(e).__name__)

    def _scelta_non_valida(self, callback_id, chat_id: int) -> bool:
        self._rispondi(callback_id, TESTO_SCELTA_NON_VALIDA)
        self._invia(chat_id, TESTO_SCELTA_NON_VALIDA)
        return True

    def _rispondi(self, callback_id, testo: str | None = None) -> None:
        """answerCallbackQuery: ferma l'attesa sul bottone. Errori registrati."""
        if not isinstance(callback_id, str) or not callback_id:
            return
        try:
            self.api.answer_callback(callback_id, testo)
        except ErroreTelegram as e:
            logger.warning("Bot Telegram: risposta al bottone non inviata: %s", e.messaggio)
        except Exception as e:  # noqa: BLE001
            logger.warning("Bot Telegram: risposta al bottone non inviata (%s)",
                           type(e).__name__)

    def _togli_tastiera(self, chat_id: int, message_id: int | None) -> None:
        if message_id is None:
            return
        try:
            self.api.rimuovi_tastiera(chat_id, message_id)
        except ErroreTelegram as e:
            logger.warning("Bot Telegram: tastiera non rimossa: %s", e.messaggio)
        except Exception as e:  # noqa: BLE001
            logger.warning("Bot Telegram: tastiera non rimossa (%s)", type(e).__name__)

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

    def _invia_testo(self, chat_id: int, testo: str) -> None:
        """Un testo lungo in piu' messaggi entro il limite di Telegram."""
        for parte in dividi(testo):
            self._invia(chat_id, parte)

    # -- lavori: invii -----------------------------------------------------

    def _contesto(self, conn, mittente, *, con_ia: bool = True):
        """Il contesto dell'invio come quello della mail; None se l'IA del
        riconoscimento non e' pronta (solo con `con_ia`).

        Struttura unica: la configurazione e il perimetro di quella struttura,
        come in `email_monitor`.
        """
        import ai_service
        import email_monitor
        from import_email import ContestoMessaggio
        from riconoscimento_struttura import perimetro

        app_config = self.app.config['APP_CONFIG']
        db_path = self.app.config['DATABASE_PATH']
        struttura_fissa = email_monitor._struttura_unica(db_path)
        cfg_sistema = ai_service.get_ai_config(struttura_id=struttura_fissa, config=app_config)
        if con_ia:
            ok, errore = ai_service.check_ai_configured(cfg_ia=cfg_sistema, uso='email')
            if not ok:
                logger.warning("Bot Telegram: IA del riconoscimento non pronta: %s", errore)
                return None
        return ContestoMessaggio(
            mittente=mittente, perimetro=perimetro(conn, mittente, struttura_fissa),
            oggetto='Telegram', indirizzo=mittente.email, app_config=app_config,
            cfg_sistema=cfg_sistema, struttura_fissa=struttura_fissa,
            uploads_path=self.app.config['UPLOADS_PATH'], db_path=db_path,
            canale='telegram', chiedi_divisione=True)

    def _prepara(self, invio: InvioRaccolto) -> tuple[list, list]:
        """(allegati ammessi, voci dei file lasciati fuori): download e controlli.

        Nessun download per un formato non ammesso o un file dichiarato oltre
        20 MB; i controlli sui contenuti sono quelli di ogni upload.
        """
        import allegati
        from werkzeug.datastructures import FileStorage
        from import_bp import ALLOWED_IMPORT_EXT
        from import_email import AllegatoEmail

        ammessi, voci = [], []
        for doc in invio.documenti:
            nome, ext = doc.nome, allegati.estensione(doc.nome)
            if ext not in ALLOWED_IMPORT_EXT:
                voci.append(VoceFile(nome, 'ignorato', nota=NOTA_FORMATO))
                continue
            if doc.dimensione is not None and doc.dimensione > MAX_BYTE_FILE:
                voci.append(VoceFile(nome, 'scartato', nota=NOTA_TROPPO_GRANDE))
                continue
            try:
                dati = self.api.scarica(doc.file_id)
            except ErroreTelegram as e:
                if e.messaggio == NOTA_TROPPO_GRANDE:
                    voci.append(VoceFile(nome, 'scartato', nota=NOTA_TROPPO_GRANDE))
                else:
                    logger.warning("Bot Telegram: download non riuscito: %s", e.messaggio)
                    voci.append(VoceFile(nome, 'fallito', nota=NOTA_DOWNLOAD_FALLITO))
                continue
            except Exception as e:  # noqa: BLE001
                logger.warning("Bot Telegram: download non riuscito (%s)", type(e).__name__)
                voci.append(VoceFile(nome, 'fallito', nota=NOTA_DOWNLOAD_FALLITO))
                continue
            errore = allegati.verifica(FileStorage(io.BytesIO(dati), filename=nome),
                                       ALLOWED_IMPORT_EXT)
            if errore is not None:
                voci.append(VoceFile(nome, 'scartato', nota=errore))
                continue
            ammessi.append(AllegatoEmail(nome, dati, ext, hashlib.sha256(dati).hexdigest()))
        for doc in invio.oltre:
            voci.append(VoceFile(doc.nome, 'ignorato', nota=NOTA_OLTRE))
        return ammessi, voci

    def _elabora_invio(self, lavoro: _LavoroInvio) -> None:
        from import_email import RIPROVA, elabora_allegati

        invio = lavoro.invio
        with self.app.app_context():
            conn = _connessione(self.app)
            try:
                # Riletto adesso: fra l'arrivo e questo lavoro l'utente puo'
                # essere stato disattivato, eliminato o cambiato di ruolo.
                mittente = telegram_collegamento.utente_collegato(conn, invio.telegram_id)
                if mittente is None:
                    self._invia(invio.chat_id, TESTO_NON_COLLEGATO)
                    self._chiudi_interrotto(conn, lavoro, in_chat=False)
                    return
                ctx = self._contesto(conn, mittente)
                if ctx is None:
                    self._invia(invio.chat_id, TESTO_NON_DISPONIBILE)
                    self._chiudi_interrotto(conn, lavoro, in_chat=True)
                    return

                primo_giro = lavoro.allegati is None
                if primo_giro:
                    lavoro.allegati, lavoro.voci_iniziali = self._prepara(invio)
                voci, esito = elabora_allegati(
                    list(lavoro.allegati), lavoro.voci_iniziali if primo_giro else [], ctx)
                lavoro.mittente = mittente

                if esito == RIPROVA:
                    lavoro.concluse += [v for v in voci if _definitiva(v)]
                    if not lavoro.avvisato_coda:
                        self._invia(invio.chat_id, TESTO_CODA_PIENA)
                        lavoro.avvisato_coda = True
                    lavoro.non_prima_di = self.orologio() + RITARDO_CODA_PIENA
                    self.accoda(lavoro)
                    return

                finali = _unisci(lavoro.concluse, voci)
                # Prima il riepilogo: un errore in chat o nei bottoni non deve
                # perderlo, neanche per i file conclusi ai giri precedenti.
                self._passo('riepilogo', self._riepilogo, conn, mittente,
                            lavoro.ricevuto_il, finali)
                self._passo('esito in chat', self._esito_in_chat, conn, invio.chat_id, finali)
                self._passo('bottoni', self._chiedi_scelte, conn, invio, mittente, ctx, finali)
                self.registro.concludi(lavoro.update_ids())
            finally:
                conn.close()

    def _chiudi_interrotto(self, conn, lavoro: _LavoroInvio, *, in_chat: bool) -> None:
        """Invio fermato dopo una coda piena: le voci gia' concluse hanno il loro
        esito e il riepilogo ai superadmin; poi gli aggiornamenti si concludono."""
        if lavoro.concluse and lavoro.mittente is not None:
            self._passo('riepilogo', self._riepilogo, conn, lavoro.mittente,
                        lavoro.ricevuto_il, lavoro.concluse)
            if in_chat:
                self._passo('esito in chat', self._esito_in_chat, conn,
                            lavoro.invio.chat_id, lavoro.concluse)
        self.registro.concludi(lavoro.update_ids())

    def _esito_in_chat(self, conn, chat_id: int, voci: list) -> None:
        if voci:
            self._invia_testo(chat_id, testo_esito(voci, _destinazioni(conn, voci)))

    def _riepilogo(self, conn, mittente, ricevuto_il: str, voci: list) -> None:
        """Riepilogo ai superadmin; nessuna mail al mittente (ha la chat)."""
        from riepilogo_import_email import invia_riepiloghi
        if not voci:
            return
        invia_riepiloghi(self.app.config['APP_CONFIG'], conn, RiepilogoMessaggio(
            mittente.email, mittente.nome or None, 'Telegram', ricevuto_il, voci,
            canale='telegram'), None)

    def _chiedi_scelte(self, conn, invio: InvioRaccolto, mittente, ctx, voci) -> None:
        """I bottoni per i file che aspettano la struttura o la divisione."""
        from import_email import SceltaNonValida, divisioni_da_chiedere

        for v in voci:
            if v.import_id is None or v.scelta not in ('struttura', 'divisione'):
                continue
            nome = ' '.join(str(v.filename or '').split())
            if v.scelta == 'struttura':
                scelte = [(s.nome, codifica_struttura(v.import_id, s.id))
                          for s in ctx.perimetro]
                self._invia(invio.chat_id, f"{nome}: a quale struttura appartiene?",
                            tastiera(scelte, codifica_altro(v.import_id)))
                continue
            rec = conn.execute("SELECT struttura_id FROM import_history WHERE id = ?",
                               (v.import_id,)).fetchone()
            if rec is None or rec['struttura_id'] is None:
                continue
            sid = rec['struttura_id']
            try:
                divisioni = divisioni_da_chiedere(v.import_id, mittente.id, sid)
            except SceltaNonValida:
                continue
            if divisioni:
                self._tastiera_divisioni(conn, invio.chat_id, v.import_id, sid,
                                         v.filename, divisioni)
                continue
            # Nessuna divisione da chiedere (P2): con una sola divisione attiva
            # la scelta e' quella; senza divisioni resta all'amministratore.
            attive = [r['id'] for r in conn.execute(
                "SELECT id FROM divisioni WHERE struttura_id = ? AND attiva = 1 "
                "ORDER BY id", (sid,)).fetchall()]
            if len(attive) == 1:
                self.accoda(_LavoroScelta(Callback('d', v.import_id, sid, attive[0]),
                                          invio.telegram_id, invio.chat_id, None))
            else:
                self._invia(invio.chat_id, f"{nome}: {TESTO_ALTRO}")

    def _tastiera_divisioni(self, conn, chat_id: int, import_id: int, struttura_id: int,
                            filename, divisioni) -> None:
        riga = conn.execute("SELECT nome FROM strutture WHERE id = ?",
                            (struttura_id,)).fetchone()
        nome = ' '.join(str(filename or '').split())
        struttura = ' '.join(str(riga['nome'] if riga else '').split())
        scelte = [(n, codifica_divisione(import_id, struttura_id, d)) for d, n in divisioni]
        self._invia(chat_id, f"{nome}: per quale divisione di {struttura}?",
                    tastiera(scelte, codifica_altro(import_id)))

    # -- lavori: scelte ----------------------------------------------------

    def _elabora_scelta(self, lavoro: _LavoroScelta) -> None:
        from import_email import CodaPiena, SceltaNonValida, applica_scelta, rianalizza

        cb = lavoro.callback
        with self.app.app_context():
            conn = _connessione(self.app)
            try:
                mittente = telegram_collegamento.utente_collegato(conn, lavoro.telegram_id)
                try:
                    if mittente is None:
                        raise SceltaNonValida(TESTO_SCELTA_NON_VALIDA)
                    if not lavoro.applicata:
                        applica_scelta(cb.import_id, mittente.id, cb.struttura_id,
                                       cb.divisione_id)
                        lavoro.applicata = True
                    # Ogni giro, anche dopo la coda piena, rifa' i controlli:
                    # rianalizza rilegge mittente, perimetro e divisione.
                    voce = rianalizza(cb.import_id, self._contesto(conn, mittente,
                                                                   con_ia=False))
                except SceltaNonValida:
                    self._invia(lavoro.chat_id, TESTO_SCELTA_NON_VALIDA)
                    self.registro.concludi(lavoro.update_ids())
                    return
                except CodaPiena:
                    if not lavoro.avvisato_coda:
                        self._invia(lavoro.chat_id, TESTO_CODA_PIENA)
                        lavoro.avvisato_coda = True
                    lavoro.non_prima_di = self.orologio() + RITARDO_CODA_PIENA
                    self.accoda(lavoro)
                    return

                self._passo('riepilogo', self._riepilogo, conn, mittente,
                            lavoro.ricevuto_il, [voce])
                self._passo('esito in chat', self._esito_in_chat, conn, lavoro.chat_id, [voce])
                self.registro.concludi(lavoro.update_ids())
            finally:
                conn.close()

    # -- fine dell'attesa dell'inventario ----------------------------------

    def notifica_attese(self, riepiloghi) -> None:
        """L'esito finale in chat per gli import Telegram chiusi da `controlla_attese`.

        Solo se chi ha mandato il file e' ancora collegato e ammesso.
        """
        conn = _connessione(self.app)
        try:
            for r in riepiloghi:
                if getattr(r, 'canale', None) != 'telegram':
                    continue
                for v in r.voci:
                    if v.import_id is None:
                        continue
                    riga = conn.execute(
                        "SELECT ih.imported_by, u.telegram_id FROM import_history ih "
                        "JOIN utenti u ON u.id = ih.imported_by "
                        "WHERE ih.id = ? AND ih.canale = 'telegram'",
                        (v.import_id,)).fetchone()
                    if riga is None or riga['telegram_id'] is None:
                        continue
                    mittente = telegram_collegamento.utente_collegato(conn, riga['telegram_id'])
                    if mittente is None or mittente.id != riga['imported_by']:
                        continue
                    # Chat privata: il suo id e' quello dell'utente Telegram.
                    self._esito_in_chat(conn, riga['telegram_id'], [v])
        finally:
            conn.close()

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
                    # Nello stesso lock: `_scelta_in_coda` non lo perde di vista.
                    self._in_esecuzione = lavoro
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
        finally:
            with self._condizione:
                self._in_esecuzione = None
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


def notifica_attese(riepiloghi) -> None:
    """Esito in chat degli import Telegram la cui attesa si e' chiusa.

    Chiamata dallo scheduler dopo `import_email.controlla_attese`; senza bot
    non fa nulla, e non solleva mai.
    """
    bot = bot_attivo()
    if bot is None or not riepiloghi:
        return
    try:
        bot.notifica_attese(riepiloghi)
    except Exception as e:  # noqa: BLE001
        logger.error("Bot Telegram: esito delle attese non inviato (%s)", type(e).__name__)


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
