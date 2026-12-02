"""Riferimenti ad allegati che sul disco non ci sono piu'.

Modulo Flask-free (come struttura_service, da cui legge COLONNE_ALLEGATI):
lo usano sia manutenzione_lib sia, piu' avanti, le pagine di amministrazione.
Qui si TROVANO e si DESCRIVONO i riferimenti mancanti; la loro rimozione non e'
mai automatica e vive altrove, dietro conferma esplicita.
"""
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from struttura_service import COLONNE_ALLEGATI

# Che cosa succede alla riga quando il riferimento viene rimosso:
# 'cancella' = la riga stessa non ha senso senza il file, 'svuota' = si azzera
# il solo campo, 'segna' = la riga resta e si annota che il file e' perso.
EFFETTI = {
    'apparecchi': 'svuota',
    'documenti': 'cancella',
    'manutenzioni': 'svuota',
    'verifiche': 'svuota',
    'import_history': 'segna',
    'impianti_documenti': 'cancella',
    'impianti_interventi': 'svuota',
    'strutture': 'svuota',
}

SOGLIA_QUOTA = 0.5
MINIMO_PER_QUOTA = 5

_APP = "'Apparecchio ' || a.marca || ' ' || a.modello || ' matr. ' || a.matricola"

# tabella -> query fissa: id, struttura_id, nome struttura, scheda, valore.
_SCHEDE = {
    'apparecchi': (
        "SELECT a.id, a.struttura_id, s.nome, " + _APP + ", a.foto_path "
        "FROM apparecchi a LEFT JOIN strutture s ON s.id = a.struttura_id "
        "WHERE a.foto_path IS NOT NULL AND a.foto_path != ''"),
    'documenti': (
        "SELECT d.id, a.struttura_id, s.nome, "
        "'Documento \"' || d.filename || '\" di ' || " + _APP + ", d.filepath "
        "FROM documenti d JOIN apparecchi a ON a.id = d.apparecchio_id "
        "LEFT JOIN strutture s ON s.id = a.struttura_id "
        "WHERE d.filepath IS NOT NULL AND d.filepath != ''"),
    'manutenzioni': (
        "SELECT m.id, a.struttura_id, s.nome, "
        "'Manutenzione ' || m.tipo || ' del ' || m.data_intervento || ' di ' || "
        + _APP + ", m.verbale_path "
        "FROM manutenzioni m JOIN apparecchi a ON a.id = m.apparecchio_id "
        "LEFT JOIN strutture s ON s.id = a.struttura_id "
        "WHERE m.verbale_path IS NOT NULL AND m.verbale_path != ''"),
    'verifiche': (
        "SELECT v.id, a.struttura_id, s.nome, "
        "'Verifica del ' || v.data_verifica || ' di ' || " + _APP + ", "
        "v.documento_path "
        "FROM verifiche v JOIN apparecchi a ON a.id = v.apparecchio_id "
        "LEFT JOIN strutture s ON s.id = a.struttura_id "
        "WHERE v.documento_path IS NOT NULL AND v.documento_path != ''"),
    'import_history': (
        "SELECT h.id, h.struttura_id, s.nome, 'Import \"' || h.filename || '\"', "
        "h.filepath "
        "FROM import_history h LEFT JOIN strutture s ON s.id = h.struttura_id "
        "WHERE h.filepath IS NOT NULL AND h.filepath != ''"),
    'impianti_documenti': (
        "SELECT d.id, i.struttura_id, s.nome, "
        "'Impianto ' || i.nome || ': documento \"' || d.filename || '\"', "
        "d.filepath "
        "FROM impianti_documenti d JOIN impianti i ON i.id = d.impianto_id "
        "LEFT JOIN strutture s ON s.id = i.struttura_id "
        "WHERE d.filepath IS NOT NULL AND d.filepath != ''"),
    'impianti_interventi': (
        "SELECT n.id, i.struttura_id, s.nome, "
        "'Impianto ' || i.nome || ': intervento del ' || n.data_intervento, "
        "n.verbale_path "
        "FROM impianti_interventi n JOIN impianti i ON i.id = n.impianto_id "
        "LEFT JOIN strutture s ON s.id = i.struttura_id "
        "WHERE n.verbale_path IS NOT NULL AND n.verbale_path != ''"),
    'strutture': (
        "SELECT s.id, s.id, s.nome, 'Logo della struttura', s.logo_path "
        "FROM strutture s WHERE s.logo_path IS NOT NULL AND s.logo_path != ''"),
}

assert set(_SCHEDE) == set(EFFETTI)

_AVVERTENZA = ("Il volume degli allegati potrebbe non essere montato: "
               "controllalo prima di rimuovere qualunque riferimento.")


@dataclass(frozen=True)
class RiferimentoMancante:
    tabella: str
    colonna: str
    riga_id: int
    struttura_id: int | None
    struttura_nome: str | None
    scheda: str
    percorso: str
    # Il file c'e', ma con maiuscole diverse da quelle scritte nel database
    # (filesystem case-sensitive): non e' perso, e il riferimento NON va tolto.
    maiuscole_diverse: bool = False

    @property
    def chiave(self) -> str:
        return f"{self.tabella}|{self.colonna}|{self.riga_id}|{self.percorso}"

    @property
    def effetto(self) -> str:
        return EFFETTI[self.tabella]


def _esiste_con_maiuscole_diverse(percorso_completo: str) -> bool:
    cartella, nome = os.path.split(percorso_completo)
    try:
        return any(n.lower() == nome.lower() for n in os.listdir(cartella))
    except OSError:
        return False


def rimovibili(mancanti: Iterable[RiferimentoMancante]) -> list[RiferimentoMancante]:
    """I soli mancanti davvero assenti: quelli con maiuscole diverse non si toccano."""
    return [m for m in mancanti if not m.maiuscole_diverse]


def trova_mancanti(conn: sqlite3.Connection, uploads_path: str) -> list[RiferimentoMancante]:
    """Riferimenti il cui file non esiste sotto uploads_path.

    Il percorso si confronta COME SCRITTO nel database, con le maiuscole
    originali: su Linux il filesystem le distingue, e un controllo in
    minuscolo (come quello degli orfani in pulisci_uploads, che puo' tenersi
    la sua normalizzazione) darebbe per mancanti tutti i file con capitali.
    Se il file esiste nella stessa cartella solo con maiuscole diverse, la voce
    e' marcata `maiuscole_diverse` e non e' rimovibile: toglierne il riferimento
    farebbe diventare orfano un file vivo, che pulisci_uploads cancellerebbe.
    """
    trovati = []
    for tabella, colonna, _dove in COLONNE_ALLEGATI:
        for riga in conn.execute(_SCHEDE[tabella]).fetchall():
            riga_id, struttura_id, nome, scheda, valore = tuple(riga)
            completo = os.path.join(uploads_path, valore.replace('/', os.sep))
            if os.path.exists(completo):
                continue
            trovati.append(RiferimentoMancante(
                tabella, colonna, riga_id, struttura_id, nome,
                scheda or '', valore, _esiste_con_maiuscole_diverse(completo)))
    trovati.sort(key=lambda m: (m.struttura_nome or '', m.tabella, m.riga_id))
    return trovati


def conta_riferimenti(conn: sqlite3.Connection) -> int:
    """Righe con un riferimento valorizzato, su tutte le colonne di COLONNE_ALLEGATI."""
    totale = 0
    for tabella, colonna, _dove in COLONNE_ALLEGATI:
        totale += conn.execute(
            f"SELECT COUNT(*) FROM {tabella} "
            f"WHERE {colonna} IS NOT NULL AND {colonna} != ''").fetchone()[0]
    return totale


def motivo_rifiuto(uploads_path: str, n_mancanti: int, n_riferimenti: int) -> str | None:
    """Perche' NON si dovrebbe rimuovere nulla, o None se l'insieme e' plausibile.

    Stesso principio di pulisci_uploads._verifica_insieme_plausibile e del
    rifiuto di '--elimina': una cartella assente, vuota o con una quota enorme
    di riferimenti mancanti indica quasi sempre un volume non montato, non
    degli allegati davvero persi.
    """
    if not os.path.isdir(uploads_path):
        return f"La cartella degli allegati non esiste ({uploads_path}). {_AVVERTENZA}"
    ha_file = any(nomi for _c, _s, nomi in os.walk(uploads_path))
    if not ha_file and n_riferimenti > 0:
        return f"La cartella degli allegati e' vuota ({uploads_path}). {_AVVERTENZA}"
    if (n_mancanti > MINIMO_PER_QUOTA and n_riferimenti
            and n_mancanti / n_riferimenti > SOGLIA_QUOTA):
        return (f"{n_mancanti} riferimenti su {n_riferimenti} "
                f"({round(100 * n_mancanti / n_riferimenti)} %) puntano a file "
                f"assenti. {_AVVERTENZA}")
    return None


class RimozioneRifiutata(Exception):
    """L'insieme dei mancanti non e' plausibile: nessuna scrittura e' avvenuta."""


@dataclass
class EsitoRimozione:
    rimossi: list[RiferimentoMancante]
    ignorate: int   # chiavi inviate che non corrispondono a un mancante attuale


def rimuovi_riferimenti(conn: sqlite3.Connection, uploads_path: str,
                        chiavi_mostrate: Iterable[str]) -> EsitoRimozione:
    """Toglie dal database i soli riferimenti mostrati e ancora mancanti.

    Non e' mai automatica: la chiama soltanto la pagina di conferma. Tocca solo
    il database (mai file su disco) e non fa commit: lo fa chi chiama, dentro
    la sua transazione. Tabella e colonna vengono da COLONNE_ALLEGATI tramite
    il RiferimentoMancante ricalcolato, mai dalla stringa inviata; ogni
    scrittura richiede anche che il valore sia ancora quello mostrato.
    """
    mancanti = rimovibili(trova_mancanti(conn, uploads_path))
    motivo = motivo_rifiuto(uploads_path, len(mancanti), conta_riferimenti(conn))
    if motivo:
        raise RimozioneRifiutata(motivo)
    indice = {m.chiave: m for m in mancanti}
    rimossi = []
    ignorate = 0
    viste = set()
    for chiave in chiavi_mostrate:
        if chiave in viste:
            continue
        viste.add(chiave)
        m = indice.get(chiave)
        if m is None:
            ignorate += 1
            continue
        if m.effetto == 'cancella':
            cur = conn.execute(
                f"DELETE FROM {m.tabella} WHERE id = ? AND {m.colonna} = ?",
                (m.riga_id, m.percorso))
        else:
            nuovo = 'NULL' if m.effetto == 'svuota' else "''"
            cur = conn.execute(
                f"UPDATE {m.tabella} SET {m.colonna} = {nuovo} "
                f"WHERE id = ? AND {m.colonna} = ?", (m.riga_id, m.percorso))
        if cur.rowcount:
            rimossi.append(m)
        else:
            ignorate += 1
    return EsitoRimozione(rimossi, ignorate)
