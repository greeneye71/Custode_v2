"""Provider IA principale e interruttore `strutture.ia_principale_consentita`.

"Principale" e' l'IA pagata dal deployment: la chiave (o, per i provider
locali, il server) arriva dalla configurazione di sistema e non dalla
struttura. L'interruttore lo spegne per una struttura: senza chiave propria
quella struttura non analizza documenti, ne' da import ne' da email. Lo
scrive solo il superadmin, da una colonna di `strutture`, mai da
`strutture_config` che l'admin di struttura puo' modificare.
"""
import io

import pytest
from werkzeug.security import generate_password_hash

from ai_chiavi import risolvi_con_origine, usa_principale

MESSAGGIO = 'IA non configurata per questa struttura'


# ---------------------------------------------------------------------------
# Risoluzione con origine e "principale"
# ---------------------------------------------------------------------------

def test_risolvi_con_origine_dice_da_dove_arriva_il_valore():
    g = {'default_ai_provider': 'gemini', 'anthropic_api_key': 'sk-old'}
    assert risolvi_con_origine('ai_provider', 'openai', g) == ('openai', 'struttura')
    assert risolvi_con_origine('ai_provider', '', g) == ('gemini', 'globale')
    assert risolvi_con_origine('anthropic_api_key', None, g) == ('sk-old', 'legacy')
    assert risolvi_con_origine('gemini_api_key', None, g) == ('', 'default')
    assert risolvi_con_origine('gemini_api_key', None, g, 'x') == ('x', 'default')


def test_usa_principale_segue_la_chiave():
    g = {'default_ai_provider': 'anthropic', 'default_anthropic_api_key': 'sk-sys'}
    assert usa_principale({}, g) is True
    assert usa_principale({'ai_provider': 'anthropic', 'anthropic_api_key': 'sk-str'}, g) is False
    # provider della struttura, chiave globale -> principale
    assert usa_principale({'ai_provider': 'gemini'}, {**g, 'default_gemini_api_key': 'g-sys'}) is True
    # provider globale, chiave della struttura -> non principale
    assert usa_principale({'anthropic_api_key': 'sk-str'}, g) is False
    # chiave legacy
    assert usa_principale({}, {'ai_provider': 'anthropic', 'anthropic_api_key': 'sk-old'}) is True


def test_usa_principale_locale_segue_base_url():
    g = {'default_ai_provider': 'ollama', 'default_ai_local_base_url': 'http://10.0.0.5:11434'}
    assert usa_principale({}, g) is True
    assert usa_principale({'ai_local_base_url': 'http://10.0.0.9:11434'}, g) is False


# ---------------------------------------------------------------------------
# Fixture: due strutture, una con chiave propria
# ---------------------------------------------------------------------------

@pytest.fixture
def dati(app):
    from models import execute
    hash_pw = generate_password_hash('Passw0rd!')
    with app.app_context():
        s = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica A','A',1)").lastrowid
        s2 = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica B','B',1)").lastrowid
        d = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div A','DA',?)",
                    (s,)).lastrowid
        execute("INSERT INTO strutture_config (struttura_id, chiave, valore) "
                "VALUES (?, 'anthropic_api_key', 'sk-propria')", (s2,))
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('super@x.it',?,'S','S','superadmin',0)", (hash_pw,))
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
                "VALUES ('admin@a.it',?,'A','A','admin',?,0)", (hash_pw, s))
    cfg = app.config['APP_CONFIG']
    cfg['default_ai_provider'] = 'anthropic'
    cfg['default_anthropic_api_key'] = 'sk-sistema'
    return {'s': s, 's2': s2, 'd': d}


def _spegni(app, sid):
    from models import execute
    with app.app_context():
        execute("UPDATE strutture SET ia_principale_consentita = 0 WHERE id = ?", (sid,))


def _colonna(app, sid):
    from models import query_one
    with app.app_context():
        return query_one("SELECT ia_principale_consentita AS v FROM strutture WHERE id = ?",
                         (sid,))['v']


def entra(client, email):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


# ---------------------------------------------------------------------------
# Colonna e configurazione risolta
# ---------------------------------------------------------------------------

def test_la_colonna_esiste_e_vale_1(app, dati):
    assert _colonna(app, dati['s']) == 1


def test_cfg_ia_porta_principale_e_interruttore(app, dati):
    from ai_service import get_ai_config
    _spegni(app, dati['s'])
    with app.app_context():
        cfg = get_ai_config(struttura_id=dati['s'], config=app.config['APP_CONFIG'])
        cfg2 = get_ai_config(struttura_id=dati['s2'], config=app.config['APP_CONFIG'])
        cfg_glob = get_ai_config(config=app.config['APP_CONFIG'])
    assert (cfg['usa_principale'], cfg['principale_consentita']) == (True, False)
    assert (cfg2['usa_principale'], cfg2['principale_consentita']) == (False, True)
    assert cfg2['api_key'] == 'sk-propria'
    # senza struttura l'interruttore non c'e': sempre consentita
    assert (cfg_glob['usa_principale'], cfg_glob['principale_consentita']) == (True, True)


def test_get_ai_config_risolve_sul_config_passato(app, dati):
    """F30: la risoluzione usa la `config` ricevuta, non APP_CONFIG."""
    from ai_service import get_ai_config
    altra = {'default_ai_provider': 'gemini', 'default_gemini_api_key': 'g-altra'}
    with app.app_context():
        cfg = get_ai_config(struttura_id=dati['s'], config=altra)
    assert cfg['provider'] == 'gemini' and cfg['gemini_api_key'] == 'g-altra'


# ---------------------------------------------------------------------------
# check_ai_configured
# ---------------------------------------------------------------------------

def test_interruttore_acceso_passa(app, dati):
    from ai_service import check_ai_configured
    with app.app_context():
        assert check_ai_configured(app.config['APP_CONFIG'], dati['s']) == (True, None)


def test_interruttore_spento_blocca(app, dati):
    from ai_service import check_ai_configured
    _spegni(app, dati['s'])
    with app.app_context():
        ok, msg = check_ai_configured(app.config['APP_CONFIG'], dati['s'])
    assert ok is False and msg == MESSAGGIO


def test_interruttore_spento_blocca_anche_senza_chiave(app, dati):
    """Il controllo dell'interruttore viene prima degli altri."""
    from ai_service import check_ai_configured
    app.config['APP_CONFIG']['default_anthropic_api_key'] = ''
    app.config['APP_CONFIG'].pop('anthropic_api_key', None)
    _spegni(app, dati['s'])
    with app.app_context():
        assert check_ai_configured(app.config['APP_CONFIG'], dati['s']) == (False, MESSAGGIO)


def test_interruttore_spento_con_chiave_propria_passa(app, dati):
    from ai_service import check_ai_configured
    _spegni(app, dati['s2'])
    with app.app_context():
        assert check_ai_configured(app.config['APP_CONFIG'], dati['s2'])[0] is True


def _gemini_senza_modelli(app):
    """Installazione Gemini senza modelli scelti: DEFAULT_AI darebbe claude-*."""
    cfg = app.config['APP_CONFIG']
    cfg['default_ai_provider'] = 'gemini'
    cfg['default_gemini_api_key'] = 'g-sistema'
    for k in ('default_ai_import_model', 'default_ai_email_model',
              'ai_import_model', 'ai_email_model'):
        cfg.pop(k, None)
    return cfg


@pytest.mark.parametrize('uso', ['import', 'email'])
def test_modello_di_default_claude_con_gemini_non_configurato(app, dati, uso):
    from ai_service import check_ai_configured, get_ai_config
    cfg = _gemini_senza_modelli(app)
    with app.app_context():
        cfg_ia = get_ai_config(struttura_id=dati['s'], config=cfg)
    ok, msg = check_ai_configured(cfg_ia=cfg_ia, uso=uso)
    assert ok is False
    assert 'modello non configurato per gemini' in msg.lower()


def test_modello_della_famiglia_giusta_passa(app, dati):
    from ai_service import check_ai_configured, get_ai_config
    cfg = _gemini_senza_modelli(app)
    cfg['default_ai_import_model'] = 'gemini-2.5-pro'
    with app.app_context():
        cfg_ia = get_ai_config(struttura_id=dati['s'], config=cfg)
    # Round 2 (R1): l'import classifica con model_email, che e' ancora il
    # default claude-*: rifiutati sia l'import sia l'email.
    ok, msg = check_ai_configured(cfg_ia=cfg_ia, uso='import')
    assert ok is False and 'claude-haiku-5-5' in msg
    assert check_ai_configured(cfg_ia=cfg_ia, uso='email')[0] is False
    cfg['default_ai_email_model'] = 'gemini-2.5-flash'
    with app.app_context():
        cfg_ia = get_ai_config(struttura_id=dati['s'], config=cfg)
    assert check_ai_configured(cfg_ia=cfg_ia, uso='import') == (True, None)
    assert check_ai_configured(cfg_ia=cfg_ia, uso='email') == (True, None)


def test_import_gemini_con_solo_modello_import_rifiutato(client, app, dati, monkeypatch):
    """R1: con il solo modello di import scelto la classificazione andrebbe a
    Gemini con claude-haiku: rifiuto leggibile, nessuna chiamata al provider."""
    import ai_service
    import import_bp
    partiti, chiamate = [], []
    monkeypatch.setattr(import_bp, '_run_import_async', lambda *a, **k: partiti.append(a))
    monkeypatch.setattr(ai_service, '_chiama_ia', lambda *a, **k: chiamate.append(a))
    cfg = _gemini_senza_modelli(app)
    cfg['default_ai_import_model'] = 'gemini-2.5-pro'
    entra(client, 'admin@a.it')
    r = client.post('/import/analizza', data={
        'file': (io.BytesIO(b'colonna1,colonna2\nabc,def\n'), 'test.csv'),
        'divisione_id': str(dati['d']),
    }, content_type='multipart/form-data', follow_redirects=True)
    assert 'modello non configurato per gemini' in r.get_data(as_text=True).lower()
    assert partiti == [] and chiamate == []


def test_import_rifiutato_con_modello_di_altro_provider(client, app, dati, monkeypatch):
    import import_bp
    partiti = []
    monkeypatch.setattr(import_bp, '_run_import_async', lambda *a, **k: partiti.append(a))
    _gemini_senza_modelli(app)
    entra(client, 'admin@a.it')
    r = client.post('/import/analizza', data={
        'file': (io.BytesIO(b'colonna1,colonna2\nabc,def\n'), 'test.csv'),
        'divisione_id': str(dati['d']),
    }, content_type='multipart/form-data', follow_redirects=True)
    assert 'modello non configurato per gemini' in r.get_data(as_text=True).lower()
    assert partiti == []


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def test_import_rifiutato_con_interruttore_spento(client, app, dati, monkeypatch):
    import import_bp
    from models import query_one
    partiti = []
    monkeypatch.setattr(import_bp, '_run_import_async', lambda *a, **k: partiti.append(a))
    _spegni(app, dati['s'])
    entra(client, 'admin@a.it')
    r = client.post('/import/analizza', data={
        'file': (io.BytesIO(b'colonna1,colonna2\nabc,def\n'), 'test.csv'),
        'divisione_id': str(dati['d']),
    }, content_type='multipart/form-data', follow_redirects=True)
    assert MESSAGGIO in r.get_data(as_text=True)
    assert partiti == []
    with app.app_context():
        assert query_one("SELECT COUNT(*) AS n FROM import_history")['n'] == 0


def test_thread_ricontrolla_l_interruttore(app, dati, monkeypatch, tmp_path):
    """Spento mentre l'analisi era in coda: il thread non chiama l'IA."""
    import ai_service
    import import_bp
    from ai_service import get_ai_config
    from models import execute, query_one
    chiamate = []
    monkeypatch.setattr(ai_service, 'classify_document_type',
                        lambda *a, **k: chiamate.append(a) or 'inventario')
    with app.app_context():
        cfg = get_ai_config(struttura_id=dati['s'], config=app.config['APP_CONFIG'])
        iid = execute("INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
                      "struttura_id, stato) VALUES ('inventario','t.csv','t.csv',?,?,'processing')",
                      (dati['d'], dati['s'])).lastrowid
    _spegni(app, dati['s'])
    f = tmp_path / 't.csv'
    f.write_text('colonna1,colonna2\nabc,def\n')
    import_bp._run_import_async(app, iid, str(f), 'csv', 't.csv', 't.csv', dati['d'],
                                cfg, 'ts', 1, '127.0.0.1', str(tmp_path), dati['s'])
    with app.app_context():
        rec = query_one("SELECT stato, errori_dettaglio FROM import_history WHERE id=?", (iid,))
    assert (rec['stato'], rec['errori_dettaglio']) == ('failed', MESSAGGIO)
    assert chiamate == []


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------

class _ImapFinto:
    def __init__(self, *a, **k):
        pass

    def login(self, *a):
        return 'OK', []

    def select(self, *a):
        return 'OK', []

    def search(self, *a):
        return 'OK', [b'1']

    def fetch(self, msg_id, parti):
        # Mittente sconosciuto con struttura unica: il messaggio resta sul
        # vecchio flusso (_process_email), che e' quello sotto test qui.
        return 'OK', [(b'1 (BODY[] {1})',
                       b'From: ignoto@altrove.it\r\nSubject: verbale\r\n\r\ntesto\r\n')]

    def store(self, *a):
        return 'OK', []

    def close(self):
        pass

    def logout(self):
        pass


@pytest.fixture
def email_attiva(app, dati, monkeypatch):
    """Una sola struttura attiva (requisito dell'IMAP globale) e IMAP finto;
    _process_email sostituito da un registro: e' li' che si chiama l'IA."""
    import email_monitor
    from models import execute
    with app.app_context():
        execute("UPDATE strutture SET attiva = 0 WHERE id = ?", (dati['s2'],))
    cfg = app.config['APP_CONFIG']
    cfg.update({'imap_enabled': True, 'imap_account': 'verbali@x.it',
                'imap_server': 'imap.x.it', 'imap_password': 'p'})
    monkeypatch.setattr(email_monitor.imaplib, 'IMAP4_SSL', _ImapFinto)
    chiamate_ia = []
    monkeypatch.setattr(email_monitor, '_process_email',
                        lambda *a, **k: chiamate_ia.append(a))
    return chiamate_ia


def test_email_rispetta_interruttore(app, dati, email_attiva):
    import email_monitor
    _spegni(app, dati['s'])
    email_monitor.check_all_emails(app)
    assert email_attiva == []


def test_email_funziona_con_gemini(app, dati, email_attiva):
    """Provider gemini con sola chiave Gemini: prima veniva saltato perche'
    mancava la chiave Anthropic."""
    import email_monitor
    cfg = app.config['APP_CONFIG']
    cfg['default_ai_provider'] = 'gemini'
    cfg['default_anthropic_api_key'] = ''
    cfg.pop('anthropic_api_key', None)
    cfg['default_gemini_api_key'] = 'g-sistema'
    cfg['default_ai_email_model'] = 'gemini-2.5-flash'
    email_monitor.check_all_emails(app)
    assert email_attiva != []


def test_email_saltata_con_modello_claude_e_gemini(app, dati, email_attiva):
    """Revisione 2.9.1 (F2): senza modello email scelto il default e'
    claude-*, che Gemini non conosce: la casella non si analizza."""
    import email_monitor
    _gemini_senza_modelli(app)
    email_monitor.check_all_emails(app)
    assert email_attiva == []


# ---------------------------------------------------------------------------
# Chi puo' cambiare l'interruttore
# ---------------------------------------------------------------------------

def test_admin_struttura_non_cambia_interruttore(client, app, dati):
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{dati['s']}/config",
                data={'ia_principale_consentita': '0'}, follow_redirects=True)
    assert _colonna(app, dati['s']) == 1
    r = client.post(f"/strutture/{dati['s']}/modifica",
                    data={'nome': 'Clinica A', 'attiva': 'on'})
    assert r.status_code in (302, 403) and _colonna(app, dati['s']) == 1
    with app.app_context():
        from models import query_one
        assert query_one("SELECT COUNT(*) AS n FROM strutture_config "
                         "WHERE chiave = 'ia_principale_consentita'")['n'] == 0


def _ultima_attivita(app):
    from models import query_one
    with app.app_context():
        return query_one("SELECT azione, entita, dettagli FROM log_attivita "
                         "ORDER BY id DESC LIMIT 1")


def test_superadmin_spegne_e_riaccende_interruttore(client, app, dati):
    entra(client, 'super@x.it')
    # checkbox non spuntata: il campo non arriva
    client.post(f"/strutture/{dati['s']}/modifica",
                data={'nome': 'Clinica A', 'attiva': 'on'})
    assert _colonna(app, dati['s']) == 0
    ultima = _ultima_attivita(app)
    assert ultima['azione'] == 'modifica' and ultima['entita'] == 'struttura'
    assert 'IA principale: non consentita' in ultima['dettagli']

    client.post(f"/strutture/{dati['s']}/modifica",
                data={'nome': 'Clinica A', 'attiva': 'on', 'ia_principale_consentita': 'on'})
    assert _colonna(app, dati['s']) == 1
    assert 'IA principale: consentita' in _ultima_attivita(app)['dettagli']


def test_modifica_senza_cambio_non_cita_l_interruttore(client, app, dati):
    entra(client, 'super@x.it')
    client.post(f"/strutture/{dati['s']}/modifica",
                data={'nome': 'Clinica A', 'attiva': 'on', 'ia_principale_consentita': 'on'})
    assert _colonna(app, dati['s']) == 1
    assert 'IA principale' not in _ultima_attivita(app)['dettagli']


def test_il_form_mostra_la_checkbox_solo_in_modifica(client, app, dati):
    entra(client, 'super@x.it')
    modifica = client.get(f"/strutture/{dati['s']}/modifica").get_data(as_text=True)
    assert 'name="ia_principale_consentita"' in modifica
    assert "Consenti l'uso del provider IA principale" in modifica
    nuova = client.get('/strutture/nuova').get_data(as_text=True)
    assert 'name="ia_principale_consentita"' not in nuova


def test_nuova_ignora_il_campo(client, app, dati):
    from models import query_one
    entra(client, 'super@x.it')
    client.post('/strutture/nuova', data={'nome': 'Clinica N'})
    with app.app_context():
        assert query_one("SELECT ia_principale_consentita AS v FROM strutture "
                         "WHERE nome = 'Clinica N'")['v'] == 1
