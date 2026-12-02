"""Catalogo modelli: elenco salvato nella configurazione di sistema, "Aggiorna
elenco" senza reinserire la chiave, filtri dei fetcher e pagine di
configurazione che mostrano il menu gia' al caricamento.

Il catalogo e' configurazione di sistema: lo scrive solo la rotta globale e
solo per i provider cloud. Il refresh lato struttura restituisce l'elenco
fresco ma non lo salva mai.
"""
import copy
import datetime

import pytest
from werkzeug.security import generate_password_hash

import app as modulo_app
import strutture_bp


# ---------------------------------------------------------------------------
# Scenario
# ---------------------------------------------------------------------------

def _utente(email, ruolo, struttura):
    from models import execute
    execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES (?,?,'N','C',?,?,0)",
            (email, generate_password_hash('Passw0rd!'), ruolo, struttura))


@pytest.fixture
def scenario(app, monkeypatch):
    """Due strutture, un superadmin e l'admin della prima. save_config() non
    tocca il config.local.json reale: registra le chiamate e basta (la
    configurazione in memoria e' gia' quella modificata dalla rotta)."""
    from models import execute
    salvataggi = []
    monkeypatch.setattr(modulo_app, 'save_config',
                        lambda config: salvataggi.append(dict(config)))
    config = app.config['APP_CONFIG']
    for chiave in ('catalogo_modelli_anthropic', 'catalogo_modelli_gemini',
                   'catalogo_modelli_openai'):
        config.pop(chiave, None)
    with app.app_context():
        a = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica A','A',1)").lastrowid
        b = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica B','B',1)").lastrowid
        _utente('super@x.it', 'superadmin', None)
        _utente('admin@a.it', 'admin', a)
    return {'a': a, 'b': b, 'salvataggi': salvataggi, 'config': config}


def entra(client, email):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


# ---------------------------------------------------------------------------
# Refresh globale (superadmin)
# ---------------------------------------------------------------------------

def test_refresh_superadmin_salva_e_rilegge(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash', 'gemini-2.5-pro'], True))
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    scenario['config']['default_ai_provider'] = 'gemini'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.status_code == 200
    assert r.json['salvato'] is True
    assert r.json['aggiornato_il'] == datetime.date.today().isoformat()
    assert modulo_app.load_config()['catalogo_modelli_gemini']['modelli'] == \
        ['gemini-2.5-flash', 'gemini-2.5-pro']
    assert len(scenario['salvataggi']) == 1
    # menu riempito al caricamento, senza premere niente
    pagina = client.get('/admin/configurazione').get_data(as_text=True)
    assert 'value="gemini-2.5-pro"' in pagina
    assert 'Aggiornato il' in pagina


def test_refresh_superadmin_registra_l_attivita(app, client, scenario, monkeypatch):
    from models import query_one
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models', lambda k: (['gpt-4.1'], True))
    scenario['config']['default_openai_api_key'] = 'o-sys'
    entra(client, 'super@x.it')
    client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'openai'})
    with app.app_context():
        riga = query_one("SELECT * FROM log_attivita WHERE azione = 'aggiorna_catalogo_modelli'")
    assert riga is not None
    assert riga['dettagli'] == 'openai'
    assert riga['struttura_id'] is None


def test_refresh_usa_chiave_salvata_con_campo_vuoto(client, scenario, monkeypatch):
    passate = []

    def finto(chiave):
        passate.append(chiave)
        return ['gemini-2.5-flash'], True

    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models', finto)
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli',
                    data={'provider': 'gemini', 'api_key': ''})
    assert r.status_code == 200
    assert passate == ['g-sys']
    # la chiave non torna mai indietro nella risposta
    assert b'g-sys' not in r.data


def test_refresh_con_chiave_nel_campo_non_la_salva(client, scenario, monkeypatch):
    passate = []

    def finto(chiave):
        passate.append(chiave)
        return ['gemini-2.5-flash'], True

    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models', finto)
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    client.post('/admin/configurazione/aggiorna-modelli',
                data={'provider': 'gemini', 'api_key': 'g-nuova'})
    assert passate == ['g-nuova']
    assert scenario['config']['default_gemini_api_key'] == 'g-sys'


def test_refresh_senza_chiave_rifiutato(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: pytest.fail('il fetcher non va chiamato senza chiave'))
    scenario['config'].pop('default_gemini_api_key', None)
    scenario['config'].pop('gemini_api_key', None)
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.json['ok'] is False
    assert r.json['salvato'] is False
    assert 'catalogo_modelli_gemini' not in scenario['config']


def test_refresh_con_elenco_di_riserva_non_salva(client, scenario, monkeypatch):
    """F23: se l'API non ha risposto il fetcher restituisce l'elenco di
    riserva; non diventa mai il catalogo."""
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models', lambda k: (['gpt-4o'], False))
    scenario['config']['default_openai_api_key'] = 'o-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'openai'})
    assert r.json['salvato'] is False
    assert r.json['modelli'] == [{'id': 'gpt-4o', 'capacita': 'legge PDF'}]
    assert 'catalogo_modelli_openai' not in scenario['config']
    assert scenario['salvataggi'] == []


def test_refresh_locale_non_salvato(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_local_models',
                        lambda url, allowlist=None: ['llama3.2'])
    scenario['config']['default_ai_local_base_url'] = 'http://localhost:11434'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'ollama'})
    assert r.json['salvato'] is False
    assert r.json['modelli'] == [{'id': 'llama3.2', 'capacita': 'solo testo'}]
    assert not [k for k in scenario['config'] if k.startswith('catalogo_modelli_')]
    assert scenario['salvataggi'] == []


def test_badge_capacita_in_risposta(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models',
                        lambda k: (['gpt-5-mini', 'gpt-3.5-turbo', 'o3'], True))
    scenario['config']['default_openai_api_key'] = 'o-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'openai'})
    assert {'id': 'gpt-5-mini', 'capacita': 'legge PDF'} in r.json['modelli']
    assert {'id': 'gpt-3.5-turbo', 'capacita': 'solo testo'} in r.json['modelli']
    assert {'id': 'o3', 'capacita': 'non verificato'} in r.json['modelli']


def test_refresh_globale_negato_all_admin_di_struttura(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash'], True))
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'admin@a.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.status_code == 302
    assert 'catalogo_modelli_gemini' not in scenario['config']


# ---------------------------------------------------------------------------
# Refresh di struttura: mai salvato
# ---------------------------------------------------------------------------

def test_refresh_struttura_non_scrive_catalogo(client, scenario, monkeypatch):
    scenario['config']['catalogo_modelli_gemini'] = {
        'modelli': ['gemini-vecchio'], 'aggiornato_il': '2026-01-01'}
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    passate = []

    def finto(chiave):
        passate.append(chiave)
        return ['gemini-2.5-flash', 'gemini-2.5-pro'], True

    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models', finto)
    prima = dict(scenario['config']['catalogo_modelli_gemini'])
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/aggiorna-modelli",
                    data={'provider': 'gemini'})
    assert r.status_code == 200
    assert r.json['salvato'] is False and r.json['modelli']
    assert [m['id'] for m in r.json['modelli']] == ['gemini-2.5-flash', 'gemini-2.5-pro']
    assert scenario['config']['catalogo_modelli_gemini'] == prima
    assert scenario['salvataggi'] == []
    # chiave ereditata dalla configurazione di sistema, mai restituita
    assert passate == ['g-sys']
    assert b'g-sys' not in r.data


def test_refresh_struttura_usa_la_chiave_della_struttura(app, client, scenario, monkeypatch):
    from models import set_struttura_config
    with app.app_context():
        set_struttura_config(scenario['a'], 'openai_api_key', 'o-struttura')
    scenario['config']['default_openai_api_key'] = 'o-sys'
    passate = []

    def finto(chiave):
        passate.append(chiave)
        return ['gpt-4.1'], True

    monkeypatch.setattr(strutture_bp, '_fetch_openai_models', finto)
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{scenario['a']}/config/aggiorna-modelli",
                data={'provider': 'openai'})
    assert passate == ['o-struttura']


def test_refresh_struttura_altra_struttura_negato(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: pytest.fail('non deve partire nessuna chiamata'))
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['b']}/config/aggiorna-modelli",
                    data={'provider': 'gemini'})
    assert r.status_code == 403


def test_refresh_struttura_negato_a_utente(app, client, scenario, monkeypatch):
    with app.app_context():
        _utente('utente@a.it', 'utente', scenario['a'])
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: pytest.fail('non deve partire nessuna chiamata'))
    entra(client, 'utente@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/aggiorna-modelli",
                    data={'provider': 'gemini'})
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# Fetcher: solo modelli di chat, chiave mai nell'URL
# ---------------------------------------------------------------------------

class _Risposta:
    def __init__(self, dati):
        self._dati = dati

    def raise_for_status(self):
        pass

    def json(self):
        return self._dati


class _ClientFinto:
    chiamate = []
    dati = {}

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, headers=None, params=None):
        _ClientFinto.chiamate.append({'url': url, 'headers': headers or {},
                                      'params': params or {}})
        return _Risposta(_ClientFinto.dati)


@pytest.fixture
def client_finto(monkeypatch):
    _ClientFinto.chiamate = []
    _ClientFinto.dati = {}
    monkeypatch.setattr(strutture_bp.httpx, 'Client', _ClientFinto)
    return _ClientFinto


def test_fetcher_filtrano_non_chat_openai(client_finto):
    ids = ['text-embedding-3-small', 'tts-1', 'dall-e-3', 'whisper-1', 'gpt-4.1',
           'gpt-4o-mini-tts', 'gpt-4o-transcribe', 'gpt-4o-audio-preview',
           'gpt-image-1', 'gpt-4o-realtime-preview', 'gpt-4o-search-preview',
           'omni-moderation-latest', 'o3-mini', 'o1', 'babbage-002']
    client_finto.dati = {'data': [{'id': i} for i in ids]}
    assert strutture_bp._fetch_openai_models('k') == (['gpt-4.1', 'o3-mini', 'o1'], True)


def test_fetcher_filtrano_non_chat_gemini(client_finto):
    def modello(nome, metodi=('generateContent',)):
        return {'name': f'models/{nome}', 'supportedGenerationMethods': list(metodi)}
    client_finto.dati = {'models': [
        modello('embedding-001', ('embedContent',)),
        modello('gemini-embedding-exp'),
        modello('imagen-3.0-generate-002'),
        modello('aqa'),
        modello('gemini-2.5-flash-preview-tts'),
        modello('gemini-2.5-flash-image'),
        modello('gemini-2.0-flash-preview-image-generation'),
        modello('gemini-2.5-flash'),
        modello('gemini-2.5-pro'),
    ]}
    assert strutture_bp._fetch_gemini_models('AIza-segreta') == \
        (['gemini-2.5-flash', 'gemini-2.5-pro'], True)
    chiamata = client_finto.chiamate[0]
    assert chiamata['headers'].get('x-goog-api-key') == 'AIza-segreta'
    assert 'AIza-segreta' not in chiamata['url']
    assert 'key' not in chiamata['params']


def test_fetcher_anthropic_da_api(client_finto):
    client_finto.dati = {'data': [{'id': 'claude-sonnet-5-5'}, {'id': 'claude-haiku-5-5'}]}
    assert strutture_bp._fetch_anthropic_models('k') == \
        (['claude-sonnet-5-5', 'claude-haiku-5-5'], True)


def test_fetcher_errore_di_rete_restituisce_riserva(monkeypatch):
    class Guasto(_ClientFinto):
        def get(self, *a, **k):
            raise strutture_bp.httpx.ConnectError('giu')
    monkeypatch.setattr(strutture_bp.httpx, 'Client', Guasto)
    for fetcher in (strutture_bp._fetch_anthropic_models, strutture_bp._fetch_gemini_models,
                    strutture_bp._fetch_openai_models):
        ids, da_api = fetcher('k')
        assert ids and da_api is False


def test_fetcher_risposta_vuota_restituisce_riserva(client_finto):
    client_finto.dati = {'data': [{'id': 'whisper-1'}]}
    ids, da_api = strutture_bp._fetch_openai_models('k')
    assert ids and da_api is False


# ---------------------------------------------------------------------------
# leggi_catalogo
# ---------------------------------------------------------------------------

def test_leggi_catalogo():
    from ai_service import leggi_catalogo
    config = {'catalogo_modelli_gemini': {'modelli': ['gemini-2.5-pro'], 'aggiornato_il': '2026-12-01'},
              'catalogo_modelli_openai': 'rotto'}
    assert leggi_catalogo(config, 'gemini') == {'modelli': ['gemini-2.5-pro'],
                                                'aggiornato_il': '2026-12-01'}
    assert leggi_catalogo(config, 'openai') == {'modelli': [], 'aggiornato_il': None}
    assert leggi_catalogo(config, 'anthropic') == {'modelli': [], 'aggiornato_il': None}
    assert leggi_catalogo(config, 'ollama') == {'modelli': [], 'aggiornato_il': None}


def test_chiavi_catalogo_salvabili():
    for provider in ('anthropic', 'gemini', 'openai'):
        assert f'catalogo_modelli_{provider}' in modulo_app.LOCAL_CONFIG_KEYS


# ---------------------------------------------------------------------------
# Pagine
# ---------------------------------------------------------------------------

def test_aiuto_chiave_configurata(client, scenario):
    scenario['config']['default_anthropic_api_key'] = 'sk-ant-sys'
    entra(client, 'super@x.it')
    testo = client.get('/admin/configurazione').get_data(as_text=True)
    assert 'Già configurata: lascia vuoto per mantenerla' in testo
    assert 'sk-ant-sys' not in testo


def test_aiuto_chiave_assente(client, scenario):
    for k in ('default_anthropic_api_key', 'default_gemini_api_key', 'default_openai_api_key',
              'anthropic_api_key', 'gemini_api_key', 'openai_api_key'):
        scenario['config'].pop(k, None)
    entra(client, 'super@x.it')
    testo = client.get('/admin/configurazione').get_data(as_text=True)
    assert 'Già configurata: lascia vuoto per mantenerla' not in testo


def test_modello_corrente_fuori_catalogo_resta_nel_menu(client, scenario):
    """Ruling T2/T7: le installazioni esistenti hanno modelli che il catalogo
    potrebbe non elencare; il menu non deve perderli."""
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'claude-sonnet-4-6'
    scenario['config']['catalogo_modelli_anthropic'] = {
        'modelli': ['claude-sonnet-5-5'], 'aggiornato_il': '2026-12-01'}
    entra(client, 'super@x.it')
    testo = client.get('/admin/configurazione').get_data(as_text=True)
    assert 'value="claude-sonnet-4-6" selected' in testo
    assert 'value="claude-sonnet-5-5"' in testo


def test_cambio_modello_senza_test(client, scenario):
    scenario['config']['default_ai_provider'] = 'gemini'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione', data={
        'app_name': 'MedInventory', 'organization': 'X',
        'default_ai_provider': 'gemini',
        'default_ai_import_model': 'gemini-2.5-pro',
        'default_ai_email_model': 'gemini-2.5-flash',
    })
    assert r.status_code == 302
    assert modulo_app.load_config()['default_ai_import_model'] == 'gemini-2.5-pro'
    assert modulo_app.load_config()['default_ai_email_model'] == 'gemini-2.5-flash'


def test_config_struttura_menu_dal_catalogo(client, scenario):
    scenario['config']['default_ai_provider'] = 'gemini'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    scenario['config']['catalogo_modelli_gemini'] = {
        'modelli': ['gemini-2.5-flash', 'gemini-2.5-pro'], 'aggiornato_il': '2026-12-01'}
    entra(client, 'admin@a.it')
    testo = client.get(f"/strutture/{scenario['a']}/config").get_data(as_text=True)
    assert 'value="gemini-2.5-pro"' in testo
    assert 'Aggiornato il' in testo


def test_config_struttura_salva_il_modello_senza_test(app, client, scenario, monkeypatch):
    from models import get_struttura_config_all
    for nome in ('_fetch_anthropic_models', '_fetch_gemini_models', '_fetch_openai_models'):
        monkeypatch.setattr(strutture_bp, nome,
                            lambda k: pytest.fail('salvare il modello non e\' un test'))
    scenario['config']['default_ai_provider'] = 'gemini'
    scenario['config']['default_ai_email_model'] = 'gemini-2.5-flash'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini',
        'ai_import_model': 'gemini-2.5-pro', 'ai_email_model': ''})
    assert r.status_code == 302
    with app.app_context():
        cfg = get_struttura_config_all(scenario['a'])
    assert cfg.get('ai_import_model') == 'gemini-2.5-pro'
    assert not cfg.get('ai_email_model')
    # provider uguale a quello ereditato: nessun override che lo congeli
    assert not cfg.get('ai_provider')


def test_salva_modelli_rifiuta_modello_ereditato_di_altra_famiglia(app, client, scenario):
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'claude-sonnet-5-5'
    scenario['config']['default_ai_email_model'] = 'claude-haiku-5-5'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini',
        'ai_import_model': 'gemini-2.5-pro', 'ai_email_model': ''},
        follow_redirects=True)
    assert 'claude-haiku-5-5' in r.get_data(as_text=True)
    assert 'configurazione di sistema' in r.get_data(as_text=True)
    assert _righe_ai(app, scenario['a']) == {}


def test_salva_modelli_modello_ereditato_della_stessa_famiglia_passa(app, client, scenario):
    from models import get_struttura_config_all
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    scenario['config']['default_ai_email_model'] = 'gemini-2.5-flash'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini',
        'ai_import_model': 'gemini-2.5-pro', 'ai_email_model': ''})
    assert r.status_code == 302
    with app.app_context():
        cfg = get_struttura_config_all(scenario['a'])
    assert cfg.get('ai_provider') == 'gemini'
    assert cfg.get('ai_import_model') == 'gemini-2.5-pro'


def test_config_struttura_modello_negato_su_altra_struttura(app, client, scenario):
    from models import get_struttura_config_all
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{scenario['b']}/config", data={
        'azione': 'modelli', 'ai_import_model': 'gemini-2.5-pro'})
    with app.app_context():
        assert not get_struttura_config_all(scenario['b']).get('ai_import_model')


# ---------------------------------------------------------------------------
# Revisione 2.9.1
# ---------------------------------------------------------------------------

@pytest.fixture
def disco_separato(app, scenario, monkeypatch):
    """F1: load_config()/save_config() su un "disco" distinto da APP_CONFIG.
    conftest li fa coincidere, e cosi' nascondeva che le rotte globali
    scrivevano solo su disco e l'app in esecuzione non lo vedeva."""
    disco = copy.deepcopy(app.config['APP_CONFIG'])
    monkeypatch.setattr(modulo_app, 'load_config', lambda: copy.deepcopy(disco))

    def salva(config):
        disco.clear()
        disco.update(copy.deepcopy(config))
    monkeypatch.setattr(modulo_app, 'save_config', salva)
    return disco


def test_catalogo_aggiornato_visibile_subito_alle_strutture(app, client, scenario,
                                                           disco_separato, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash', 'gemini-9-nuovissimo'], True))
    for config in (scenario['config'], disco_separato):
        config['default_ai_provider'] = 'gemini'
        config['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.json['salvato'] is True
    assert app.config['APP_CONFIG']['catalogo_modelli_gemini']['modelli'] == \
        ['gemini-2.5-flash', 'gemini-9-nuovissimo']
    client.get('/logout')
    entra(client, 'admin@a.it')
    testo = client.get(f"/strutture/{scenario['a']}/config").get_data(as_text=True)
    assert 'value="gemini-9-nuovissimo"' in testo


def test_configurazione_globale_ia_visibile_subito(app, client, scenario, disco_separato):
    app.config['APP_CONFIG']['default_ai_email_model'] = 'claude-haiku-5-5'
    disco_separato['default_ai_email_model'] = 'claude-haiku-5-5'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione', data={
        'app_name': 'MedInventory', 'organization': 'X',
        'default_ai_provider': 'openai',
        'default_ai_import_model': 'gpt-4.1',
        'default_ai_email_model': '',
    })
    assert r.status_code == 302
    vivo = app.config['APP_CONFIG']
    assert vivo['default_ai_provider'] == 'openai'
    assert vivo['default_ai_import_model'] == 'gpt-4.1'
    assert 'default_ai_email_model' not in vivo
    assert disco_separato['default_ai_provider'] == 'openai'


# F2: famiglia del modello coerente col provider --------------------------

@pytest.mark.parametrize('provider, modello, atteso', [
    ('anthropic', 'claude-sonnet-5-5', True), ('anthropic', 'gemini-2.5-pro', False),
    ('gemini', 'gemini-2.5-pro', True), ('gemini', 'claude-haiku-5-5', False),
    ('openai', 'gpt-4.1', True), ('openai', 'o3-mini', True), ('openai', 'o1', True),
    ('openai', 'claude-sonnet-5-5', False), ('openai', 'omni-x', False),
    ('ollama', 'claude-sonnet-5-5', True), ('lmstudio', 'qualsiasi', True),
    ('gemini', '', True), ('openai', None, True),
])
def test_modello_compatibile(provider, modello, atteso):
    import ai_chiavi
    assert ai_chiavi.modello_compatibile(provider, modello) is atteso


def test_configurazione_globale_rifiuta_modello_di_altro_provider(app, client, scenario):
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'claude-sonnet-5-5'
    nome_prima = scenario['config'].get('app_name')
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione', data={
        'app_name': 'Cambiato', 'organization': 'X',
        'default_ai_provider': 'gemini',
        'default_ai_import_model': 'claude-sonnet-5-5',
        'default_ai_email_model': '',
    }, follow_redirects=True)
    assert 'non è un modello' in r.get_data(as_text=True)
    assert scenario['salvataggi'] == []
    assert scenario['config']['default_ai_provider'] == 'anthropic'
    assert scenario['config'].get('app_name') == nome_prima


def test_config_struttura_rifiuta_modello_di_altro_provider(app, client, scenario):
    from models import get_struttura_config_all
    scenario['config']['default_ai_provider'] = 'anthropic'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'openai',
        'ai_import_model': 'gemini-2.5-pro', 'ai_email_model': ''},
        follow_redirects=True)
    assert 'non è un modello' in r.get_data(as_text=True)
    with app.app_context():
        cfg = get_struttura_config_all(scenario['a'])
    assert not cfg.get('ai_provider') and not cfg.get('ai_import_model')


def test_config_struttura_opzione_ereditata_solo_col_provider_globale(app, client, scenario):
    from models import set_struttura_config
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'claude-sonnet-5-5'
    with app.app_context():
        set_struttura_config(scenario['a'], 'ai_provider', 'gemini')
    entra(client, 'admin@a.it')
    testo = client.get(f"/strutture/{scenario['a']}/config").get_data(as_text=True)
    assert 'claude-sonnet-5-5 — dalla configurazione di sistema' not in testo
    # il JS sa qual e' il provider di sistema e con quale e' stata caricata la pagina
    assert 'var PROVIDER_SISTEMA = "anthropic"' in testo
    assert 'var PROVIDER_INIZIALE = "gemini"' in testo


def test_configurazione_globale_js_conosce_il_provider_iniziale(client, scenario):
    scenario['config']['default_ai_provider'] = 'gemini'
    entra(client, 'super@x.it')
    testo = client.get('/admin/configurazione').get_data(as_text=True)
    assert 'var PROVIDER_INIZIALE_DEFAULT = "gemini"' in testo


# F3: override uguale al globale = nessuna riga ----------------------------

def _righe_ai(app, sid):
    from models import get_struttura_config_all
    with app.app_context():
        cfg = get_struttura_config_all(sid)
    return {k: v for k, v in cfg.items() if k in ('ai_provider', 'ai_import_model',
                                                   'ai_email_model', 'ai_local_model')}


def test_override_provider_uguale_al_globale_cancellato(app, client, scenario):
    from models import set_struttura_config
    scenario['config']['default_ai_provider'] = 'gemini'
    with app.app_context():
        set_struttura_config(scenario['a'], 'ai_provider', 'openai')
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini'})
    assert 'ai_provider' not in _righe_ai(app, scenario['a'])


def test_override_provider_diverso_salvato(app, client, scenario):
    scenario['config']['default_ai_provider'] = 'gemini'
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'openai'})
    assert _righe_ai(app, scenario['a']).get('ai_provider') == 'openai'


def test_override_modello_uguale_diverso_vuoto(app, client, scenario):
    from models import set_struttura_config
    scenario['config']['default_ai_provider'] = 'gemini'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    scenario['config']['default_ai_email_model'] = 'gemini-2.5-flash'
    with app.app_context():
        set_struttura_config(scenario['a'], 'ai_email_model', 'gemini-2.5-pro')
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini',
        'ai_import_model': 'gemini-2.5-flash',   # uguale al globale: nessuna riga
        'ai_email_model': ''})                    # vuoto: riga cancellata
    assert _righe_ai(app, scenario['a']) == {}
    client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini',
        'ai_import_model': 'gemini-2.5-pro', 'ai_email_model': ''})
    assert _righe_ai(app, scenario['a']) == {'ai_import_model': 'gemini-2.5-pro'}


def test_test_ai_non_congela_il_provider_globale(app, client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash'], True))
    scenario['config']['default_ai_provider'] = 'gemini'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    scenario['config']['default_ai_email_model'] = 'gemini-2.5-flash'
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'gemini', 'ai_import_model': 'gemini-2.5-flash', 'ai_email_model': ''})
    assert r.status_code == 200
    assert _righe_ai(app, scenario['a']) == {}
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'openai', 'ai_import_model': 'gpt-4.1',
        'ai_email_model': 'gpt-4.1-mini'})
    assert r.status_code == 200
    assert _righe_ai(app, scenario['a']) == {'ai_provider': 'openai',
                                             'ai_import_model': 'gpt-4.1',
                                             'ai_email_model': 'gpt-4.1-mini'}


# F4: l'override di modello si puo' togliere dal menu -----------------------

def test_menu_struttura_con_override_offre_il_valore_di_sistema(app, client, scenario):
    from models import set_struttura_config
    scenario['config']['default_ai_provider'] = 'gemini'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    with app.app_context():
        set_struttura_config(scenario['a'], 'ai_import_model', 'gemini-2.5-pro')
    entra(client, 'admin@a.it')
    testo = client.get(f"/strutture/{scenario['a']}/config").get_data(as_text=True)
    inizio = testo.index('id="ai_import_model"')
    menu = testo[inizio:testo.index('</select>', inizio)]
    assert 'value="" data-ereditato="1"' in menu
    assert 'gemini-2.5-flash — dalla configurazione di sistema' in menu
    # l'opzione ereditata c'e' ma non e' selezionata: l'override resta scelto
    i = menu.index('<option value="" data-ereditato')
    assert 'selected' not in menu[i:menu.index('>', i)]
    i = menu.index('<option value="gemini-2.5-pro"')
    assert 'selected' in menu[i:menu.index('>', i)]
    # sceglierla e salvare toglie l'override
    client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'gemini', 'ai_import_model': ''})
    assert 'ai_import_model' not in _righe_ai(app, scenario['a'])


# ---------------------------------------------------------------------------
# Round 2
# ---------------------------------------------------------------------------

def test_test_ai_struttura_rifiuta_modello_di_altro_provider(app, client, scenario, monkeypatch):
    """R2: "Test & Salva" della struttura non salva un modello di un'altra
    famiglia: 400 prima di scrivere qualunque riga."""
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: pytest.fail('il test non deve partire'))
    scenario['config']['default_ai_provider'] = 'anthropic'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'gemini', 'ai_import_model': 'claude-sonnet-5-5',
        'gemini_api_key': 'g-struttura'})
    assert r.status_code == 400
    assert r.json['ok'] is False and 'non è un modello' in r.json['message']
    assert b'g-struttura' not in r.data
    from models import get_struttura_config_all
    with app.app_context():
        assert get_struttura_config_all(scenario['a']) == {}


def test_test_ai_globale_aggiorna_la_config_in_memoria(app, client, scenario,
                                                       disco_separato, monkeypatch):
    """R3: provider, modelli e chiavi salvati da "Test & Salva" globale
    arrivano subito ad APP_CONFIG."""
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-pro'], True))
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/test-ai', json={
        'provider': 'gemini', 'ai_import_model': 'gemini-2.5-pro',
        'ai_email_model': 'gemini-2.5-flash', 'gemini_api_key': 'g-nuova'})
    assert r.json['ok'] is True
    vivo = app.config['APP_CONFIG']
    assert vivo['default_ai_provider'] == 'gemini'
    assert vivo['default_ai_import_model'] == 'gemini-2.5-pro'
    assert vivo['default_ai_email_model'] == 'gemini-2.5-flash'
    assert vivo['default_gemini_api_key'] == 'g-nuova'
    assert b'g-nuova' not in r.data


def test_test_ai_globale_rifiuta_modello_di_altro_provider(app, client, scenario,
                                                           disco_separato, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: pytest.fail('il test non deve partire'))
    prima_disco = copy.deepcopy(disco_separato)
    prima_vivo = copy.deepcopy(app.config['APP_CONFIG'])
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/test-ai', json={
        'provider': 'gemini', 'ai_import_model': 'gemini-2.5-pro',
        'ai_email_model': 'claude-haiku-5-5', 'gemini_api_key': 'g-nuova'})
    assert r.status_code == 400
    assert r.json['ok'] is False and 'non è un modello' in r.json['message']
    assert disco_separato == prima_disco
    assert app.config['APP_CONFIG'] == prima_vivo


def test_pagina_struttura_riceve_solo_provider_e_modelli_di_sistema(app, client, scenario):
    """R4: il contesto della pagina di struttura non porta le chiavi API di
    sistema, nemmeno in una variabile che il template non stampa."""
    from flask import template_rendered
    scenario['config']['default_anthropic_api_key'] = 'sk-ant-sistema'
    contesti = []

    def registra(sender, template, context, **extra):
        if template.name == 'strutture/config.html':
            contesti.append(context)
    template_rendered.connect(registra, app)
    try:
        entra(client, 'admin@a.it')
        client.get(f"/strutture/{scenario['a']}/config")
    finally:
        template_rendered.disconnect(registra, app)
    assert set(contesti[0]['cfg_ai_sistema']) == {'ai_provider', 'ai_import_model',
                                                  'ai_email_model'}


def test_override_uguale_al_solo_default_di_programma_resta(app, client, scenario):
    """R5: senza un valore di sistema impostato, il default di programma non
    e' "il globale": l'override che gli coincide resta scritto."""
    for k in ('default_ai_provider', 'ai_provider',
              'default_ai_import_model', 'ai_import_model'):
        scenario['config'].pop(k, None)
    entra(client, 'admin@a.it')
    client.post(f"/strutture/{scenario['a']}/config", data={
        'azione': 'modelli', 'ai_provider': 'anthropic',
        'ai_import_model': 'claude-sonnet-5-5'})
    assert _righe_ai(app, scenario['a']) == {'ai_provider': 'anthropic',
                                             'ai_import_model': 'claude-sonnet-5-5'}


# Revisione 2.9.2 -------------------------------------------------------------

@pytest.mark.parametrize('provider, fetcher', [
    ('gemini', lambda k: (_ for _ in ()).throw(RuntimeError('rete giu'))),
    ('openai', None),            # chiave assente: ramo "non configurata"
    ('sconosciuto', None),       # provider non valido: 400
])
def test_aggiorna_modelli_errore_senza_da_api(client, scenario, monkeypatch, provider, fetcher):
    for chiave in ('default_openai_api_key', 'openai_api_key'):
        scenario['config'].pop(chiave, None)       # indipendente dal config su disco
    if fetcher:
        monkeypatch.setattr(strutture_bp, '_fetch_gemini_models', fetcher)
        scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': provider})
    assert r.json['ok'] is False
    assert '_da_api' not in r.json


def test_aggiorna_modelli_ok_senza_da_api(client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash'], True))
    scenario['config']['default_gemini_api_key'] = 'g-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'gemini'})
    assert r.json['ok'] is True and '_da_api' not in r.json


def test_i_fetcher_sono_sostituibili_sul_modulo(client, scenario, monkeypatch):
    """La mappa e' esplicita ma risolve il fetcher a ogni chiamata."""
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models',
                        lambda k: (['gpt-4.1'], True))
    scenario['config']['default_openai_api_key'] = 'o-sys'
    entra(client, 'super@x.it')
    r = client.post('/admin/configurazione/aggiorna-modelli', data={'provider': 'openai'})
    assert [m['id'] for m in r.json['modelli']] == ['gpt-4.1']


def test_test_ai_rifiuta_modello_ereditato_di_altra_famiglia(app, client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_openai_models',
                        lambda k: pytest.fail('il test non deve partire'))
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'claude-sonnet-5-5'
    scenario['config']['default_ai_email_model'] = 'claude-haiku-5-5'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'openai', 'openai_api_key': 'o-struttura',
        'ai_import_model': 'gpt-4.1', 'ai_email_model': ''})
    assert r.status_code == 400 and r.json['ok'] is False
    assert 'claude-' in r.json['message'] and 'sistema' in r.json['message']
    assert b'o-struttura' not in r.data
    assert _righe_ai(app, scenario['a']) == {}


def test_test_ai_modello_ereditato_dal_solo_default_di_programma(app, client, scenario):
    """Nessun default_ai_email_model: l'effettivo e' il predefinito del programma."""
    scenario['config'].pop('default_ai_email_model', None)
    scenario['config'].pop('ai_email_model', None)
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'openai', 'ai_import_model': 'gpt-4.1', 'ai_email_model': ''})
    assert r.status_code == 400
    assert 'predefinito del programma' in r.json['message']
    assert _righe_ai(app, scenario['a']) == {}


def test_test_ai_modello_ereditato_della_stessa_famiglia_passa(app, client, scenario, monkeypatch):
    monkeypatch.setattr(strutture_bp, '_fetch_gemini_models',
                        lambda k: (['gemini-2.5-flash'], True))
    scenario['config']['default_ai_provider'] = 'anthropic'
    scenario['config']['default_ai_import_model'] = 'gemini-2.5-flash'
    scenario['config']['default_ai_email_model'] = 'gemini-2.5-flash'
    entra(client, 'admin@a.it')
    r = client.post(f"/strutture/{scenario['a']}/config/test-ai", json={
        'provider': 'gemini', 'gemini_api_key': 'g-struttura',
        'ai_import_model': '', 'ai_email_model': ''})
    assert r.status_code == 200 and r.json['ok'] is True


def test_messaggio_modello_ereditato_incompatibile():
    import ai_chiavi
    testo = ai_chiavi.messaggio_modello_ereditato_incompatibile('openai', 'claude-haiku-5-5')
    assert 'claude-haiku-5-5' in testo and 'openai' in testo
    assert 'configurazione di sistema' in testo and 'Nulla è stato salvato' in testo
    assert 'predefinito del programma' in ai_chiavi.messaggio_modello_ereditato_incompatibile(
        'openai', 'claude-haiku-5-5', 'default')
