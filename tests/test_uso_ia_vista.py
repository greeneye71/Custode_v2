"""Vista /admin/uso-ia: filtri, totali, paginazione, isolamento e accesso."""
import re

import pytest
from werkzeug.security import generate_password_hash


def righe(r):
    return len(re.findall(rb'class="riga-uso"', r.data))


def totali(r):
    m = re.search(rb'id="uso-ia-totali".*?<div class="card">\s*<div class="table', r.data, re.S)
    return m.group(0)


def test_formatta_token():
    from models import formatta_token
    assert [formatta_token(x) for x in (None, 0, 999, 12345, 1_250_000)] == \
        ['—', '0', '999', '12k', '1.2M']


def _utente(email, ruolo, struttura):
    from models import execute
    execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES (?,?,'N','C',?,?,0)",
            (email, generate_password_hash('Passw0rd!'), ruolo, struttura))


def _uso(struttura, creato, ti=None, to=None, pagine=None):
    from models import execute
    execute("INSERT INTO uso_ia_principale (struttura_id, origine, modello, pagine, "
            "token_input, token_output, creato_il) VALUES (?, 'import', 'm', ?, ?, ?, ?)",
            (struttura, pagine, ti, to, creato))


@pytest.fixture
def scenario(app):
    from models import execute
    with app.app_context():
        a = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica A','A',1)").lastrowid
        b = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica B','B',1)").lastrowid
        _utente('super@x.it', 'superadmin', None)
        _utente('admin@a.it', 'admin', a)
        _uso(a, '2026-10-05 10:00:00', 10000, 2000, 3)
        _uso(a, '2026-11-05 10:00:00', 2000, 1000, 1)
        _uso(b, '2026-11-06 10:00:00', 12345, 3000, 2)
    return {'a': a, 'b': b}


def entra(client, email):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


def test_superadmin_vede_tutte(client, scenario):
    entra(client, 'super@x.it')
    r = client.get('/admin/uso-ia')
    assert r.status_code == 200 and righe(r) == 3 and b'12k / 3k' in r.data


def test_filtri_struttura_mese(client, scenario):
    entra(client, 'super@x.it')
    r = client.get(f"/admin/uso-ia?struttura_id={scenario['b']}&mese=2026-11")
    assert righe(r) == 1
    assert righe(client.get('/admin/uso-ia?mese=2026-11')) == 2
    assert righe(client.get('/admin/uso-ia?mese=non-valido')) == 3


def test_totali_per_struttura(client, scenario):
    entra(client, 'super@x.it')
    r = client.get(f"/admin/uso-ia?struttura_id={scenario['a']}")
    assert b'12k / 3k' in totali(r)


def test_token_null_non_e_zero(app, client, scenario):
    with app.app_context():
        _uso(scenario['b'], '2026-12-01 10:00:00')
    entra(client, 'super@x.it')
    r = client.get('/admin/uso-ia?mese=2026-12')
    assert '— / —'.encode() in r.data


def test_negata_ad_admin_multi(client, scenario):
    entra(client, 'admin@a.it')
    assert client.get('/admin/uso-ia').status_code in (302, 403)


def test_aperta_ad_admin_single_e_isolata(app, client, scenario):
    from models import execute
    with app.app_context():
        execute("DELETE FROM strutture WHERE id = ?", (scenario['b'],))
    entra(client, 'admin@a.it')
    r = client.get('/admin/uso-ia')
    assert r.status_code == 200 and righe(r) == 2


def test_single_config_non_mostra_altre_strutture(app, client, scenario):
    app.config['APP_CONFIG']['single_struttura'] = True
    entra(client, 'admin@a.it')
    r = client.get(f"/admin/uso-ia?struttura_id={scenario['b']}")
    assert r.status_code == 200 and righe(r) == 2
    assert b'Clinica B' not in r.data


def test_paginazione_50(app, client, scenario):
    with app.app_context():
        for i in range(57):
            _uso(scenario['a'], f'2026-09-01 10:{i % 60:02d}:00', 1, 1, 1)
    entra(client, 'super@x.it')   # 60 righe in tutto
    assert righe(client.get('/admin/uso-ia')) == 50
    assert righe(client.get('/admin/uso-ia?pagina=2')) == 10


def test_partial_htmx(client, scenario):
    entra(client, 'super@x.it')
    r = client.get('/admin/uso-ia?partial=1')
    assert b'<html' not in r.data and righe(r) == 3
