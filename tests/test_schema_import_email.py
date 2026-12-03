"""3.0.0 - colonne dell'import automatico via email (schema 300).

Installazione nuova (schema.sql) e migrata (schema_import_email) devono
coincidere; la versione sale solo se le colonne esistono davvero.
"""
import os
import re
import sqlite3

import pytest

from schema_ia import SCHEMA_VERSION_CORRENTE
from schema_import_email import (COLONNE_IMPORT_EMAIL, colonne_import_email_presenti,
                                 crea_colonne_import_email)
from schema_telegram import COLONNE_TELEGRAM

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABELLE = ('apparecchi', 'verifiche', 'manutenzioni', 'import_history', 'utenti')


def _schema_2_9_3_testo():
    """schema.sql privato delle colonne 3.0.0, solo nei quattro CREATE TABLE
    di destinazione (import_preview e uso_ia_principale hanno gia' import_id)."""
    with open(os.path.join(RADICE, 'schema.sql'), encoding='utf-8') as f:
        testo = f.read()
    for tabella in TABELLE:
        m = re.search(r'CREATE TABLE IF NOT EXISTS %s \(\r?\n.*?\r?\n\);' % tabella, testo, re.S)
        blocco = m.group(0)
        nuovo = blocco
        for t, colonna, _ in COLONNE_IMPORT_EMAIL + COLONNE_TELEGRAM:
            if t != tabella:
                continue
            nuovo, n = re.subn(r'^[ \t]*%s\s[^\n]*\n' % colonna, '', nuovo, flags=re.M)
            assert n == 1, (tabella, colonna)
        testo = testo.replace(blocco, nuovo)
    return testo


def _schema_2_9_3(percorso):
    """Crea un database come l'avrebbe lasciato la 2.9.3 (user_version 291)."""
    conn = sqlite3.connect(str(percorso))
    conn.executescript(_schema_2_9_3_testo())
    conn.execute('PRAGMA user_version = 291')
    conn.commit()
    return conn


def _indici(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


@pytest.fixture
def db_2_9_3(tmp_path):
    os.makedirs(tmp_path / 'data', exist_ok=True)
    conn = _schema_2_9_3(tmp_path / 'data' / 'test.sqlite')
    assert not colonne_import_email_presenti(conn)
    conn.close()


def test_colonne_presenti_su_installazione_nuova(conn):
    for tabella, colonna, _ in COLONNE_IMPORT_EMAIL:
        assert colonna in {r[1] for r in conn.execute(f"PRAGMA table_info({tabella})")}
    assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION_CORRENTE


def test_database_2_9_3_parte_e_migra(db_2_9_3, app):
    import models
    with app.app_context():
        c = models.get_db()
        assert colonne_import_email_presenti(c)
        assert c.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION_CORRENTE
        assert 'idx_apparecchi_import' in _indici(c)


def test_versione_resta_291_se_mancano_le_colonne(app, monkeypatch):
    import models
    with app.app_context():
        db = models.get_db()
        db.execute('PRAGMA user_version = 291')
        db.commit()
        monkeypatch.setattr(models, 'colonne_import_email_presenti', lambda c: False)
        models.apply_schema_updates()
        assert db.execute('PRAGMA user_version').fetchone()[0] == 291


def test_migrate_porta_a_310(tmp_path):
    import migrate
    percorso = tmp_path / 'v293.sqlite'
    conn = _schema_2_9_3(percorso)
    _, _, pendenti = migrate.analyze(conn)
    assert [m.id for m in pendenti] == ['v3.0.0', 'v3.1.0']
    assert migrate.apply_all(conn, str(percorso), {}, pendenti)
    assert migrate.get_user_version(conn) == 310
    assert colonne_import_email_presenti(conn)
    assert 'idx_import_history_hash' in _indici(conn)
    conn.close()


def test_crea_colonne_e_idempotente(tmp_path):
    conn = _schema_2_9_3(tmp_path / 'x.sqlite')
    crea_colonne_import_email(conn)
    crea_colonne_import_email(conn)
    assert colonne_import_email_presenti(conn)
    conn.close()


def test_cancellare_l_import_lascia_le_righe(conn, scenario_base):
    iid = conn.execute(
        "INSERT INTO import_history (tipo_import, filename, filepath, struttura_id) "
        "VALUES ('inventario', 'a.csv', 'a.csv', ?)", (scenario_base['struttura_id'],)).lastrowid
    aid = conn.execute(
        "INSERT INTO apparecchi (divisione_id, matricola, marca, modello, struttura_id, import_id) "
        "VALUES (?, 'SN1', 'ACME', 'M1', ?, ?)",
        (scenario_base['divisione_id'], scenario_base['struttura_id'], iid)).lastrowid
    conn.commit()
    assert conn.execute('SELECT import_id FROM apparecchi WHERE id=?', (aid,)).fetchone()[0] == iid
    conn.execute('DELETE FROM import_history WHERE id=?', (iid,))
    conn.commit()
    assert conn.execute('SELECT import_id FROM apparecchi WHERE id=?', (aid,)).fetchone()[0] is None


def test_tetto_dei_backup_e_310():
    assert SCHEMA_VERSION_CORRENTE == 310
