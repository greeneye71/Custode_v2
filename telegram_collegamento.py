"""Collegamento di un account Custode a un utente Telegram (3.1.0).

Senza Flask: lavora su una `sqlite3.Connection`. Il codice di collegamento e'
di 8 cifre, monouso, valido pochi minuti; nel database resta solo il suo
SHA-256. L'ammissione dell'utente (ruolo, attivo, non eliminato) non e'
duplicata qui: passa sempre da `riconoscimento_struttura.trova_mittente`.
Ogni funzione che scrive fa commit.
"""
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from riconoscimento_struttura import trova_mittente

CIFRE_CODICE = 8
VALIDITA_CODICE = timedelta(minutes=10)
_FORMATO_DATA = '%Y-%m-%d %H:%M:%S'


def utc_a_locale(dt_utc):
    """Data naive UTC -> datetime naive nell'ora locale del server."""
    return dt_utc.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def data_locale(testo):
    """Filtro Jinja: 'YYYY-MM-DD HH:MM:SS' (UTC) -> 'dd/mm/YYYY HH:MM' locale."""
    try:
        return utc_a_locale(datetime.strptime(testo, _FORMATO_DATA)).strftime('%d/%m/%Y %H:%M')
    except (TypeError, ValueError):
        return testo or '-'


def _hash(codice):
    return hashlib.sha256(codice.encode()).hexdigest()


def genera_codice(conn, utente_id, adesso):
    """Nuovo codice per l'utente; sostituisce quello precedente."""
    codice = f"{secrets.randbelow(10 ** CIFRE_CODICE):0{CIFRE_CODICE}d}"
    conn.execute(
        "UPDATE utenti SET telegram_codice_hash = ?, telegram_codice_scade = ? "
        "WHERE id = ?",
        (_hash(codice), (adesso + VALIDITA_CODICE).strftime(_FORMATO_DATA), utente_id))
    conn.commit()
    return codice


def collega(conn, telegram_id, codice, adesso):
    """Collega `telegram_id` all'account del codice; il Mittente o None.

    `adesso` e' un datetime naive in UTC (come le date salvate nel database).
    """
    codice = re.sub(r'\s+', '', codice or '')
    if not re.fullmatch(rf'\d{{{CIFRE_CODICE}}}', codice):
        return None
    atteso = _hash(codice)
    candidati = conn.execute(
        "SELECT id, email, telegram_codice_hash, telegram_codice_scade FROM utenti "
        "WHERE telegram_codice_hash IS NOT NULL").fetchall()
    riga = None
    for c in candidati:
        # Il confronto non si ferma al primo carattere diverso.
        if hmac.compare_digest(c['telegram_codice_hash'], atteso):
            riga = c
    if riga is None:
        return None
    try:
        scade = datetime.strptime(riga['telegram_codice_scade'], _FORMATO_DATA)
    except (TypeError, ValueError):
        return None
    if adesso > scade:
        return None
    mittente = trova_mittente(conn, riga['email'])
    if mittente is None or mittente.id != riga['id']:
        return None
    try:
        conn.execute(
            "UPDATE utenti SET telegram_id = NULL, telegram_collegato_il = NULL "
            "WHERE telegram_id = ? AND id != ?", (telegram_id, mittente.id))
        # Monouso atomico: l'UPDATE vale solo se il codice e' ancora quello.
        cur = conn.execute(
            "UPDATE utenti SET telegram_id = ?, telegram_collegato_il = ?, "
            "telegram_codice_hash = NULL, telegram_codice_scade = NULL "
            "WHERE id = ? AND telegram_codice_hash = ? AND telegram_codice_scade >= ?",
            (telegram_id, adesso.strftime(_FORMATO_DATA), mittente.id, atteso,
             adesso.strftime(_FORMATO_DATA)))
        if cur.rowcount == 0:
            conn.rollback()
            return None
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return mittente


def scollega(conn, utente_id):
    """Toglie il collegamento; True se l'utente era collegato."""
    cur = conn.execute(
        "UPDATE utenti SET telegram_id = NULL, telegram_collegato_il = NULL "
        "WHERE id = ? AND telegram_id IS NOT NULL", (utente_id,))
    conn.commit()
    return cur.rowcount > 0


def scollega_telegram_id(conn, telegram_id):
    """Scollega chi ha quel `telegram_id`; l'id dell'utente o None."""
    riga = conn.execute("SELECT id FROM utenti WHERE telegram_id = ?",
                        (telegram_id,)).fetchone()
    if riga is None:
        return None
    scollega(conn, riga['id'])
    return riga['id']


def utente_collegato(conn, telegram_id):
    """Il Mittente collegato a `telegram_id`, con le regole di trova_mittente."""
    riga = conn.execute("SELECT id, email FROM utenti WHERE telegram_id = ?",
                        (telegram_id,)).fetchone()
    if riga is None:
        return None
    mittente = trova_mittente(conn, riga['email'])
    if mittente is None or mittente.id != riga['id']:
        return None
    return mittente


def stato(conn, utente_id):
    riga = conn.execute(
        "SELECT telegram_id, telegram_collegato_il FROM utenti WHERE id = ?",
        (utente_id,)).fetchone()
    if riga is None or riga['telegram_id'] is None:
        return {'collegato': False, 'collegato_il': None}
    return {'collegato': True, 'collegato_il': riga['telegram_collegato_il']}
