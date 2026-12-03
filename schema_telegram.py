"""
MedInventory - DDL delle colonne del bot Telegram (3.1.0).

Come ``schema_import_email.py``, e' condiviso da due percorsi di migrazione che
non possono importarsi a vicenda:

- ``models.apply_schema_updates()``, che gira a ogni avvio dell'applicazione;
- ``migrate.py``, strumento standalone che non importa Flask.

Contenuto: nessuna tabella nuova, solo colonne.

- ``utenti.telegram_id``: id dell'utente Telegram collegato all'account
  (unico, solo se valorizzato). ``telegram_collegato_il`` e
  ``telegram_codice_scade`` sono date UTC ``'%Y-%m-%d %H:%M:%S'``;
  ``telegram_codice_hash`` e' l'hash del codice di collegamento monouso.
- ``import_history.canale``: da dove e' arrivato l'import (es. ``telegram``).

L'indice sta solo qui e non in ``schema.sql``: ``init_db()`` esegue
``schema.sql`` a ogni avvio, prima delle migrazioni, e un indice su una colonna
non ancora aggiunta a un database vecchio fermerebbe l'avvio.

Modulo senza Flask: lavora su una ``sqlite3.Connection`` qualsiasi.
"""

import sqlite3

# Versione schema (PRAGMA user_version): major*100 + minor*10 + patch.
SCHEMA_VERSION_TELEGRAM = 310

# (tabella, colonna, definizione) aggiunte con ALTER TABLE.
COLONNE_TELEGRAM = (
    ('utenti', 'telegram_id', 'INTEGER'),
    ('utenti', 'telegram_collegato_il', 'TEXT'),
    ('utenti', 'telegram_codice_hash', 'TEXT'),
    ('utenti', 'telegram_codice_scade', 'TEXT'),
    ('import_history', 'canale', 'TEXT'),
)

DDL_INDICI_TELEGRAM = [
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_utenti_telegram_id "
    "ON utenti(telegram_id) WHERE telegram_id IS NOT NULL",
]


def _colonna_presente(conn, tabella, colonna):
    return any(r[1] == colonna
               for r in conn.execute(f"PRAGMA table_info({tabella})").fetchall())


def crea_colonne_telegram(conn):
    """Applica colonne e indici in modo idempotente. Non fa commit."""
    for tabella, colonna, definizione in COLONNE_TELEGRAM:
        if not _colonna_presente(conn, tabella, colonna):
            conn.execute(f"ALTER TABLE {tabella} ADD COLUMN {colonna} {definizione}")
    for sql in DDL_INDICI_TELEGRAM:
        conn.execute(sql)


def colonne_telegram_presenti(conn):
    """True se tutte le colonne 3.1.0 risultano gia' applicate."""
    try:
        return all(_colonna_presente(conn, t, c) for t, c, _ in COLONNE_TELEGRAM)
    except sqlite3.Error:
        return False
