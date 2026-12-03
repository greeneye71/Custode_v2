"""3.0.1: un allegato condiviso da piu' righe resta finche' una lo usa.

Il flusso email scrive lo stesso verbale_path su tutte le manutenzioni di un
PDF con piu' apparecchi. Eliminarne una cancellava il file anche alle altre.
"""
import os

import pytest
from werkzeug.security import generate_password_hash

from models import execute, query_one


@pytest.fixture
def scenario(app):
    with app.app_context():
        sid = execute("INSERT INTO strutture (nome, codice, attiva) VALUES ('Clinica', 'CL', 1)").lastrowid
        did = execute("INSERT INTO divisioni (struttura_id, nome, codice) VALUES (?, 'Div', 'D')",
                      (sid,)).lastrowid
        execute("INSERT INTO utenti (struttura_id, nome, cognome, email, password_hash, ruolo, attivo)"
                " VALUES (?, 'A', 'B', 'admin@cond.it', ?, 'admin', 1)",
                (sid, generate_password_hash('Passw0rd!')))
        apparecchi = [execute(
            "INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca, modello)"
            " VALUES (?, ?, ?, 'M', 'X')", (did, sid, f'SN-{n}')).lastrowid for n in range(2)]
        relativo = 'verbali/condiviso.pdf'
        assoluto = os.path.join(app.config['UPLOADS_PATH'], relativo)
        os.makedirs(os.path.dirname(assoluto), exist_ok=True)
        with open(assoluto, 'wb') as f:
            f.write(b'%PDF-1.4 condiviso')
        manutenzioni = [execute(
            "INSERT INTO manutenzioni (apparecchio_id, tipo, data_intervento, verbale_path)"
            " VALUES (?, 'preventiva', '2026-11-01', ?)", (a, relativo)).lastrowid
            for a in apparecchi]
        verifiche = [execute(
            "INSERT INTO verifiche (apparecchio_id, data_verifica, esito, documento_path)"
            " VALUES (?, '2026-11-01', 'positivo', ?)", (a, relativo)).lastrowid
            for a in apparecchi]
    return {'file': assoluto, 'manutenzioni': manutenzioni, 'verifiche': verifiche}


def _entra(client):
    client.post('/login', data={'email': 'admin@cond.it', 'password': 'Passw0rd!'})


def test_file_condiviso_resta_finche_una_riga_lo_usa(client, app, scenario):
    _entra(client)
    for mid in scenario['manutenzioni']:
        client.post(f'/manutenzioni/{mid}/elimina')
    client.post(f"/verifiche/{scenario['verifiche'][0]}/elimina")
    assert os.path.exists(scenario['file'])
    with app.app_context():
        assert query_one("SELECT COUNT(*) AS c FROM manutenzioni")['c'] == 0

    client.post(f"/verifiche/{scenario['verifiche'][1]}/elimina")
    assert not os.path.exists(scenario['file'])


def test_rimuovi_allegati_orfani_non_esce_da_uploads(app, tmp_path):
    from models import rimuovi_allegati_orfani
    fuori = tmp_path / 'fuori.pdf'
    fuori.write_bytes(b'x')
    with app.test_request_context():
        rimuovi_allegati_orfani([os.path.relpath(fuori, app.config['UPLOADS_PATH'])])
    assert fuori.exists()
