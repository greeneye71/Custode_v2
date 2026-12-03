"""Logica del bot Telegram senza Flask (3.1.0).

Qui vivono le parti del bot che non toccano né la rete né il database:

- `Raccoglitore`: raggruppa i documenti dello stesso utente Telegram in un
  *invio* (documenti senza pause di oltre `PAUSA_INVIO` secondi; oltre
  `MAX_FILE_INVIO` file finiscono in `oltre`).
- `RegistroOffset`: l'offset di `getUpdates` si conferma solo fino
  all'aggiornamento aperto più vecchio, così un riavvio fa riconsegnare da
  Telegram tutto quello che non è concluso; gli `update_id` già presi in carico
  restano in memoria per non accodarli due volte. Dopo un riavvio tornano anche
  gli aggiornamenti conclusi dopo il più vecchio aperto: il bot scarta i comandi
  e i bottoni anteriori al proprio avvio (`telegram_bot.TOLLERANZA_OROLOGIO`).
- `LimiteFrequenza`: finestra scorrevole in memoria (codici errati, righe di
  log per gli utenti non collegati).
- Codifica delle `callback_data` (al massimo 64 byte, solo id) e tastiere.
- Testi della chat. Mai motivi, anomalie bloccanti, link, `import_id` o
  strutture fuori dal perimetro del mittente.
"""
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable

from inventario_assenti import righe_testo
from riepilogo_import_email import TITOLO_ASSENTI, conteggi_testo

PAUSA_INVIO = 5.0
MAX_FILE_INVIO = 10
MAX_BOTTONI = 20
LIMITE_ASSENTI_CHAT = 20
# Telegram rifiuta i messaggi oltre 4096 caratteri: un po' di margine.
MAX_TESTO = 4000
LUNGHEZZA_BOTTONE = 60


# ---------------------------------------------------------------------------
# Raccolta degli invii
# ---------------------------------------------------------------------------

@dataclass
class Documento:
    update_id: int
    file_id: str
    nome: str
    dimensione: int | None


@dataclass
class InvioRaccolto:
    telegram_id: int
    chat_id: int
    documenti: list[Documento]
    oltre: list[Documento]
    update_ids: list[int]


@dataclass
class _InCorso:
    invio: InvioRaccolto
    ultimo: float


class Raccoglitore:
    """Chiude un invio quando l'ultimo documento è più vecchio di `pausa`."""

    def __init__(self, pausa: float = PAUSA_INVIO, massimo: int = MAX_FILE_INVIO):
        self.pausa = pausa
        self.massimo = massimo
        self._aperti: dict[int, _InCorso] = {}
        self._lock = threading.Lock()

    def aggiungi(self, telegram_id: int, chat_id: int, doc: Documento,
                 adesso: float) -> None:
        with self._lock:
            corso = self._aperti.setdefault(
                telegram_id,
                _InCorso(InvioRaccolto(telegram_id, chat_id, [], [], []), adesso))
            inv = corso.invio
            (inv.documenti if len(inv.documenti) < self.massimo else inv.oltre).append(doc)
            inv.update_ids.append(doc.update_id)
            corso.ultimo = adesso

    def pronti(self, adesso: float) -> list[InvioRaccolto]:
        with self._lock:
            chiusi = [t for t, c in self._aperti.items() if adesso - c.ultimo > self.pausa]
            return [self._aperti.pop(t).invio for t in chiusi]


# ---------------------------------------------------------------------------
# Offset di getUpdates
# ---------------------------------------------------------------------------

class RegistroOffset:
    """Aggiornamenti presi in carico e offset da confermare (thread-safe)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._presi: set[int] = set()
        self._aperti: set[int] = set()
        self._massimo: int | None = None

    def _offset(self) -> int | None:
        if self._aperti:
            return min(self._aperti)
        return None if self._massimo is None else self._massimo + 1

    def offset(self) -> int | None:
        with self._lock:
            return self._offset()

    def ha_aperti(self) -> bool:
        with self._lock:
            return bool(self._aperti)

    def prendi(self, update_id: int) -> bool:
        """Vero se l'aggiornamento è nuovo: da qui è preso e aperto."""
        with self._lock:
            limite = self._offset()
            if update_id in self._presi or (limite is not None and update_id < limite):
                return False
            self._presi.add(update_id)
            self._aperti.add(update_id)
            if self._massimo is None or update_id > self._massimo:
                self._massimo = update_id
            return True

    def concludi(self, update_ids: Iterable[int]) -> None:
        with self._lock:
            for u in update_ids:
                self._aperti.discard(u)
            limite = self._offset()
            if limite is not None:
                self._presi = {u for u in self._presi if u >= limite}


# ---------------------------------------------------------------------------
# Limiti di frequenza
# ---------------------------------------------------------------------------

class LimiteFrequenza:
    """Al massimo `massimo` eventi per chiave in `finestra` secondi (in memoria)."""

    def __init__(self, massimo: int, finestra: float):
        self.massimo = massimo
        self.finestra = finestra
        self._eventi: dict[object, deque] = {}
        self._lock = threading.Lock()

    def _pota(self, chiave, adesso):
        eventi = self._eventi.get(chiave)
        if eventi is None:
            return 0
        while eventi and eventi[0] <= adesso - self.finestra:
            eventi.popleft()
        if not eventi:
            del self._eventi[chiave]
            return 0
        return len(eventi)

    def bloccato(self, chiave, adesso: float) -> bool:
        with self._lock:
            return self._pota(chiave, adesso) >= self.massimo

    def registra(self, chiave, adesso: float) -> None:
        with self._lock:
            self._pota(chiave, adesso)
            self._eventi.setdefault(chiave, deque()).append(adesso)

    def consenti(self, chiave, adesso: float) -> bool:
        """Vero (e registra) se la chiave non ha raggiunto il limite."""
        with self._lock:
            if self._pota(chiave, adesso) >= self.massimo:
                return False
            self._eventi.setdefault(chiave, deque()).append(adesso)
            return True


# ---------------------------------------------------------------------------
# Callback e tastiere
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Callback:
    tipo: str
    import_id: int
    struttura_id: int | None
    divisione_id: int | None


_ID = r'([0-9]{1,10})'
_RE_STRUTTURA = re.compile(rf's:{_ID}:{_ID}')
_RE_DIVISIONE = re.compile(rf'd:{_ID}:{_ID}:{_ID}')
_RE_ALTRO = re.compile(rf'x:{_ID}')


def codifica_struttura(import_id: int, struttura_id: int) -> str:
    return f's:{int(import_id)}:{int(struttura_id)}'


def codifica_divisione(import_id: int, struttura_id: int, divisione_id: int) -> str:
    return f'd:{int(import_id)}:{int(struttura_id)}:{int(divisione_id)}'


def codifica_altro(import_id: int) -> str:
    return f'x:{int(import_id)}'


def decodifica(data) -> Callback | None:
    """La callback, o None per qualsiasi dato che non sia esattamente nostro."""
    if not isinstance(data, str):
        return None
    m = _RE_STRUTTURA.fullmatch(data)
    if m:
        return Callback('s', int(m[1]), int(m[2]), None)
    m = _RE_DIVISIONE.fullmatch(data)
    if m:
        return Callback('d', int(m[1]), int(m[2]), int(m[3]))
    m = _RE_ALTRO.fullmatch(data)
    if m:
        return Callback('x', int(m[1]), None, None)
    return None


TESTO_BOTTONE_ALTRO = "Altro: lo assegnerà l'amministratore"
# Telegram rifiuta un bottone senza testo (nome vuoto o di soli spazi).
TESTO_BOTTONE_SENZA_NOME = "(senza nome)"


def tastiera(scelte: list[tuple[str, str]], altro: str | None) -> list[list[dict]]:
    """`inline_keyboard`: un bottone per riga, al massimo `MAX_BOTTONI` scelte."""
    righe = [[{'text': _una_riga(testo)[:LUNGHEZZA_BOTTONE] or TESTO_BOTTONE_SENZA_NOME,
               'callback_data': dati}]
             for testo, dati in scelte[:MAX_BOTTONI]]
    if altro is not None:
        righe.append([{'text': TESTO_BOTTONE_ALTRO, 'callback_data': altro}])
    return righe


# ---------------------------------------------------------------------------
# Testi della chat
# ---------------------------------------------------------------------------

TESTO_AIUTO = (
    "Custode: manda qui i documenti da importare.\n"
    "\n"
    "Per collegare il tuo account: in Custode apri \"Il mio account\", premi "
    "\"Collega Telegram\" e scrivi qui /collega seguito dal codice "
    "(es. /collega 12345678).\n"
    "\n"
    "Poi manda i PDF o gli Excel come file, non come foto: al massimo "
    f"{MAX_FILE_INVIO} file per volta, 20 MB ciascuno.\n"
    "\n"
    "/scollega scollega questo account Telegram.\n"
    "/aiuto mostra questo messaggio."
)
TESTO_NON_COLLEGATO = "Account non collegato: usa /collega"
TESTO_SOLO_FILE = "Manda il PDF o l'Excel come file, non come foto."
TESTO_CODICE_ERRATO = "Codice non valido o scaduto."
TESTO_TROPPI_TENTATIVI = "Troppi tentativi, riprova più tardi."
TESTO_CODA_PIENA = "Molte analisi in corso: i file verranno elaborati appena possibile."
TESTO_NON_DISPONIBILE = "Servizio non disponibile, riprova più tardi."
TESTO_SCELTA_NON_VALIDA = "Scelta non più valida."
TESTO_SCELTA_IN_CORSO = "Scelta già in elaborazione."
TESTO_ALTRO = "Lo assegnerà l'amministratore."


def testo_ricevuti(n: int) -> str:
    return f"Ricevuti {n} file, analisi in corso."


def _una_riga(valore) -> str:
    return ' '.join(str(valore or '').split())


def _destinazione(v, destinazioni) -> str:
    if v.import_id is not None and v.import_id in destinazioni:
        struttura, divisione = destinazioni[v.import_id]
    else:
        struttura, divisione = v.struttura_nome, v.divisione_nome
    if not struttura:
        return ''
    testo = f" in {_una_riga(struttura)}"
    if divisione:
        testo += f" / {_una_riga(divisione)}"
    return testo


def _stato(v, destinazioni) -> str:
    if v.esito == 'importato':
        testo = 'importato' + _destinazione(v, destinazioni)
        elenco = conteggi_testo(v.conteggi or {})
        return f"{testo} ({elenco})" if elenco else testo
    if v.esito in ('da_confermare', 'in_attesa'):
        return 'in revisione'
    if v.esito == 'gia_ricevuto':
        return 'già ricevuto'
    if v.esito in ('scartato', 'ignorato') and v.nota:
        return f"non elaborato: {_una_riga(v.nota)}"
    return 'non elaborato'


def testo_esito(voci, destinazioni: dict[int, tuple[str | None, str | None]]) -> str:
    """Esito per il mittente: una riga per file, poi la segnalazione 3.0.3.

    La destinazione si mostra solo per i file importati: per quelli in
    revisione potrebbe essere un'ipotesi dell'IA non ancora confermata.
    """
    righe = ["Esito per ciascun file:"]
    for v in voci:
        righe.append(f"- {_una_riga(v.filename)}: {_stato(v, destinazioni)}")
        if v.assenti is not None and not v.assenti.vuota:
            righe.append(TITOLO_ASSENTI)
            righe += righe_testo(v.assenti, LIMITE_ASSENTI_CHAT, con_link=False)
    return '\n'.join(righe)


def dividi(testo: str, massimo: int = MAX_TESTO) -> list[str]:
    """Parti di al massimo `massimo` caratteri, tagliate sugli a capo.

    Unite con '\\n' ridanno il testo; una riga più lunga di `massimo` si taglia
    in pezzi da `massimo`.
    """
    if not testo:
        return []
    parti = []
    corrente = None
    for riga in testo.split('\n'):
        pezzi = [riga[i:i + massimo] for i in range(0, len(riga), massimo)] or ['']
        for pezzo in pezzi:
            if corrente is None:
                corrente = pezzo
            elif len(corrente) + 1 + len(pezzo) <= massimo:
                corrente += '\n' + pezzo
            else:
                parti.append(corrente)
                corrente = pezzo
    parti.append(corrente)
    return parti
