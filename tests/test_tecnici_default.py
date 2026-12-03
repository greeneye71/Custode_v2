"""3.0.2: i tecnici sono abilitati di default sulle strutture nuove.

Il superadmin toglie l'abilitazione dal modulo del tecnico; non deve piu'
ricordarsi di aggiungerla a ogni struttura creata.
"""
import pytest
from werkzeug.security import generate_password_hash


@pytest.fixture
def dati(app):
    from models import execute
    with app.app_context():
        h = generate_password_hash('Passw0rd!')
        esistente = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Vecchia','V',1)").lastrowid
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('super@x.it',?,'S','S','superadmin',0)", (h,))
        tecnici = {}
        for chiave, attivo, eliminato in (('attivo', 1, None), ('spento', 0, None),
                                          ('cancellato', 0, '2026-11-01 10:00:00')):
            tecnici[chiave] = execute(
                "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,attivo,"
                "eliminato_il,primo_accesso) VALUES (?,?,'T','T','tecnico',?,?,0)",
                (f'{chiave}@x.it', h, attivo, eliminato)).lastrowid
    return {'esistente': esistente, 'tecnici': tecnici}


def _entra(client, email='super@x.it'):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


def _abilitati(app, struttura_id):
    from models import query_all
    with app.app_context():
        return {r['tecnico_id'] for r in query_all(
            "SELECT tecnico_id FROM tecnici_strutture WHERE struttura_id = ?", (struttura_id,))}


def test_struttura_nuova_abilita_i_tecnici_attivi(client, app, dati):
    from models import query_one
    _entra(client)
    client.post('/strutture/nuova', data={'nome': 'Clinica Nuova'}, follow_redirects=True)
    with app.app_context():
        nuova = query_one("SELECT id FROM strutture WHERE nome = 'Clinica Nuova'")['id']
    assert _abilitati(app, nuova) == {dati['tecnici']['attivo']}


def test_le_strutture_esistenti_non_cambiano(client, app, dati):
    _entra(client)
    client.post('/strutture/nuova', data={'nome': 'Clinica Nuova'}, follow_redirects=True)
    assert _abilitati(app, dati['esistente']) == set()


def test_l_abilitazione_si_toglie_dal_modulo_del_tecnico(client, app, dati):
    from models import query_one
    _entra(client)
    client.post('/strutture/nuova', data={'nome': 'Clinica Nuova'}, follow_redirects=True)
    with app.app_context():
        nuova = query_one("SELECT id FROM strutture WHERE nome = 'Clinica Nuova'")['id']
    tecnico = dati['tecnici']['attivo']
    client.post(f'/admin/tecnici/{tecnico}/modifica', data={
        'nome': 'T', 'cognome': 'T', 'email': 'attivo@x.it',
        'strutture': [str(dati['esistente'])]}, follow_redirects=True)
    assert _abilitati(app, nuova) == set()
    assert _abilitati(app, dati['esistente']) == {tecnico}


def test_modulo_nuovo_tecnico_propone_tutte_le_strutture(client, app, dati):
    _entra(client)
    html = client.get('/admin/tecnici/nuovo').get_data(as_text=True)
    assert html.count('checked') >= 1
    assert f'value="{dati["esistente"]}"' in html
    riga = html.split(f'value="{dati["esistente"]}"', 1)[1].split('>', 1)[0]
    assert 'checked' in riga


def test_abilita_tecnici_su_connessione_grezza(app, dati):
    """Usato anche da importa_installazione.py, fuori da Flask."""
    import sqlite3
    from utente_service import abilita_tecnici
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    try:
        nuova = conn.execute("INSERT INTO strutture (nome,codice,attiva) "
                             "VALUES ('Grezza','G',1)").lastrowid
        assert abilita_tecnici(conn, nuova) == 1
        assert abilita_tecnici(conn, nuova) == 0
        conn.commit()
    finally:
        conn.close()
    assert _abilitati(app, nuova) == {dati['tecnici']['attivo']}
