"""Fixture condivise: applicazione Flask su un database temporaneo.

Ogni test riceve un database vuoto e una cartella uploads propri, così i test
non si influenzano fra loro e non toccano i dati reali dello sviluppatore.
"""
import copy
import os
import sqlite3
import sys

import pytest

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RADICE)

import app as _modulo_app  # noqa: E402

# La fixture `app` sostituisce check_version_update con un no-op: l'originale si
# conserva qui, a livello di modulo, cosi' un test puo' provarla anche da solo.
if getattr(_modulo_app, '_check_version_update_originale', None) is None:
    _modulo_app._check_version_update_originale = _modulo_app.check_version_update


@pytest.fixture(autouse=True)
def _senza_token_telegram(monkeypatch):
    """Nessun bot Telegram reale durante i test.

    Se sulla macchina dello sviluppatore c'e' MEDINVENTORY_TELEGRAM_TOKEN, un
    test che avvia lo scheduler farebbe partire il bot vero contro Telegram.
    """
    monkeypatch.delenv('MEDINVENTORY_TELEGRAM_TOKEN', raising=False)


@pytest.fixture
def app(tmp_path):
    os.makedirs(tmp_path / 'data', exist_ok=True)
    os.makedirs(tmp_path / 'uploads', exist_ok=True)

    import app as modulo_app

    # load_config() viene sostituita qui sotto e la sostituzione resta sul
    # modulo: senza conservare l'originale, ogni test riceverebbe il dizionario
    # di configurazione del test precedente e ne erediterebbe le modifiche (un
    # test che scrive ai_local_url_allowlist faceva fallire un test successivo).
    # Si riparte sempre dalla configurazione su disco, copiata in profondita'.
    originale = getattr(modulo_app, '_load_config_originale', None)
    if originale is None:
        originale = modulo_app.load_config
        modulo_app._load_config_originale = originale

    config = copy.deepcopy(originale())
    config['database_path'] = str(tmp_path / 'data' / 'test.sqlite')
    config['uploads_path'] = str(tmp_path / 'uploads')
    config['single_struttura'] = False

    # create_app() rilegge la configurazione da disco e aggiorna config.json
    # quando la versione cambia: entrambe le cose vanno neutralizzate nei test.
    modulo_app.load_config = lambda: config
    modulo_app.check_version_update = lambda _config: None

    applicazione = modulo_app.create_app()
    applicazione.config['DATABASE_PATH'] = str(tmp_path / 'data' / 'test.sqlite')
    applicazione.config['UPLOADS_PATH'] = str(tmp_path / 'uploads')
    # Senza questo, BACKUPS_PATH resterebbe quello calcolato da create_app()
    # sulla cartella reale del progetto (backups/, relativa a app.py): un test
    # che esporta o fa un backup scriverebbe dentro l'installazione vera dello
    # sviluppatore invece che in una cartella temporanea.
    applicazione.config['BACKUPS_PATH'] = str(tmp_path / 'backups')
    applicazione.config['WTF_CSRF_ENABLED'] = False
    return applicazione


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def pdf_verifiche_sintetico(tmp_path):
    """PDF di tre pagine generato al volo, una verifica di sicurezza per pagina.

    Sintetico per costruzione: nessun documento reale finisce nei test. I font
    standard di fpdf2 coprono solo latin-1, quindi le caselle del modulo sono
    scritte "[x]" e "[ ]" invece dei simboli di spunta e di casella vuota.
    """
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_font('Helvetica', size=11)
    for n in range(1, 4):
        pdf.add_page()
        for riga in (
            'VERIFICA DI SICUREZZA ELETTRICA CEI EN 62353',
            f'Cod: INV-000{n}',
            f'Fabbricante: ACME Medical  Modello: Pulsar {n}  Sn: SN-TEST-{n}',
            '[x] Esame a vista',
            '[ ] Non conforme',
        ):
            pdf.cell(0, 8, riga, new_x='LMARGIN', new_y='NEXT')
    percorso = tmp_path / 'verifiche_sintetiche.pdf'
    pdf.output(str(percorso))
    return str(percorso)


@pytest.fixture
def conn(app):
    """Connessione grezza al database di prova.

    Passa dalla fixture 'app' perche' e' create_app() ad applicare lo schema,
    ma poi lavora in sqlite3 puro: i moduli di manutenzione_lib/ non conoscono
    Flask, e i test devono esercitarli come li esercita manutenzione.py.
    """
    c = sqlite3.connect(app.config['DATABASE_PATH'])
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys = ON')
    yield c
    c.close()


@pytest.fixture
def scenario_base(conn):
    """Struttura 'Alfa' con una divisione: punto di partenza degli scenari.

    Condivisa dai test che costruiscono dati su una struttura (allegati,
    stato del sistema): ciascuno aggiunge le righe che gli servono.
    Ritorna {'struttura_id': ..., 'divisione_id': ...}.
    """
    sid = conn.execute("INSERT INTO strutture (nome, codice) VALUES ('Alfa', 'alfa')").lastrowid
    did = conn.execute(
        "INSERT INTO divisioni (nome, codice, struttura_id) VALUES ('Reparto', 'REP', ?)",
        (sid,)).lastrowid
    conn.commit()
    return {'struttura_id': sid, 'divisione_id': did}
