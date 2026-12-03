"""
MedInventory - Gestione Apparecchi Elettromedicali
Main application entry point.

by Studio Bergamaschi
"""

import sys
import os
import json
import shutil
import secrets
import percorsi
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta

# Force UTF-8 I/O on Windows (avoids 'ascii' codec errors with Italian text / Anthropic SDK)
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
from flask import (Flask, g, redirect, url_for, render_template,
                   request, current_app, jsonify)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix
from flask_wtf.csrf import CSRFProtect

import manutenzione_globale
from models import close_db, init_db, query_all
from auth import login_required as auth_login_required

# ---------------------------------------------------------------------------
# Version (source of truth — config.json is auto-updated at startup)
# ---------------------------------------------------------------------------

APP_VERSION = "3.1.0"

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def _setup_logging(log_dir):
    """Configure rotating file logging for the entire application."""
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, 'medinventory.log')
    handler = RotatingFileHandler(
        log_path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8'
    )
    handler.setFormatter(
        logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
    )
    handler.setLevel(logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        root.setLevel(logging.INFO)
        root.addHandler(handler)
    else:
        root.addHandler(handler)


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------

_setup_logging(percorsi.percorso('logs'))

CONFIG_PATH         = percorsi.percorso('config.json')
LOCAL_CONFIG_PATH   = percorsi.percorso('config.local.json')
LOCAL_EXAMPLE_PATH  = percorsi.modello('config.local.example.json')
EXAMPLE_CONFIG_PATH = percorsi.modello('config.example.json')

# Campi che appartengono alla configurazione locale (mai sovrascritta dagli aggiornamenti).
# config.json contiene solo i default di sistema (version, paths).
# config.local.json contiene tutto ciò che l'utente personalizza.
LOCAL_CONFIG_KEYS = frozenset({
    'app_name', 'organization', 'structure_name',
    'host', 'port', 'debug',
    'secret_key', 'encryption_key',
    'session_lifetime_hours', 'backup_retention', 'archivio_retention',
    'ai_provider', 'anthropic_api_key', 'gemini_api_key', 'openai_api_key',
    'ai_import_model', 'ai_email_model', 'ai_verifiche_model',
    'ai_local_base_url', 'ai_local_model',
    'default_ai_provider',
    'default_anthropic_api_key', 'default_gemini_api_key', 'default_openai_api_key',
    'default_ai_local_base_url', 'default_ai_local_model',
    'ai_local_url_allowlist',
    'default_ai_import_model', 'default_ai_email_model',
    'catalogo_modelli_anthropic', 'catalogo_modelli_gemini', 'catalogo_modelli_openai',
    'import_max_analisi', 'import_max_analisi_struttura',
    'email_check_interval_minutes',
    'imap_enabled', 'imap_account', 'imap_password', 'imap_server', 'imap_port', 'imap_ssl',
    'alert_email_enabled', 'alert_email_to', 'email_import_notifiche',
    'smtp_host', 'smtp_port', 'smtp_user', 'smtp_password', 'smtp_use_tls',
    'single_struttura', 'force_https', 'cloudflare_mode', 'behind_proxy',
})


def _create_local_config(base_config):
    """Crea config.local.json da template, migrando i campi già presenti in config.json."""
    if os.path.exists(LOCAL_EXAMPLE_PATH):
        with open(LOCAL_EXAMPLE_PATH, 'r', encoding='utf-8') as f:
            local = json.load(f)
    else:
        local = {}

    # Migra i campi utente già presenti nel vecchio config.json (backward compatibility)
    for key in LOCAL_CONFIG_KEYS:
        if key in base_config:
            local[key] = base_config[key]

    # Genera chiavi crittografiche se assenti
    if not local.get('secret_key'):
        local['secret_key'] = secrets.token_hex(32)
    if not local.get('encryption_key'):
        local['encryption_key'] = secrets.token_hex(32)

    with open(LOCAL_CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(local, f, indent=2, ensure_ascii=False)


def _crea_config_base():
    """Crea config.json partendo da config.example.json.

    config.json non e' in git (.gitignore) e setup.bat/setup.sh dicono che
    nasce al primo avvio: senza questo load_config() moriva con
    FileNotFoundError su un'installazione appena clonata.
    """
    base = {}
    if os.path.exists(EXAMPLE_CONFIG_PATH):
        with open(EXAMPLE_CONFIG_PATH, 'r', encoding='utf-8') as f:
            base = json.load(f)
    base.setdefault('database_path', 'data/database.sqlite')
    base.setdefault('uploads_path', 'uploads')
    base.setdefault('backups_path', 'backups')
    base['version'] = APP_VERSION
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(base, f, indent=2, ensure_ascii=False)
    return base


def load_config():
    """Carica config.json (base) e lo fonde con config.local.json (impostazioni utente).
    Se config.json o config.local.json non esistono vengono creati automaticamente.
    """
    # Carica il config di base (default di sistema)
    if not os.path.exists(CONFIG_PATH):
        config = _crea_config_base()
    else:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            config = json.load(f)

    # Crea il config locale se non esiste (primo avvio o aggiornamento da versione precedente)
    if not os.path.exists(LOCAL_CONFIG_PATH):
        _create_local_config(config)

    # Fonde il config locale sopra il base (local ha priorità)
    with open(LOCAL_CONFIG_PATH, 'r', encoding='utf-8') as f:
        local = json.load(f)
    config.update(local)

    return config


def save_config(config):
    """Salva le impostazioni utente in config.local.json. Non modifica mai config.json."""
    local = {k: v for k, v in config.items() if k in LOCAL_CONFIG_KEYS}
    with open(LOCAL_CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(local, f, indent=2, ensure_ascii=False)


def check_version_update(config):
    """Confronta la versione nel config con APP_VERSION.
    Se diversa: fa il backup di config.json, aggiorna la versione e scrive
    il file sentinella data/.version_notice per notificare il primo admin.
    """
    config_version = config.get('version', '')
    if config_version == APP_VERSION:
        return

    # Backup config.json
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_path = CONFIG_PATH + f'.bak_{timestamp}'
    shutil.copy2(CONFIG_PATH, backup_path)

    # Aggiorna versione in config.json
    with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
        base = json.load(f)
    base['version'] = APP_VERSION
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(base, f, indent=2, ensure_ascii=False)

    # Aggiorna anche il config in memoria
    config['version'] = APP_VERSION

    # Scrivi file sentinella per notificare il primo admin al login
    notice_path = percorsi.percorso('data', '.version_notice')
    os.makedirs(os.path.dirname(notice_path), exist_ok=True)
    with open(notice_path, 'w', encoding='utf-8') as f:
        json.dump({
            'old_version': config_version or 'sconosciuta',
            'new_version': APP_VERSION,
            'upgraded_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'config_backup': backup_path,
        }, f, indent=2)


# ---------------------------------------------------------------------------
# Impronta dei file statici (cache-busting)
# ---------------------------------------------------------------------------

# percorso assoluto -> (mtime_ns, dimensione, impronta). Il contenuto si rilegge
# solo quando il file cambia data o dimensione, non a ogni url_for().
_impronte_statici = {}


def impronta_statico(cartella, nome):
    """Prime 12 cifre esadecimali dello SHA-256 del file statico `nome`.

    None se il nome esce dalla cartella o il file non esiste: l'URL resta
    senza versione, e quindi senza cache lunga, invece di far fallire la
    pagina.
    """
    from werkzeug.security import safe_join
    if not cartella:
        return None
    percorso = safe_join(cartella, nome)
    if not percorso:
        return None
    percorso = os.path.abspath(percorso)
    try:
        st = os.stat(percorso)
    except OSError:
        return None
    if not os.path.isfile(percorso):
        return None
    chiave = (st.st_mtime_ns, st.st_size)
    noto = _impronte_statici.get(percorso)
    if noto and noto[0] == chiave:
        return noto[1]
    import hashlib
    h = hashlib.sha256()
    try:
        with open(percorso, 'rb') as f:
            for blocco in iter(lambda: f.read(65536), b''):
                h.update(blocco)
    except OSError:
        return None
    token = h.hexdigest()[:12]
    _impronte_statici[percorso] = (chiave, token)
    return token


class SessioneSenzaStatici(SecureCookieSessionInterface):
    """Non rinnova il cookie di sessione sulle risposte dei file statici.

    La sessione e' permanente (auth.py), e Flask con
    SESSION_REFRESH_EACH_REQUEST la riscrive a ogni risposta, statici compresi:
    Set-Cookie e Vary: Cookie che impediscono a Cloudflare di mettere in cache
    CSS e JS. Le pagine continuano a rinnovarla, quindi la scadenza scorrevole
    resta quella di prima; uno statico non modifica mai la sessione, e se mai
    lo facesse il salvataggio avverrebbe comunque.
    """

    def save_session(self, app, session, response):
        if request.endpoint == 'static' and not session.modified:
            return
        super().save_session(app, session, response)


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------

def create_app():
    """Create and configure the Flask application."""
    config = load_config()
    check_version_update(config)

    app = Flask(
        __name__,
        static_folder='static',
        template_folder='templates'
    )

    # Flask config
    app.secret_key = config['secret_key']
    app.session_interface = SessioneSenzaStatici()

    # CSRF protection
    csrf = CSRFProtect()
    csrf.init_app(app)
    app.config['WTF_CSRF_TIME_LIMIT'] = 3600  # 1 ora

    app.config['DATABASE_PATH'] = os.path.join(
        percorsi.radice(),
        config.get('database_path', 'data/database.sqlite')
    )
    app.config['UPLOADS_PATH'] = os.path.join(
        percorsi.radice(),
        config.get('uploads_path', 'uploads')
    )
    app.config['BACKUPS_PATH'] = os.path.join(
        percorsi.radice(),
        config.get('backups_path', 'backups')
    )
    app.config['APP_CONFIG'] = config
    app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024  # 32 MB upload limit
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(
        hours=config.get('session_lifetime_hours', 8)
    )

    # ProxyFix: corregge request.remote_addr e scheme quando l'app è dietro
    # un reverse proxy o tunnel (Cloudflare Tunnel, Nginx, ecc.).
    # x_for=1 si fida di un solo hop proxy (cloudflared → app).
    #
    # Applicato solo se il deployment dichiara di stare dietro un proxy: in
    # accesso LAN diretto X-Forwarded-For arriva dal client, e fidarsene
    # significa lasciargli scegliere l'IP con cui viene contato il rate limit
    # del login e con cui finisce nel log attività.
    if (config.get('cloudflare_mode', False) or config.get('force_https', False)
            or config.get('behind_proxy', False)):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # ---------------------------------------------------------------------------
    # Cookie security
    # ---------------------------------------------------------------------------
    # HttpOnly: impedisce l'accesso al cookie via JavaScript (sempre attivo).
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    # SameSite=Lax: blocca l'invio del cookie in richieste cross-site di terze parti
    # (protezione CSRF di base), compatibile sia con HTTP che HTTPS.
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    # Secure: il cookie viene trasmesso solo su HTTPS.
    # Abilitare SOLO quando l'app è accessibile esclusivamente via HTTPS
    # (es. con Cloudflare Tunnel). Disabilitarlo in accesso LAN puro via HTTP.
    if config.get('force_https', False):
        app.config['SESSION_COOKIE_SECURE'] = True

    # Ensure data directories exist
    os.makedirs(os.path.dirname(app.config['DATABASE_PATH']), exist_ok=True)
    os.makedirs(app.config['UPLOADS_PATH'], exist_ok=True)
    os.makedirs(app.config['BACKUPS_PATH'], exist_ok=True)

    # ---------------------------------------------------------------------------
    # Database lifecycle
    # ---------------------------------------------------------------------------
    app.teardown_appcontext(close_db)

    with app.app_context():
        init_db()
        from models import apply_schema_updates
        apply_schema_updates()

    # ---------------------------------------------------------------------------
    # Context processor: inject common variables into all templates
    # ---------------------------------------------------------------------------
    import telegram_collegamento as _tc
    app.jinja_env.filters['data_locale'] = _tc.data_locale

    @app.context_processor
    def inject_globals():
        """Make config, user, and division data available in all templates."""
        from posta import smtp_configurato

        single_struttura = config.get('single_struttura', False)

        struttura = getattr(g, 'struttura', None)
        is_superadmin_impersonating = getattr(g, 'is_superadmin_impersonating', False)

        # Lista strutture per il switcher (superadmin: tutte; tecnico: le sue)
        strutture_list = []
        if getattr(g, 'user', None):
            _ruolo = g.user.get('ruolo')
            if _ruolo == 'superadmin':
                if not hasattr(g, '_strutture_list_cache'):
                    g._strutture_list_cache = query_all(
                        "SELECT id, nome FROM strutture WHERE attiva=1 ORDER BY nome"
                    )
                strutture_list = g._strutture_list_cache
            elif _ruolo == 'tecnico':
                if not hasattr(g, '_strutture_list_cache'):
                    g._strutture_list_cache = query_all(
                        """SELECT s.id, s.nome FROM strutture s
                           JOIN tecnici_strutture ts ON s.id = ts.struttura_id
                           WHERE ts.tecnico_id = ? AND s.attiva = 1
                           ORDER BY s.nome""",
                        (g.user['id'],)
                    )
                strutture_list = g._strutture_list_cache

        # Installazione a struttura singola: l'admin conserva l'accesso alle
        # operazioni globali (backup, config) perché non c'è nulla da isolare.
        # Stesso criterio usato da auth.operazione_globale_required.
        installazione_singola = single_struttura
        if not installazione_singola and getattr(g, 'user', None):
            from auth import _installazione_singola_struttura
            installazione_singola = _installazione_singola_struttura()

        ctx = {
            'app_config': config,
            'installazione_singola': installazione_singola,
            'app_name': config.get('app_name', 'MedInventory'),
            'organization': config.get('organization', 'Studio Bergamaschi'),
            'structure_name': config.get('structure_name', ''),
            'app_version': APP_VERSION,
            'single_struttura': single_struttura,
            'g_struttura': struttura,
            'g_is_superadmin_impersonating': is_superadmin_impersonating,
            'strutture_list': strutture_list,
            # La schermata di accesso mostra «Password dimenticata?» solo se
            # c'e' un server di posta da cui spedire: un pulsante che accetta
            # la richiesta e non manda niente e' peggio che non averlo, perche'
            # l'utente aspetta invano. Sta qui e non nella rotta perche'
            # login.html viene reso da sei punti diversi di auth.py, e passarla
            # a mano da ognuno e' il modo di dimenticarsene in uno.
            'smtp_configurato': smtp_configurato(
                current_app.config.get('APP_CONFIG') or config),
        }

        # Add user-related context if authenticated
        if hasattr(g, 'user') and g.user:
            ctx['current_user'] = g.user
            ctx['g_user_id'] = g.user.get('id')
            ctx['divisioni_accessibili'] = getattr(g, 'divisioni', [])
            ctx['divisione_attiva'] = getattr(g, 'divisione_attiva', None)
            ctx['scadenze_alert_count'] = getattr(g, 'scadenze_alert_count', 0)

        return ctx

    # ---------------------------------------------------------------------------
    # Security headers (aggiunti a ogni risposta)
    # ---------------------------------------------------------------------------
    @app.after_request
    def add_security_headers(response):
        # Previene MIME-type sniffing (es. eseguire uno script travestito da immagine)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        # Blocca embedding in iframe di altri siti (clickjacking)
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        # Limita le informazioni nel Referer header inviato ai siti terzi
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        # Disabilita funzionalità browser non necessarie (geolocation, camera, ecc.)
        response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=()'
        # Content-Security-Policy (M13): tutto il frontend e' servito da
        # static/vendor/, quindi la pagina non ha piu' bisogno di nessuna
        # origine esterna. Con default-src 'self' un tag iniettato che punta
        # a un dominio di terzi non viene caricato, e i dati non possono
        # essere spediti fuori via fetch o immagine remota.
        # 'unsafe-inline' resta necessario: i template usano <script> inline e
        # attributi style/onclick. Toglierlo richiede nonce su ogni blocco,
        # lavoro che vale la pena solo insieme al riordino dei template.
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "frame-ancestors 'self'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "object-src 'none'"
        )
        # HSTS: forza il browser a usare HTTPS per i prossimi 12 mesi.
        # Inviato solo quando la connessione è (o sembra) HTTPS, per non
        # bloccare l'accesso LAN su HTTP puro.
        if (request.scheme == 'https'
                or request.headers.get('X-Forwarded-Proto') == 'https'):
            response.headers['Strict-Transport-Security'] = (
                'max-age=31536000; includeSubDomains'
            )
        return response

    # ---------------------------------------------------------------------------
    # File statici: versione nell'URL e cache lunga
    # ---------------------------------------------------------------------------
    # url_for('static', filename=X) produce /static/X?v=<impronta del
    # contenuto>, senza toccare i template. Un URL versionato non cambia mai
    # contenuto (un file modificato ha un'altra impronta, quindi un altro URL),
    # e si puo' dichiarare immutabile per un anno: dietro il tunnel Cloudflare
    # lo serve la cache invece di rivalidarlo con un giro fino al server.
    #
    # Non si usa SEND_FILE_MAX_AGE_DEFAULT ne' get_send_file_max_age: in Flask
    # pilotano anche send_file/send_from_directory di /uploads, verbali,
    # documenti ed export, che sono file privati di una struttura e non devono
    # mai diventare cacheabili da un proxy condiviso.
    @app.url_defaults
    def versione_statici(endpoint, values):
        if endpoint != 'static' or 'v' in values:
            return
        nome = values.get('filename')
        if not nome:
            return
        token = impronta_statico(app.static_folder, nome)
        if token:
            values['v'] = token

    @app.after_request
    def cache_statici_versionati(response):
        if (request.endpoint == 'static'
                and response.status_code in (200, 304)
                and request.args.get('v')):
            response.headers['Cache-Control'] = (
                'public, max-age=31536000, immutable')
        return response

    # ---------------------------------------------------------------------------
    # Modo manutenzione (ripristino backup, azzeramento database)
    # ---------------------------------------------------------------------------
    # Ogni richiesta si registra fra i lavori in corso e si toglie alla fine.
    # Chi sostituisce il file del database aspetta che il conteggio torni a
    # zero prima di procedere, e nel frattempo le richieste nuove ricevono 503
    # invece di leggere un database che sta sparendo sotto di loro.
    @app.before_request
    def blocca_durante_manutenzione():
        if manutenzione_globale.entra():
            return None
        if request.path.startswith('/api/'):
            return jsonify({'errore': manutenzione_globale.MESSAGGIO}), 503,                 {'Retry-After': '30'}
        return render_template('manutenzione.html',
                               messaggio=manutenzione_globale.MESSAGGIO), 503,             {'Retry-After': '30'}

    @app.teardown_request
    def fine_richiesta(exc=None):
        manutenzione_globale.esci()

    # ---------------------------------------------------------------------------
    # HTTPS redirect (opzionale — attivo solo con force_https=true in config)
    # ---------------------------------------------------------------------------
    if config.get('force_https', False):
        @app.before_request
        def enforce_https():
            # Scatta solo quando il proxy ci dice che il client ha usato HTTP
            # (X-Forwarded-Proto: http). Se l'header non c'è, siamo in accesso
            # LAN diretto senza proxy e non forziamo il redirect.
            if request.headers.get('X-Forwarded-Proto') == 'http':
                url = request.url.replace('http://', 'https://', 1)
                return redirect(url, 301)

    # ---------------------------------------------------------------------------
    # Register blueprints
    # ---------------------------------------------------------------------------
    from auth import auth_bp
    app.register_blueprint(auth_bp)

    from apparecchi import apparecchi_bp
    app.register_blueprint(apparecchi_bp)

    from manutenzioni import manutenzioni_bp
    app.register_blueprint(manutenzioni_bp)

    from admin import admin_bp
    app.register_blueprint(admin_bp)

    from import_bp import import_bp
    app.register_blueprint(import_bp)

    from export_bp import export_bp
    app.register_blueprint(export_bp)

    from stampe_bp import stampe_bp
    app.register_blueprint(stampe_bp)

    from verifiche import verifiche_bp
    app.register_blueprint(verifiche_bp)

    from impianti import impianti_bp
    app.register_blueprint(impianti_bp)

    from strutture_bp import strutture_bp
    app.register_blueprint(strutture_bp)

    from api_bp import api_bp
    app.register_blueprint(api_bp)
    # API REST: autenticazione via Bearer token (non cookie), quindi non
    # soggetta a CSRF. Senza questa esenzione i POST a /api/v1/* verrebbero
    # rifiutati da CSRFProtect con 400 (token mancante).
    csrf.exempt(api_bp)

    # ---------------------------------------------------------------------------
    # Root route -> Dashboard
    # ---------------------------------------------------------------------------
    @app.route('/')
    @auth_login_required
    def index():
        from flask import redirect
        from models import query_one, query_all, filtro_divisione

        # Tecnico senza struttura selezionata → pagina di selezione
        if getattr(g, 'user', {}).get('ruolo') == 'tecnico' and not getattr(g, 'struttura_id', None):
            return redirect(url_for('auth.tecnico_seleziona_struttura_page'))

        # Scope dell'utente. Fino alla 2.7.1 questa rotta riscriveva
        # filtro_divisione() inline, e il ramo admin senza struttura attiva
        # cadeva su div_clause = "" — cioe' nessun filtro, e la dashboard
        # mostrava conteggi e ultimi interventi di tutte le strutture.
        # L'unica fonte dello scope e' models.filtro_divisione().
        # Tutte le query qui sotto usano l'alias "a" per apparecchi, anche
        # quelle che partono da manutenzioni: una sola clausola basta.
        div_clause, div_params = filtro_divisione('a')
        div_clause_m = div_clause

        # Stat 1: Total apparecchi (non dismessi)
        r = query_one(
            f"SELECT COUNT(*) as cnt FROM apparecchi a WHERE a.stato != 'dismesso' {div_clause}",
            div_params
        )
        totale_apparecchi = r['cnt'] if r else 0

        # Stat 2: Active alerts (deadlines <= 30 days), somma apparecchi + impianti
        # Anche questo blocco riscriveva lo scope a mano e per l'admin senza
        # struttura attiva contava le scadenze di tutte le strutture. Le due
        # viste espongono struttura_id e divisione_id, quindi filtro_divisione()
        # si applica direttamente all'alias della vista.
        cl_ps, par_ps = filtro_divisione('ps')
        cl_psi, par_psi = filtro_divisione('psi')
        r = query_one(
            f"""SELECT (SELECT COUNT(*) FROM prossime_scadenze ps
                        WHERE ps.priorita IN ('scaduto','urgente','attenzione','avviso')
                          {cl_ps})
                    + (SELECT COUNT(*) FROM prossime_scadenze_impianti psi
                        WHERE psi.priorita IN ('scaduto','urgente','attenzione','avviso')
                          {cl_psi})
                    AS cnt""",
            par_ps + par_psi
        )
        scadenze_attive = r['cnt'] if r else 0

        # Stat 3: Manutenzioni this month
        r = query_one(
            f"""SELECT COUNT(*) as cnt FROM manutenzioni m
                JOIN apparecchi a ON m.apparecchio_id = a.id
                WHERE strftime('%Y-%m', m.data_intervento) = strftime('%Y-%m', 'now')
                {div_clause_m}""",
            div_params
        )
        manutenzioni_mese = r['cnt'] if r else 0

        # Stat 4: Costs this month
        r = query_one(
            f"""SELECT COALESCE(SUM(m.costo), 0) as tot FROM manutenzioni m
                JOIN apparecchi a ON m.apparecchio_id = a.id
                WHERE strftime('%Y-%m', m.data_intervento) = strftime('%Y-%m', 'now')
                {div_clause_m}""",
            div_params
        )
        costi_mese = r['tot'] if r else 0

        # Upcoming deadlines (top 10), unificate fra apparecchi e impianti
        from manutenzioni import scadenze_unificate
        scadenze_imminenti = scadenze_unificate('tutto', limite=10)

        # Recent interventions (last 10)
        ultimi_interventi = query_all(
            f"""SELECT m.*, a.marca, a.modello, a.matricola,
                       d.nome as divisione_nome, d.colore as divisione_colore
                FROM manutenzioni m
                JOIN apparecchi a ON m.apparecchio_id = a.id
                LEFT JOIN divisioni d ON a.divisione_id = d.id
                WHERE 1=1 {div_clause_m}
                ORDER BY m.data_intervento DESC LIMIT 10""",
            div_params
        )

        # Chart data: apparecchi per classificazione
        chart_classificazione = query_all(
            f"""SELECT classificazione, COUNT(*) as cnt
                FROM apparecchi a
                WHERE a.stato != 'dismesso' AND a.classificazione IS NOT NULL {div_clause}
                GROUP BY classificazione ORDER BY classificazione""",
            div_params
        )

        # Chart data: costi mensili (last 12 months)
        chart_costi = query_all(
            f"""SELECT strftime('%Y-%m', m.data_intervento) as mese,
                       COALESCE(SUM(m.costo), 0) as totale
                FROM manutenzioni m
                JOIN apparecchi a ON m.apparecchio_id = a.id
                WHERE m.data_intervento >= date('now', '-12 months')
                {div_clause_m}
                GROUP BY mese ORDER BY mese""",
            div_params
        )

        # Chart data: interventi per tipo
        chart_tipi = query_all(
            f"""SELECT m.tipo, COUNT(*) as cnt
                FROM manutenzioni m
                JOIN apparecchi a ON m.apparecchio_id = a.id
                WHERE 1=1 {div_clause_m}
                GROUP BY m.tipo ORDER BY cnt DESC""",
            div_params
        )

        # Stat 5: Verifiche scadute
        r = query_one(
            f"""SELECT COUNT(*) as cnt FROM apparecchi a
                WHERE a.stato != 'dismesso' AND a.soggetto_verifica = 1 {div_clause}
                AND EXISTS (
                    SELECT 1 FROM verifiche v WHERE v.apparecchio_id = a.id
                    AND v.prossima_scadenza < date('now')
                    AND v.id = (SELECT id FROM verifiche
                                WHERE apparecchio_id = a.id
                                ORDER BY data_verifica DESC, id DESC LIMIT 1)
                )""",
            div_params
        )
        verifiche_scadute = r['cnt'] if r else 0

        # Stat 6: Verifiche in scadenza entro 30gg
        r = query_one(
            f"""SELECT COUNT(*) as cnt FROM apparecchi a
                WHERE a.stato != 'dismesso' AND a.soggetto_verifica = 1 {div_clause}
                AND EXISTS (
                    SELECT 1 FROM verifiche v WHERE v.apparecchio_id = a.id
                    AND v.prossima_scadenza >= date('now')
                    AND v.prossima_scadenza <= date('now', '+30 days')
                    AND v.id = (SELECT id FROM verifiche
                                WHERE apparecchio_id = a.id
                                ORDER BY data_verifica DESC, id DESC LIMIT 1)
                )""",
            div_params
        )
        verifiche_in_scadenza = r['cnt'] if r else 0

        # Stat 7: Apparecchi soggetti senza nessuna verifica
        r = query_one(
            f"""SELECT COUNT(*) as cnt FROM apparecchi a
                WHERE a.stato != 'dismesso' AND a.soggetto_verifica = 1 {div_clause}
                AND NOT EXISTS (SELECT 1 FROM verifiche WHERE apparecchio_id = a.id)""",
            div_params
        )
        apparecchi_senza_verifica = r['cnt'] if r else 0

        # Chart data: stato verifiche elettriche
        chart_verifiche = query_all(
            f"""SELECT
                    CASE
                        WHEN a.soggetto_verifica = 0 THEN 'Esente'
                        WHEN uv.ultima IS NULL THEN 'Nessuna'
                        WHEN uv.scadenza IS NULL OR uv.scadenza >= date('now') THEN 'OK'
                        ELSE 'Scaduta'
                    END as stato,
                    COUNT(*) as cnt
                FROM apparecchi a
                LEFT JOIN (
                    SELECT v.apparecchio_id,
                           v.data_verifica as ultima,
                           v.prossima_scadenza as scadenza
                    FROM verifiche v
                    WHERE v.id = (SELECT id FROM verifiche
                                  WHERE apparecchio_id = v.apparecchio_id
                                  ORDER BY data_verifica DESC, id DESC LIMIT 1)
                ) uv ON uv.apparecchio_id = a.id
                WHERE a.stato != 'dismesso' {div_clause}
                GROUP BY 1""",
            div_params
        )

        # I dati dei grafici viaggiano come oggetti, non come stringhe JSON:
        # in dashboard.html il filtro |tojson li scrive gia' come letterale
        # JavaScript, con le sequenze di escape che rendono impossibile a un
        # valore proveniente dal database (la descrizione di un apparecchio,
        # per esempio) chiudere il tag <script>. Fino alla 2.7.1 erano
        # json.dumps() piu' |safe dentro una stringa fra apici.
        return render_template('dashboard.html',
                               totale_apparecchi=totale_apparecchi,
                               scadenze_attive=scadenze_attive,
                               manutenzioni_mese=manutenzioni_mese,
                               costi_mese=costi_mese,
                               verifiche_scadute=verifiche_scadute,
                               verifiche_in_scadenza=verifiche_in_scadenza,
                               apparecchi_senza_verifica=apparecchi_senza_verifica,
                               scadenze_imminenti=scadenze_imminenti,
                               ultimi_interventi=ultimi_interventi,
                               chart_classificazione=chart_classificazione,
                               chart_costi=chart_costi,
                               chart_tipi=chart_tipi,
                               chart_verifiche=chart_verifiche)

    # ---------------------------------------------------------------------------
    # HTTP error handlers
    # ---------------------------------------------------------------------------
    @app.errorhandler(404)
    def not_found(e):
        return render_template('errors/error.html', code=404,
                               title='Pagina non trovata',
                               message='La risorsa richiesta non esiste.'), 404

    @app.errorhandler(403)
    def forbidden(e):
        return render_template('errors/error.html', code=403,
                               title='Accesso negato',
                               message='Non hai i permessi per accedere a questa risorsa.'), 403

    @app.errorhandler(413)
    def too_large(e):
        return render_template('errors/error.html', code=413,
                               title='File troppo grande',
                               message='La dimensione massima consentita è 32 MB.'), 413

    @app.errorhandler(500)
    def server_error(e):
        logging.getLogger('medinventory').error(f'Errore 500: {e}')
        return render_template('errors/error.html', code=500,
                               title='Errore interno del server',
                               message='Si è verificato un errore imprevisto. Contatta l\'amministratore.'), 500

    # ---------------------------------------------------------------------------
    # Health check endpoint
    # ---------------------------------------------------------------------------
    @app.route('/api/health')
    def health():
        return {'status': 'ok', 'app': config.get('app_name', 'MedInventory')}

    @app.route('/health/ready')
    def health_ready():
        # Prontezza per HealthCmd del container: il database si apre e
        # risponde. Nessuna autenticazione e nessun dettaglio nella risposta;
        # la causa va solo nel log.
        import models
        try:
            models.get_db().execute('SELECT 1').fetchone()
        except Exception as e:
            logging.getLogger('medinventory').warning(
                f'/health/ready: database non pronto: {e}')
            return {'status': 'errore'}, 503
        return {'status': 'ok'}

    # ---------------------------------------------------------------------------
    # Serve uploaded files
    # ---------------------------------------------------------------------------
    @app.route('/uploads/<path:filename>')
    @auth_login_required
    def uploaded_file(filename):
        import re
        from flask import send_from_directory, abort as _abort
        from models import strutture_proprietarie_file
        uploads_path = app.config['UPLOADS_PATH']
        resolved = os.path.realpath(os.path.join(uploads_path, filename))
        if not resolved.startswith(os.path.realpath(uploads_path) + os.sep):
            _abort(403)

        def _servi(nome):
            # Dopo i controlli di accesso: un 404 prima del 403 rivelerebbe
            # l'esistenza di file altrui.
            if not os.path.isfile(resolved):
                return render_template(
                    'errors/error.html', code=404, title='File non disponibile',
                    message="Il file non è più disponibile sul server. Se serve, "
                            "chiedi all'amministratore di ripristinarlo da un backup."), 404
            return send_from_directory(uploads_path, nome)

        ruolo = g.user.get('ruolo')
        if ruolo == 'superadmin':
            return _servi(filename)

        # In modalita' single-struttura non esiste una dimensione tenant.
        if app.config.get('APP_CONFIG', {}).get('single_struttura', False):
            return _servi(filename)

        user_struttura_id = getattr(g, 'struttura_id', None) or g.user.get('struttura_id')

        # Multi-tenant: verify caller has access to the struttura owning this file
        m = re.match(r'^strutture/(\d+)/', filename)
        if m:
            if user_struttura_id != int(m.group(1)):
                _abort(403)
            return _servi(filename)

        # Nessun prefisso di struttura: il percorso da solo non dice a chi
        # appartiene il file. Fino alla 2.7.1 questi file venivano serviti a
        # qualunque utente autenticato di qualunque struttura. Si risale al
        # proprietario dalla riga che li referenzia; se nessuna riga li
        # referenzia, o se appartengono a un'altra struttura, si nega.
        if not user_struttura_id:
            _abort(403)
        if user_struttura_id not in strutture_proprietarie_file(filename):
            _abort(403)
        return _servi(filename)

    return app


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    app = create_app()
    config = app.config['APP_CONFIG']

    # Start background scheduler (email monitoring, session cleanup, backups)
    # In debug il reloader di Werkzeug tiene vivi due processi: lo scheduler va
    # solo in quello che esegue davvero l'applicazione, altrimenti ogni ciclo
    # (posta, backup, avvisi) parte due volte.
    from scheduler import init_scheduler, deve_avviare_scheduler
    debug = config.get('debug', False)
    scheduler = init_scheduler(app) if deve_avviare_scheduler(debug) else None

    print(f"\n  {config.get('app_name', 'MedInventory')} avviato")
    print(f"  http://{config.get('host', '0.0.0.0')}:{config.get('port', 5000)}")
    print(f"  by {config.get('organization', 'Studio Bergamaschi')}")
    if scheduler:
        print(f"  Scheduler attivo (email check ogni {config.get('email_check_interval_minutes', 15)} min)\n")
    else:
        print("  Scheduler affidato al processo ricaricato dal debugger")
        print()

    try:
        app.run(
            host=config.get('host', '0.0.0.0'),
            port=config.get('port', 5000),
            debug=debug
        )
    finally:
        from scheduler import stop_scheduler
        stop_scheduler()
