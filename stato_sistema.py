"""Esito della diagnosi su file e regole di notifica. Senza Flask.

L'esito dell'ultima diagnosi vive in data/stato_sistema.json (accanto al
database, quindi nel volume di stato in container), non in una tabella: e' un
dato di servizio, rigenerabile, che non deve toccare lo schema.

Il file non contiene segreti: la fotografia di manutenzione_lib.stato non ne ha
(vedi la docstring di quel modulo) e qui si conservano solo titoli, dettagli e
rimedi degli esiti.
"""
import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime

import percorsi
from manutenzione_lib import diagnosi, stato

NOME_FILE = 'stato_sistema.json'
ORA_NOTTURNA = 2

_BLOCCO = threading.Lock()


def percorso_stato(db_path):
    return os.path.join(os.path.dirname(db_path), NOME_FILE)


def _ora(adesso):
    return (adesso or datetime.now()).strftime('%Y-%m-%d %H:%M:%S')


def _esito_vuoto(titolo, dettaglio, rimedio, origine, adesso):
    return {
        'eseguita_il': _ora(adesso),
        'origine': origine,
        'esiti': [{'gravita': 'errore', 'titolo': titolo,
                   'dettaglio': dettaglio, 'rimedio': rimedio}],
        'errori': 1,
        'avvisi': 0,
    }


def esegui_diagnosi(db_path, config, *, uploads_path, backups_path,
                    origine='manuale', adesso=None):
    """Esegue tutti i controlli e ritorna l'esito (non lo salva).

    Mai creare un database vuoto: un file assente e' un errore da riportare,
    non un database da inizializzare (sqlite3.connect lo creerebbe).
    """
    if not os.path.isfile(db_path):
        return _esito_vuoto('Database non apribile',
                            f'File non trovato: {db_path}',
                            'python manutenzione.py diagnosi', origine, adesso)
    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.Error as e:
        return _esito_vuoto('Database non apribile', str(e),
                            'python manutenzione.py diagnosi', origine, adesso)
    try:
        conn.row_factory = sqlite3.Row
        cfg = dict(config or {}, uploads_path=uploads_path, backups_path=backups_path)
        try:
            fotografia = stato.raccogli(conn, cfg, percorsi.radice())
            esiti = diagnosi.esegui(conn, cfg, fotografia)
        except sqlite3.Error as e:
            return _esito_vuoto('Database non apribile', str(e),
                                'python manutenzione.py diagnosi', origine, adesso)
    finally:
        conn.close()
    voci = [{'gravita': e.gravita, 'titolo': e.titolo,
             'dettaglio': e.dettaglio, 'rimedio': e.rimedio} for e in esiti]
    return {
        'eseguita_il': _ora(adesso),
        'origine': origine,
        'esiti': voci,
        'errori': sum(1 for v in voci if v['gravita'] == 'errore'),
        'avvisi': sum(1 for v in voci if v['gravita'] == 'avviso'),
    }


def leggi_stato(percorso):
    # Stesso blocco di chi scrive: su Windows os.replace fallisce se un lettore
    # ha il file aperto.
    with _BLOCCO:
        return _leggi(percorso)


def _leggi(percorso):
    try:
        with open(percorso, 'r', encoding='utf-8') as f:
            dati = json.load(f)
    except (OSError, ValueError):
        return {}
    return dati if isinstance(dati, dict) else {}


def _scrivi(percorso, dati):
    cartella = os.path.dirname(percorso)
    if cartella:
        os.makedirs(cartella, exist_ok=True)
    tmp = percorso + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dati, f, ensure_ascii=False, indent=2)
    os.replace(tmp, percorso)


def salva_esito(percorso, esito):
    with _BLOCCO:
        dati = _leggi(percorso)
        dati['ultima'] = esito
        if esito.get('origine') == 'notturna':
            dati['notturna_del'] = str(esito['eseguita_il'])[:10]
        _scrivi(percorso, dati)


def segna_notifica(percorso, impronta):
    with _BLOCCO:
        dati = _leggi(percorso)
        dati['notifica'] = {'impronta': impronta,
                            'inviata_il': _ora(None)}
        _scrivi(percorso, dati)


def impronta_errori(esito):
    coppie = sorted((e['titolo'], e['dettaglio'])
                    for e in esito.get('esiti', []) if e.get('gravita') == 'errore')
    if not coppie:
        return None
    return hashlib.sha256(json.dumps(coppie, ensure_ascii=False).encode('utf-8')).hexdigest()


def da_notificare(stato_corrente, esito):
    """Mail solo per errori che non erano gia' stati notificati con la stessa impronta."""
    impronta = impronta_errori(esito)
    if impronta is None:
        return False
    precedente = (stato_corrente.get('notifica') or {}).get('impronta')
    return impronta != precedente


def notturna_dovuta(stato_corrente, adesso):
    """Dalle 02:00 in poi, una volta al giorno; un'app spenta alle 2 recupera all'avvio."""
    return (adesso.hour >= ORA_NOTTURNA
            and stato_corrente.get('notturna_del') != adesso.date().isoformat())


def componi_mail(esito):
    n = esito.get('errori', 0)
    oggetto = f"[MedInventory] Diagnosi notturna: {n} {'errore' if n == 1 else 'errori'}"
    righe = [f"La diagnosi del {esito.get('eseguita_il', '')} ha rilevato "
             f"{n} {'errore' if n == 1 else 'errori'}.", '']
    for e in esito.get('esiti', []):
        if e.get('gravita') != 'errore':
            continue
        righe += [f"- {e['titolo']}", f"  {e['dettaglio']}", f"  Rimedio: {e['rimedio']}", '']
    righe.append(f"Avvisi: {esito.get('avvisi', 0)}.")
    righe.append('Dettagli in Amministrazione > Stato del sistema (/admin/stato-sistema).')
    return oggetto, '\n'.join(righe)


def conteggi_diagnosi(esito):
    """'1 errore, 2 avvisi': singolare per 1."""
    e, a = esito['errori'], esito['avvisi']
    return (f"{e} {'errore' if e == 1 else 'errori'}, "
            f"{a} {'avviso' if a == 1 else 'avvisi'}")


def destinatari(conn, single_struttura):
    """Superadmin attivi; in installazione a struttura singola, in mancanza, gli admin.

    Stesso criterio di auth._installazione_singola_struttura: il flag, oppure
    una sola struttura (di qualunque stato).
    """
    if not single_struttura:
        single_struttura = conn.execute("SELECT COUNT(*) FROM strutture").fetchone()[0] <= 1
    sql = ("SELECT email FROM utenti WHERE ruolo = ? AND attivo = 1 "
           "AND eliminato_il IS NULL ORDER BY email")
    elenco = [r[0] for r in conn.execute(sql, ('superadmin',))]
    if not elenco and single_struttura:
        elenco = [r[0] for r in conn.execute(sql, ('admin',))]
    return elenco
