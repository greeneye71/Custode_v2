"""3.1.0 - colonne del bot Telegram (schema 310).

Installazione nuova (schema.sql) e migrata (schema_telegram) devono
coincidere; la versione sale solo se le colonne esistono davvero.
"""
import os
import re
import sqlite3

import pytest

from schema_ia import SCHEMA_VERSION_CORRENTE
from schema_telegram import (COLONNE_TELEGRAM, colonne_telegram_presenti,
                             crea_colonne_telegram)

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABELLE = ('utenti', 'import_history')


def _schema_3_0_3_testo():
    """schema.sql privato delle colonne 3.1.0."""
    with open(os.path.join(RADICE, 'schema.sql'), encoding='utf-8') as f:
        testo = f.read()
    for tabella in TABELLE:
        m = re.search(r'CREATE TABLE IF NOT EXISTS %s \(\r?\n.*?\r?\n\);' % tabella, testo, re.S)
        blocco = m.group(0)
        nuovo = blocco
        for t, colonna, _ in COLONNE_TELEGRAM:
            if t != tabella:
                continue
            nuovo, n = re.subn(r'^[ \t]*%s\s[^\n]*\n' % colonna, '', nuovo, flags=re.M)
            assert n == 1, (tabella, colonna)
        testo = testo.replace(blocco, nuovo)
    return testo


def _schema_3_0_3(percorso):
    conn = sqlite3.connect(str(percorso))
    conn.executescript(_schema_3_0_3_testo())
    conn.execute('PRAGMA user_version = 300')
    conn.commit()
    return conn


def _colonne(conn, tabella):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({tabella})")}


def _indici(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


@pytest.fixture
def db_3_0_3(tmp_path):
    os.makedirs(tmp_path / 'data', exist_ok=True)
    conn = _schema_3_0_3(tmp_path / 'data' / 'test.sqlite')
    assert not colonne_telegram_presenti(conn)
    conn.close()


def test_colonne_e_indice_su_installazione_nuova(conn):
    for tabella, colonna, _ in COLONNE_TELEGRAM:
        assert colonna in _colonne(conn, tabella)
    assert 'idx_utenti_telegram_id' in _indici(conn)
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 310


def test_telegram_id_unico_solo_se_valorizzato(conn):
    def nuovo(email, tid):
        conn.execute(
            "INSERT INTO utenti (email, password_hash, nome, cognome, ruolo, telegram_id) "
            "VALUES (?, 'x', 'N', 'C', 'utente', ?)", (email, tid))
    nuovo('a@t.it', None)
    nuovo('b@t.it', None)
    nuovo('c@t.it', 555)
    with pytest.raises(sqlite3.IntegrityError):
        nuovo('d@t.it', 555)
    conn.rollback()


def test_database_3_0_3_migra_all_avvio(db_3_0_3, app):
    import models
    with app.app_context():
        c = models.get_db()
        assert colonne_telegram_presenti(c)
        assert c.execute('PRAGMA user_version').fetchone()[0] == 310
        assert 'idx_utenti_telegram_id' in _indici(c)


def test_versione_resta_300_se_mancano_le_colonne(app, monkeypatch):
    import models
    with app.app_context():
        db = models.get_db()
        db.execute('PRAGMA user_version = 300')
        db.commit()
        monkeypatch.setattr(models, 'colonne_telegram_presenti', lambda c: False)
        models.apply_schema_updates()
        assert db.execute('PRAGMA user_version').fetchone()[0] == 300


def test_migrate_porta_a_310(tmp_path):
    import migrate
    percorso = tmp_path / 'v303.sqlite'
    conn = _schema_3_0_3(percorso)
    _, _, pendenti = migrate.analyze(conn)
    assert [m.id for m in pendenti] == ['v3.1.0']
    assert migrate.apply_all(conn, str(percorso), {}, pendenti)
    assert migrate.get_user_version(conn) == 310
    assert migrate.describe_version(conn)[0] == 'v3.1.0 (ultima)'
    assert 'idx_utenti_telegram_id' in _indici(conn)
    conn.close()


def test_init_db_non_dichiara_310_senza_le_colonne(tmp_path, app):
    """init_db() gira prima delle migrazioni: su un 3.0.x non deve alzare la versione."""
    import models
    percorso = tmp_path / 'v303.sqlite'
    conn = _schema_3_0_3(percorso)
    conn.close()
    with app.app_context():
        c = sqlite3.connect(str(percorso))
        c.row_factory = sqlite3.Row
        from unittest import mock
        with mock.patch.object(models, 'get_db', return_value=c):
            models.init_db()
        assert c.execute('PRAGMA user_version').fetchone()[0] == 300
        assert not colonne_telegram_presenti(c)
        c.close()


def test_installazione_nuova_arriva_a_310_dopo_create_app(conn):
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 310


def test_crea_colonne_telegram_idempotente(tmp_path):
    conn = _schema_3_0_3(tmp_path / 'x.sqlite')
    crea_colonne_telegram(conn)
    crea_colonne_telegram(conn)
    assert colonne_telegram_presenti(conn)
    conn.close()


def test_tetto_dei_backup_e_310():
    assert SCHEMA_VERSION_CORRENTE == 310
