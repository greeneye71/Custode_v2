"""
MedInventory - DDL delle colonne dell'import automatico via email (3.0.0).

Come ``schema_ia.py``, e' condiviso da due percorsi di migrazione che non
possono importarsi a vicenda:

- ``models.apply_schema_updates()``, che gira a ogni avvio dell'applicazione;
- ``migrate.py``, strumento standalone che non importa Flask.

Contenuto: nessuna tabella nuova, solo colonne.

- ``apparecchi/verifiche/manutenzioni.import_id``: l'import che ha creato la
  riga. ``ON DELETE SET NULL``: cancellare lo storico degli import non deve
  toccare i dati. Serve ad annullare un import automatico.
- ``import_history``: ``hash_sha256`` (doppioni), ``conferma_automatica``,
  ``riconoscimento`` (JSON), ``attesa_inventario_fino`` (UTC), ``annullato_il``.

Gli indici stanno solo qui e non in ``schema.sql``: ``init_db()`` esegue
``schema.sql`` a ogni avvio, prima delle migrazioni, e un indice su una colonna
non ancora aggiunta a un database vecchio fermerebbe l'avvio.

Modulo senza Flask: lavora su una ``sqlite3.Connection`` qualsiasi.
"""

import sqlite3

# Versione schema (PRAGMA user_version): major*100 + minor*10 + patch.
SCHEMA_VERSION_IMPORT_EMAIL = 300

_IMPORT_ID = 'INTEGER REFERENCES import_history(id) ON DELETE SET NULL'

# (tabella, colonna, definizione) aggiunte con ALTER TABLE.
COLONNE_IMPORT_EMAIL = (
    ('apparecchi', 'import_id', _IMPORT_ID),
    ('verifiche', 'import_id', _IMPORT_ID),
    ('manutenzioni', 'import_id', _IMPORT_ID),
    ('import_history', 'hash_sha256', 'TEXT'),
    ('import_history', 'conferma_automatica', 'INTEGER NOT NULL DEFAULT 0'),
    ('import_history', 'riconoscimento', 'TEXT'),
    ('import_history', 'attesa_inventario_fino', 'TEXT'),
    ('import_history', 'annullato_il', 'TEXT'),
)

DDL_INDICI_IMPORT_EMAIL = [
    "CREATE INDEX IF NOT EXISTS idx_apparecchi_import ON apparecchi(import_id)",
    "CREATE INDEX IF NOT EXISTS idx_verifiche_import ON verifiche(import_id)",
    "CREATE INDEX IF NOT EXISTS idx_manutenzioni_import ON manutenzioni(import_id)",
    "CREATE INDEX IF NOT EXISTS idx_import_history_hash ON import_history(hash_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_import_history_attesa "
    "ON import_history(attesa_inventario_fino)",
]


def _colonna_presente(conn, tabella, colonna):
    return any(r[1] == colonna
               for r in conn.execute(f"PRAGMA table_info({tabella})").fetchall())


def crea_colonne_import_email(conn):
    """Applica colonne e indici in modo idempotente. Non fa commit."""
    for tabella, colonna, definizione in COLONNE_IMPORT_EMAIL:
        if not _colonna_presente(conn, tabella, colonna):
            conn.execute(f"ALTER TABLE {tabella} ADD COLUMN {colonna} {definizione}")
    for sql in DDL_INDICI_IMPORT_EMAIL:
        conn.execute(sql)


def colonne_import_email_presenti(conn):
    """True se tutte le colonne 3.0.0 risultano gia' applicate."""
    try:
        return all(_colonna_presente(conn, t, c) for t, c, _ in COLONNE_IMPORT_EMAIL)
    except sqlite3.Error:
        return False
