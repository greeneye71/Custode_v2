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
- ``uso_ia_principale``: registro d'uso del provider principale, una riga per
  analisi (documento) pagata dal deployment. ``struttura_id`` va in cascata
  con la struttura; divisione, utente e import restano NULL se spariscono:
  la riga resta il conto di cio' che e' stato speso.

Modulo senza Flask: lavora su una ``sqlite3.Connection`` qualsiasi.
"""

import sqlite3

from schema_impianti import SCHEMA_VERSION_IMPIANTI
from schema_import_email import SCHEMA_VERSION_IMPORT_EMAIL
from schema_telegram import SCHEMA_VERSION_TELEGRAM

# Versione schema (PRAGMA user_version) introdotta dalla parte IA.
# Convenzione: major*100 + minor*10 + patch  (v2.9.1 -> 291). Non e' la
# versione corrente: quella e' SCHEMA_VERSION_CORRENTE, qui sotto.
SCHEMA_VERSION_IA = 291

# La versione piu' alta che questo codice sa gestire: e' il tetto oltre il
# quale un backup viene rifiutato come "piu' recente".
SCHEMA_VERSION_CORRENTE = max(SCHEMA_VERSION_IMPIANTI, SCHEMA_VERSION_IA,
                              SCHEMA_VERSION_IMPORT_EMAIL, SCHEMA_VERSION_TELEGRAM)

# (tabella, colonna, definizione) aggiunte con ALTER TABLE.
COLONNE_IA = (
    ('strutture', 'ia_principale_consentita', 'INTEGER NOT NULL DEFAULT 1'),
)


# Tabelle create con CREATE TABLE IF NOT EXISTS, nell'ordine.
TABELLE_IA = ('uso_ia_principale',)

DDL_TABELLE_IA = [
    """CREATE TABLE IF NOT EXISTS uso_ia_principale (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  struttura_id INTEGER NOT NULL REFERENCES strutture(id) ON DELETE CASCADE,
  divisione_id INTEGER REFERENCES divisioni(id) ON DELETE SET NULL,
  utente_id INTEGER REFERENCES utenti(id) ON DELETE SET NULL,
  import_id INTEGER REFERENCES import_history(id) ON DELETE SET NULL,
  origine TEXT NOT NULL CHECK(origine IN ('import', 'email')),
  provider TEXT,
  modello TEXT,
  pagine INTEGER,
  token_input INTEGER,
  token_output INTEGER,
  creato_il TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
)""",
    "CREATE INDEX IF NOT EXISTS idx_uso_ia_principale_struttura "
    "ON uso_ia_principale(struttura_id, creato_il)",
]


def _colonna_presente(conn, tabella, colonna):
    return any(r[1] == colonna
               for r in conn.execute(f"PRAGMA table_info({tabella})").fetchall())


def crea_tabelle_ia(conn):
    """Applica il DDL IA in modo idempotente. Non fa commit."""
    for tabella, colonna, definizione in COLONNE_IA:
        if not _colonna_presente(conn, tabella, colonna):
            conn.execute(f"ALTER TABLE {tabella} ADD COLUMN {colonna} {definizione}")
    for sql in DDL_TABELLE_IA:
        conn.execute(sql)


def tabelle_ia_presenti(conn):
    """True se tutto il DDL IA risulta gia' applicato."""
    try:
        if not all(_colonna_presente(conn, t, c) for t, c, _ in COLONNE_IA):
            return False
        presenti = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        return all(t in presenti for t in TABELLE_IA)
    except sqlite3.Error:
        return False
