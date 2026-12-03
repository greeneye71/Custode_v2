"""
MedInventory - Annullamento di un import confermato automaticamente (3.0.0).

Eccezione esplicita al soft delete: gli apparecchi non si cancellano mai,
tranne qui. Un import confermato da solo, senza che nessuno l'abbia guardato,
puo' aver scritto dati sbagliati; entro FINESTRA_GIORNI dalla conferma chi
amministra la struttura puo' toglierli come se non fossero mai entrati. I dati
di un import annullato non sono mai stati validi, quindi non diventano
'dismesso': spariscono.

Si cancella solo cio' che l'import ha inserito (righe con il suo `import_id`)
e solo se nessuno ci ha costruito sopra: una manutenzione, un documento, un
accessorio o una verifica di altra provenienza su una scheda nuova, una scheda
modificata a mano, una verifica corretta dopo l'import bloccano tutto. Le
schede esistenti che l'inventario ha completato restano come sono: sono
mostrate, non toccate.

Modulo senza Flask: lavora su una ``sqlite3.Connection`` con
``row_factory = sqlite3.Row`` e non fa commit.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

FINESTRA_GIORNI = 7


@dataclass
class Valutazione:
    annullabile: bool
    motivi: list[str] = field(default_factory=list)
    apparecchi: list[dict] = field(default_factory=list)
    verifiche: list[dict] = field(default_factory=list)
    manutenzioni: list[dict] = field(default_factory=list)
    aggiornati: list[dict] = field(default_factory=list)


class AnnullamentoRifiutato(Exception):
    """L'import non si puo' annullare; `motivi` dice perche'."""

    def __init__(self, motivi):
        super().__init__('; '.join(motivi))
        self.motivi = list(motivi)


def _utc_naive(momento):
    if momento.tzinfo is not None:
        momento = momento.astimezone(timezone.utc).replace(tzinfo=None)
    return momento


def _leggi_data(testo):
    try:
        return datetime.fromisoformat(str(testo))
    except (TypeError, ValueError):
        return None


def scheda(riga):
    """Nome di una scheda per i messaggi: marca, modello, matricola."""
    nome = ' '.join(p for p in (riga.get('marca'), riga.get('modello')) if p) or 'Apparecchio'
    return f"{nome} (matricola {riga.get('matricola') or '-'})"


def entro_finestra(completed_at, adesso):
    """True se `completed_at` (UTC, testo SQLite) e' entro FINESTRA_GIORNI da `adesso`."""
    completato = _leggi_data(completed_at)
    if completato is None:
        return False
    return _utc_naive(adesso) - completato <= timedelta(days=FINESTRA_GIORNI)


def _tutte(conn, sql, parametri):
    return [dict(r) for r in conn.execute(sql, parametri).fetchall()]


def _conta(conn, sql, parametri):
    return conn.execute(sql, parametri).fetchone()[0]


def _modificata_dopo(conn, entita, entita_id):
    """True se il registro ha, per la riga, una voce diversa dalla creazione.

    Gli id sono AUTOINCREMENT: una voce di registro con questo id non puo'
    riferirsi a una riga precedente cancellata.
    """
    return bool(_conta(conn, "SELECT COUNT(*) FROM log_attivita WHERE entita = ? "
                             "AND entita_id = ? AND azione != 'creazione'",
                       (entita, entita_id)))


def valuta(conn, import_id, adesso):
    """Cosa cancellerebbe l'annullamento e cosa lo impedisce. Non scrive."""
    rec = conn.execute("SELECT * FROM import_history WHERE id = ?", (import_id,)).fetchone()
    if rec is None:
        return Valutazione(False, ["Import non trovato."])

    motivi = []
    if not rec['conferma_automatica']:
        motivi.append("L'import non e' stato confermato automaticamente: "
                      "si annulla solo un import automatico.")
    if rec['annullato_il']:
        motivi.append(f"Import gia' annullato il {rec['annullato_il']}.")
    if not entro_finestra(rec['completed_at'], adesso):
        motivi.append(f"Sono passati piu' di {FINESTRA_GIORNI} giorni dalla conferma: "
                      "l'import non si puo' piu' annullare.")

    apparecchi = _tutte(conn,
                        "SELECT id, marca, modello, matricola, updated_by FROM apparecchi "
                        "WHERE import_id = ? ORDER BY id", (import_id,))
    verifiche = _tutte(conn,
                       "SELECT v.id, v.data_verifica, v.esito, v.documento_path, "
                       "a.marca, a.modello, a.matricola "
                       "FROM verifiche v JOIN apparecchi a ON a.id = v.apparecchio_id "
                       "WHERE v.import_id = ? ORDER BY v.id", (import_id,))
    manutenzioni = _tutte(conn,
                          "SELECT m.id, m.tipo, m.data_intervento, m.verbale_path, "
                          "a.marca, a.modello, a.matricola "
                          "FROM manutenzioni m JOIN apparecchi a ON a.id = m.apparecchio_id "
                          "WHERE m.import_id = ? ORDER BY m.id", (import_id,))
    aggiornati = []
    if rec['tipo_import'] == 'inventario':
        # Solo l'inventario completa schede esistenti; in un import di
        # verifiche o verbali l'abbinamento non modifica la scheda.
        aggiornati = _tutte(conn,
                            "SELECT DISTINCT a.id, a.marca, a.modello, a.matricola "
                            "FROM import_preview ip JOIN apparecchi a "
                            "ON a.id = ip.apparecchio_match_id "
                            "WHERE ip.import_id = ? AND ip.stato = 'imported' "
                            "ORDER BY a.id", (import_id,))

    for app in apparecchi:
        nome = scheda(app)
        if _conta(conn, "SELECT COUNT(*) FROM manutenzioni WHERE apparecchio_id = ? "
                        "AND (import_id IS NULL OR import_id != ?)", (app['id'], import_id)):
            motivi.append(f"{nome}: ha manutenzioni registrate fuori da questo import.")
        if _conta(conn, "SELECT COUNT(*) FROM documenti WHERE apparecchio_id = ?", (app['id'],)):
            motivi.append(f"{nome}: ha documenti allegati dopo l'import.")
        if _conta(conn, "SELECT COUNT(*) FROM accessori WHERE apparecchio_id = ?", (app['id'],)):
            motivi.append(f"{nome}: ha accessori aggiunti dopo l'import.")
        if _conta(conn, "SELECT COUNT(*) FROM verifiche WHERE apparecchio_id = ? "
                        "AND (import_id IS NULL OR import_id != ?)", (app['id'], import_id)):
            motivi.append(f"{nome}: ha verifiche registrate fuori da questo import.")
        # updated_by non basta: la fusione riscrive la scheda superstite senza
        # toccarlo. Qualunque voce di registro diversa dalla creazione
        # (modifica, fusione, dismissione...) vuol dire che qualcuno ci ha
        # lavorato sopra.
        if (app['updated_by'] is not None
                or _modificata_dopo(conn, 'apparecchi', app['id'])):
            motivi.append(f"{nome}: la scheda e' stata modificata dopo l'import.")

    for ver in verifiche:
        if _modificata_dopo(conn, 'verifiche', ver['id']):
            motivi.append(f"Verifica del {ver['data_verifica']} su {scheda(ver)}: "
                          "modificata dopo l'import.")
    for man in manutenzioni:
        # Anche un verbale caricato dopo passa dalla modifica della manutenzione.
        if _modificata_dopo(conn, 'manutenzioni', man['id']):
            motivi.append(f"Manutenzione del {man['data_intervento']} su {scheda(man)}: "
                          "modificata dopo l'import.")

    return Valutazione(not motivi, motivi, apparecchi, verifiche, manutenzioni, aggiornati)


def annulla(conn, import_id, adesso):
    """Cancella le righe inserite dall'import e lo segna annullato. Non fa commit.

    Restituisce (valutazione, percorsi relativi degli allegati da rimuovere
    dopo il commit). Solleva AnnullamentoRifiutato se valuta() lo blocca.
    """
    # BEGIN IMMEDIATE prima dei controlli: prende subito il lock di scrittura,
    # cosi' tra la valutazione e le DELETE nessun'altra connessione puo'
    # aggiungere una manutenzione o modificare una scheda. Se il chiamante ha
    # gia' una transazione aperta, il lock e' affar suo.
    aperta_qui = not conn.in_transaction
    if aperta_qui:
        conn.execute("BEGIN IMMEDIATE")
    v = valuta(conn, import_id, adesso)
    if not v.annullabile:
        if aperta_qui:
            conn.rollback()
        raise AnnullamentoRifiutato(v.motivi)

    ids = [a['id'] for a in v.apparecchi]
    if ids:
        # import_preview.apparecchio_match_id non ha ON DELETE: un import in
        # attesa abbinato a una di queste schede perde l'abbinamento.
        segnaposto = ','.join('?' * len(ids))
        conn.execute("UPDATE import_preview SET apparecchio_match_id = NULL "
                     f"WHERE apparecchio_match_id IN ({segnaposto})", ids)
    conn.execute("DELETE FROM verifiche WHERE import_id = ?", (import_id,))
    conn.execute("DELETE FROM manutenzioni WHERE import_id = ?", (import_id,))
    conn.execute("DELETE FROM apparecchi WHERE import_id = ?", (import_id,))
    conn.execute("UPDATE import_history SET annullato_il = datetime('now') WHERE id = ?",
                 (import_id,))

    file = [r['documento_path'] for r in v.verifiche if r['documento_path']]
    file += [r['verbale_path'] for r in v.manutenzioni if r['verbale_path']]
    return v, file
