"""
MedInventory - DDL della parte IA dello schema (2.9.1).

Come ``schema_impianti.py``, e' condiviso da due percorsi di migrazione che non
possono importarsi a vicenda:

- ``models.apply_schema_updates()``, che gira a ogni avvio dell'applicazione;
- ``migrate.py``, strumento standalone che non importa Flask - e' cio' che gli
  permette di puntare con ``--db`` a un'altra installazione.

Contenuto:

- ``strutture.ia_principale_consentita``: interruttore per struttura del
  provider IA principale (quello pagato dal deployment, vedi
  ``ai_chiavi.usa_principale``). Default 1, cosi' le strutture esistenti
  continuano a funzionare come prima senza migrare righe. E' una colonna di
  ``strutture`` e non una riga di ``strutture_config`` perche' quest'ultima la
  scrive anche l'admin di struttura: la politica non deve poter essere
  allargata da chi ne e' vincolato.

Modulo senza Flask: lavora su una ``sqlite3.Connection`` qualsiasi.
"""

import sqlite3

# (tabella, colonna, definizione) aggiunte con ALTER TABLE.
COLONNE_IA = (
    ('strutture', 'ia_principale_consentita', 'INTEGER NOT NULL DEFAULT 1'),
)


def _colonna_presente(conn, tabella, colonna):
    return any(r[1] == colonna
               for r in conn.execute(f"PRAGMA table_info({tabella})").fetchall())


def crea_tabelle_ia(conn):
    """Applica il DDL IA in modo idempotente. Non fa commit."""
    for tabella, colonna, definizione in COLONNE_IA:
        if not _colonna_presente(conn, tabella, colonna):
            conn.execute(f"ALTER TABLE {tabella} ADD COLUMN {colonna} {definizione}")


def tabelle_ia_presenti(conn):
    """True se tutto il DDL IA risulta gia' applicato."""
    try:
        return all(_colonna_presente(conn, t, c) for t, c, _ in COLONNE_IA)
    except sqlite3.Error:
        return False
