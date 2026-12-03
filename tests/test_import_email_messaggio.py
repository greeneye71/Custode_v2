"""Import da email a livello di messaggio (3.0.0).

Mittente, limite degli allegati, doppioni, ordine inventario -> verifiche,
coda piena, posta attiva anche in multi-struttura e ritorno al vecchio flusso
nell'installazione a struttura unica. IA, IMAP e SMTP sono sempre finti.
"""
import json
import re
import sqlite3
from email.message import EmailMessage

import pytest

import ai_service
import coda_import
import posta
from ai_service import RispostaIA
from riconoscimento_struttura import SISTEMA_RICONOSCIMENTO

INVENTARIO = [
    {'descrizione': 'Pulsossimetro', 'marca': 'ACME', 'modello': 'P1', 'matricola': 'N-100'},
    {'descrizione': 'Monitor', 'marca': 'ACME', 'modello': 'M1', 'matricola': 'N-101'},
]
VERIFICHE = [{'matricola': 'N-100', 'data_verifica': '2026-01-10', 'esito': 'positivo'}]


def _csv(n):
    """Un CSV sintetico diverso per ogni n (hash diversi)."""
    return (f"Ospedale Alfa - Reparto A1 - elenco {n}\n"
            "descrizione,marca,modello,matricola\n"
            f"Pulsossimetro,ACME,P1,N-{n}\n").encode('utf-8')


CSV_VERIFICHE = (b"Ospedale Alfa - Verifiche di sicurezza elettrica\n"
                 b"matricola,data,esito\nN-100,2026-01-10,positivo\n")


class IAFinta:
    """Riconoscimento per nome del file; analisi registrate nell'ordine."""

    def __init__(self):
        self.per_file = {}
        self.predefinito = {}
        self.riconoscimenti = 0
        self.analisi = []
        # Righe dei successivi inventari analizzati; vuota = INVENTARIO.
        self.inventari = []

    def __call__(self, cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        if sistema == SISTEMA_RICONOSCIMENTO:
            self.riconoscimenti += 1
            nome = re.search(r'Nome del file: (.*)', testo_utente).group(1).strip()
            risposta = self.per_file.get(nome, self.predefinito)
            return RispostaIA(json.dumps(risposta), 50, 5, 'end_turn', False)
        if sistema == ai_service.INVENTORY_SYSTEM_PROMPT:
            self.analisi.append('inventario')
            testo = json.dumps(self.inventari.pop(0) if self.inventari else INVENTARIO)
        elif sistema == ai_service.VERIFICA_BATCH_SYSTEM_PROMPT:
            self.analisi.append('verifica_elettrica')
            testo = json.dumps(VERIFICHE)
        else:
            raise AssertionError('chiamata IA inattesa')
        return RispostaIA(testo, 100, 20, 'end_turn', False)


class CasellaFinta:
    def __init__(self, messaggi):
        self.messaggi = messaggi
        self.letti = []

    def login(self, *a):
        return 'OK', []

    def select(self, *a):
        return 'OK', []

    def search(self, *a):
        return 'OK', [b' '.join(self.messaggi)]

    def fetch(self, msg_id, parti):
        return 'OK', [(msg_id + b' (BODY[] {1})', self.messaggi[msg_id])]

    def store(self, msg_id, comando, flag):
        if '\\Seen' in flag:
            self.letti.append(msg_id)
        return 'OK', []

    def close(self):
        pass

    def logout(self):
        pass


def _messaggio(da, allegati, oggetto='Documenti'):
    msg = EmailMessage()
    msg['From'] = da
    msg['To'] = 'import@custode.it'
    msg['Subject'] = oggetto
    msg['Date'] = 'Thu, 03 Dec 2026 10:00:00 +0100'
    msg.set_content('In allegato i documenti.')
    for nome, dati in allegati:
        if nome.endswith('.png'):
            msg.add_attachment(dati, maintype='image', subtype='png', filename=nome,
                               disposition='inline')
        else:
            msg.add_attachment(dati, maintype='application', subtype='octet-stream',
                               filename=nome)
    return msg.as_bytes()


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


@pytest.fixture
def invii(monkeypatch):
    registro = []

    def _invia(cfg, destinatario, msg):
        registro.append((destinatario, msg['Subject'],
                         msg.get_payload(decode=True).decode('utf-8')))
        return True
    monkeypatch.setattr(posta, 'invia', _invia)
    return registro


@pytest.fixture
def amb(app):
    from models import execute
    config = app.config['APP_CONFIG']
    config.update({
        'default_ai_provider': 'anthropic',
        'default_anthropic_api_key': 'chiave-finta-di-test',
        'default_ai_email_model': 'claude-test-email',
        'default_ai_import_model': 'claude-test-import',
    })
    coda_import.azzera()
    with app.app_context():
        alfa = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Ospedale Alfa','ALFA',1)").lastrowid
        a1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A1','A1',?)",
                     (alfa,)).lastrowid
        a2 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A2','A2',?)",
                     (alfa,)).lastrowid
        beta = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Clinica Beta','BETA',1)").lastrowid
        b1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('B1','B1',?)",
                     (beta,)).lastrowid
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('sa@x.it','x','Sara','Super','superadmin',0)")
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tecnico@ditta.it','x','Tino','Tecnico','tecnico',0)").lastrowid
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
                "primo_accesso) VALUES ('utente@alfa.it','x','Ugo','Utente','utente',?,0)",
                (alfa,))
        for s in (alfa, beta):
            execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                    (tec, s))
    yield {'alfa': alfa, 'a1': a1, 'a2': a2, 'beta': beta, 'b1': b1, 'tec': tec}
    coda_import.azzera()


def _ric(amb, tipo, sicurezza='alta', struttura='alfa', divisione='a1'):
    return {'struttura_id': amb[struttura], 'divisione_id': amb[divisione],
            'sicurezza': sicurezza, 'motivo': 'intestazione', 'tipo': tipo}


def _elabora(app, casella, msg_id, struttura_fissa=None):
    from import_email import elabora_messaggio
    with app.app_context():
        return elabora_messaggio(casella, msg_id, app.config['APP_CONFIG'],
                                 struttura_fissa=struttura_fissa)


def _q(app, sql, params=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _n_import(app):
    return _q(app, "SELECT COUNT(*) n FROM import_history")[0]['n']


def _riepilogo(invii):
    """Corpo dell'ultimo riepilogo al superadmin."""
    return [corpo for dest, _, corpo in invii if dest == 'sa@x.it'][-1]


TECNICO = '"Tino" <tecnico@ditta.it>'


# ---------------------------------------------------------------------------


def test_mittente_sconosciuto_rifiutato_senza_risposta(app, amb, ia, invii):
    from import_email import FATTO
    casella = CasellaFinta({b'1': _messaggio('ignoto@altrove.it', [('a.csv', _csv(1))])})
    assert _elabora(app, casella, b'1') == FATTO
    assert _n_import(app) == 0 and ia.riconoscimenti == 0
    log = _q(app, "SELECT * FROM log_attivita WHERE azione = 'email_mittente_rifiutato'")
    assert len(log) == 1 and log[0]['struttura_id'] is None
    assert 'ignoto@altrove.it' in log[0]['dettagli']
    assert [d for d, _, _ in invii] == ['sa@x.it']


def test_ruolo_utente_rifiutato(app, amb, ia, invii):
    from import_email import FATTO
    casella = CasellaFinta({b'1': _messaggio('utente@alfa.it', [('a.csv', _csv(1))])})
    assert _elabora(app, casella, b'1') == FATTO
    assert _n_import(app) == 0
    assert len(_q(app, "SELECT 1 FROM log_attivita "
                       "WHERE azione = 'email_mittente_rifiutato'")) == 1
    assert [d for d, _, _ in invii] == ['sa@x.it']


def test_undici_allegati_ne_elabora_dieci(app, amb, ia, invii):
    ia.predefinito = _ric(amb, 'inventario', sicurezza='media')
    allegati = [(f'f{n}.csv', _csv(n)) for n in range(11)]
    casella = CasellaFinta({b'1': _messaggio(TECNICO, allegati)})
    _elabora(app, casella, b'1')
    assert _n_import(app) == 10
    testo = _riepilogo(invii)
    assert 'File: f10.csv\n  Esito: ignorato' in testo
    assert 'oltre i 10 allegati per mail' in testo


def test_immagini_della_firma_non_contano(app, amb, ia, invii):
    ia.predefinito = _ric(amb, 'inventario', sicurezza='media')
    png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
    allegati = [(f'f{n}.csv', _csv(n)) for n in range(10)]
    allegati += [('logo.png', png), ('firma.png', png)]
    casella = CasellaFinta({b'1': _messaggio(TECNICO, allegati)})
    _elabora(app, casella, b'1')
    assert _n_import(app) == 10
    assert 'png' not in _riepilogo(invii)


def test_allegato_non_coerente_scartato(app, amb, ia, invii):
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('verbale.pdf', b'non sono un pdf')])})
    _elabora(app, casella, b'1')
    assert _n_import(app) == 0 and ia.riconoscimenti == 0
    assert 'File: verbale.pdf\n  Esito: scartato' in _riepilogo(invii)


def test_stesso_file_due_volte_gia_ricevuto(app, amb, ia, invii):
    ia.predefinito = _ric(amb, 'inventario', sicurezza='media')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('a.csv', _csv(1))]),
                            b'2': _messaggio(TECNICO, [('a.csv', _csv(1))])})
    _elabora(app, casella, b'1')
    _elabora(app, casella, b'2')
    assert _n_import(app) == 1 and ia.riconoscimenti == 1
    assert 'già ricevuto' in _riepilogo(invii)


def test_inventario_prima_delle_verifiche(app, amb, ia, invii):
    ia.per_file = {'verifiche.csv': _ric(amb, 'verifica_elettrica'),
                   'inventario.csv': _ric(amb, 'inventario')}
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('verifiche.csv', CSV_VERIFICHE),
                                                       ('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1')
    assert ia.analisi == ['inventario', 'verifica_elettrica']
    rec = _q(app, "SELECT id, tipo_import, conferma_automatica FROM import_history "
                  "ORDER BY id")
    assert [(r['tipo_import'], r['conferma_automatica']) for r in rec] == [
        ('inventario', 1), ('verifica_elettrica', 1)]
    ver = _q(app, "SELECT a.import_id FROM verifiche v "
                  "JOIN apparecchi a ON a.id = v.apparecchio_id")
    assert len(ver) == 1 and ver[0]['import_id'] == rec[0]['id']


def test_coda_piena_lascia_il_messaggio_non_letto(app, amb, ia, invii, monkeypatch):
    from import_email import RIPROVA
    risposte = iter([True])
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: next(risposte, False))
    ia.per_file = {'verifiche.csv': _ric(amb, 'verifica_elettrica'),
                   'inventario.csv': _ric(amb, 'inventario')}
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('verifiche.csv', CSV_VERIFICHE),
                                                       ('inventario.csv', _csv(100))])})
    assert _elabora(app, casella, b'1') == RIPROVA
    assert _n_import(app) == 1
    testo = _riepilogo(invii)
    assert 'File: verifiche.csv\n  Esito: rimandato' in testo


def test_messaggio_ripreso_non_duplica(app, amb, ia, invii, monkeypatch):
    from import_email import FATTO
    originale = coda_import.prenota
    risposte = iter([True])
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: next(risposte, False))
    ia.per_file = {'verifiche.csv': _ric(amb, 'verifica_elettrica'),
                   'inventario.csv': _ric(amb, 'inventario')}
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('verifiche.csv', CSV_VERIFICHE),
                                                       ('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1')
    monkeypatch.setattr(coda_import, 'prenota', originale)
    assert _elabora(app, casella, b'1') == FATTO
    assert _n_import(app) == 2
    assert 'File: inventario.csv\n  Esito: gia ricevuto' in _riepilogo(invii)


def test_conferma_al_mittente_va_all_indirizzo_in_anagrafica(app, amb, ia, invii):
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio('"T" <TECNICO@DITTA.IT>',
                                             [('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1')
    destinatari = [d for d, _, _ in invii]
    assert destinatari == ['sa@x.it', 'tecnico@ditta.it']
    conferma = invii[-1][2]
    assert 'inventario.csv: importato in Ospedale Alfa' in conferma
    assert 'Motivo' not in conferma


def test_multi_struttura_non_piu_sospesa(app, amb, ia, invii, monkeypatch):
    import email_monitor
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inventario.csv', _csv(100))])})
    app.config['APP_CONFIG'].update({'imap_enabled': True, 'imap_account': 'import@x.it',
                                     'imap_server': 'imap.x.it', 'imap_password': 'p'})
    monkeypatch.setattr(email_monitor.imaplib, 'IMAP4_SSL', lambda *a, **k: casella)
    email_monitor.check_all_emails(app)
    assert _n_import(app) == 1 and casella.letti == [b'1']


def test_single_struttura_mittente_sconosciuto_usa_il_vecchio_flusso(
        app, amb, ia, invii, monkeypatch):
    import email_monitor
    from models import execute
    with app.app_context():
        execute("UPDATE strutture SET attiva = 0 WHERE id = ?", (amb['beta'],))
    casella = CasellaFinta({b'1': _messaggio('ignoto@altrove.it',
                                             [('verbale.pdf', b'%PDF-1.4 finto')])})
    app.config['APP_CONFIG'].update({'imap_enabled': True, 'imap_account': 'import@x.it',
                                     'imap_server': 'imap.x.it', 'imap_password': 'p'})
    monkeypatch.setattr(email_monitor.imaplib, 'IMAP4_SSL', lambda *a, **k: casella)
    chiamate = []
    monkeypatch.setattr(email_monitor, '_process_email', lambda *a, **k: chiamate.append(a))
    email_monitor.check_all_emails(app)
    assert len(chiamate) == 1 and casella.letti == [b'1']
    assert _n_import(app) == 0 and invii == []
    assert _q(app, "SELECT 1 FROM log_attivita "
                   "WHERE azione = 'email_mittente_rifiutato'") == []


def test_single_struttura_mittente_ammesso_salta_il_riconoscimento_della_struttura(
        app, amb, ia, invii):
    ia.predefinito = _ric(amb, 'inventario', struttura='beta', divisione='a1')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1', struttura_fissa=amb['alfa'])
    rec = _q(app, "SELECT struttura_id, divisione_id, conferma_automatica "
                  "FROM import_history")
    assert rec == [{'struttura_id': amb['alfa'], 'divisione_id': amb['a1'],
                    'conferma_automatica': 1}]


def test_eccezione_su_un_file_non_ferma_gli_altri(app, amb, ia, invii, monkeypatch):
    import import_email
    from import_email import FATTO
    originale = import_email.importa_file

    def _importa(fr, ctx, inventari):
        if fr.allegato.filename == 'a.csv':
            raise RuntimeError('guasto imprevisto')
        return originale(fr, ctx, inventari)
    monkeypatch.setattr(import_email, 'importa_file', _importa)
    ia.predefinito = _ric(amb, 'inventario', sicurezza='media')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('a.csv', _csv(1)),
                                                       ('b.csv', _csv(2))])})
    assert _elabora(app, casella, b'1') == FATTO
    assert _n_import(app) == 1
    testo = _riepilogo(invii)
    assert 'File: a.csv\n  Esito: fallito' in testo and 'guasto' not in testo


def test_nome_codificato_con_virgola_riconosce_il_tecnico(app, amb, ia, invii):
    from import_email import FATTO
    ia.predefinito = _ric(amb, 'inventario', sicurezza='media')
    grezzo = _messaggio('segnaposto@x.it', [('a.csv', _csv(1))]).replace(
        b'From: segnaposto@x.it',
        b'From: =?utf-8?q?Rossi=2C_Mario?= <tecnico@ditta.it>')
    casella = CasellaFinta({b'1': grezzo})
    assert _elabora(app, casella, b'1') == FATTO
    assert _n_import(app) == 1
    assert _q(app, "SELECT 1 FROM log_attivita "
                   "WHERE azione = 'email_mittente_rifiutato'") == []


def test_admin_non_importa_in_un_altra_struttura(app, amb, ia, invii):
    from models import execute
    with app.app_context():
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
                "primo_accesso) VALUES ('admin@alfa.it','x','Ada','Admin','admin',?,0)",
                (amb['alfa'],))
    ia.predefinito = _ric(amb, 'inventario', struttura='beta', divisione='b1')
    casella = CasellaFinta({b'1': _messaggio('admin@alfa.it', [('a.csv', _csv(1))])})
    _elabora(app, casella, b'1')
    assert _q(app, "SELECT struttura_id FROM import_history") == [{'struttura_id': None}]
    assert _q(app, "SELECT 1 FROM apparecchi WHERE struttura_id = ?", (amb['beta'],)) == []
    assert ia.analisi == []


def test_riprova_lascia_il_messaggio_non_letto(app, amb, ia, invii, monkeypatch):
    import email_monitor
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: False)
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inventario.csv', _csv(100))])})
    app.config['APP_CONFIG'].update({'imap_enabled': True, 'imap_account': 'import@x.it',
                                     'imap_server': 'imap.x.it', 'imap_password': 'p'})
    monkeypatch.setattr(email_monitor.imaplib, 'IMAP4_SSL', lambda *a, **k: casella)
    email_monitor.check_all_emails(app)
    assert casella.letti == [] and _n_import(app) == 0


def test_single_struttura_chiave_solo_nella_struttura_importa(app, amb, ia, invii):
    """La chiave IA solo in strutture_config basta, come al cancello della casella."""
    from import_email import FATTO
    from models import execute, set_struttura_config
    app.config['APP_CONFIG']['default_anthropic_api_key'] = ''
    app.config['APP_CONFIG'].pop('anthropic_api_key', None)
    with app.app_context():
        set_struttura_config(amb['alfa'], 'anthropic_api_key', 'chiave-di-struttura-test')
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
                "primo_accesso) VALUES ('admin@alfa.it','x','Ada','Admin','admin',?,0)",
                (amb['alfa'],))
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio('admin@alfa.it', [('a.csv', _csv(1))])})
    assert _elabora(app, casella, b'1', struttura_fissa=amb['alfa']) == FATTO
    assert _q(app, "SELECT struttura_id FROM import_history") == [
        {'struttura_id': amb['alfa']}]


def _rimbalzo(**intestazioni):
    msg = EmailMessage()
    msg['From'] = intestazioni.pop('da', 'MAILER-DAEMON@posta.it')
    msg['To'] = 'import@custode.it'
    msg['Subject'] = 'Undelivered Mail Returned to Sender'
    for nome, valore in intestazioni.items():
        msg[nome.replace('_', '-')] = valore
    msg.set_content('Consegna non riuscita.')
    msg.add_attachment(_csv(7), maintype='application', subtype='octet-stream',
                       filename='a.csv')
    return msg.as_bytes()


@pytest.mark.parametrize('intestazioni', [
    {},
    {'da': 'postmaster@posta.it'},
    {'da': 'ignoto@altrove.it', 'Auto_Submitted': 'auto-replied'},
    {'da': 'ignoto@altrove.it', 'Return_Path': '<>'},
    {'da': 'ignoto@altrove.it', 'X_Autoreply': 'yes'},
    {'da': 'ignoto@altrove.it', 'X_Autorespond': 'yes'},
    {'da': 'ignoto@altrove.it', 'Precedence': 'bulk'},
    {'da': 'ignoto@altrove.it', 'Precedence': 'auto_reply'},
])
def test_messaggio_automatico_non_produce_riepilogo(app, amb, ia, invii, intestazioni):
    """Un rimbalzo del riepilogo non deve generare un altro riepilogo (ciclo di posta)."""
    from import_email import FATTO
    casella = CasellaFinta({b'1': _rimbalzo(**intestazioni)})
    assert _elabora(app, casella, b'1') == FATTO
    assert invii == [] and _n_import(app) == 0 and ia.riconoscimenti == 0
    log = _q(app, "SELECT * FROM log_attivita WHERE azione = 'email_mittente_rifiutato'")
    assert len(log) == 1


def test_auto_submitted_no_resta_un_messaggio_normale(app, amb, ia, invii):
    from import_email import FATTO
    casella = CasellaFinta({b'1': _rimbalzo(da='ignoto@altrove.it', Auto_Submitted='no')})
    assert _elabora(app, casella, b'1') == FATTO
    assert [d for d, _, _ in invii] == ['sa@x.it']


def test_mittente_sconosciuto_senza_allegati_non_produce_riepilogo(app, amb, ia, invii):
    from import_email import FATTO
    casella = CasellaFinta({b'1': _messaggio('ignoto@altrove.it', [])})
    assert _elabora(app, casella, b'1') == FATTO
    assert invii == []
    log = _q(app, "SELECT * FROM log_attivita WHERE azione = 'email_mittente_rifiutato'")
    assert len(log) == 1 and 'ignoto@altrove.it' in log[0]['dettagli']


def test_mittente_sconosciuto_con_solo_allegati_non_importabili_non_produce_riepilogo(
        app, amb, ia, invii):
    from import_email import FATTO
    casella = CasellaFinta({b'1': _messaggio('ignoto@altrove.it',
                                             [('note.txt', b'testo qualsiasi')])})
    assert _elabora(app, casella, b'1') == FATTO
    assert invii == []


# ---------------------------------------------------------------------------
# 3.0.3: apparecchi della divisione non presenti nell'inventario
# ---------------------------------------------------------------------------

def _apparecchio_in(app, divisione_id, struttura_id, matricola):
    from models import execute
    with app.app_context():
        return execute(
            "INSERT INTO apparecchi (divisione_id, struttura_id, matricola, marca, modello) "
            "VALUES (?, ?, ?, 'ACME', 'Z9')", (divisione_id, struttura_id, matricola)
        ).lastrowid


def test_inventario_segnala_apparecchi_assenti(app, amb, ia, invii):
    _apparecchio_in(app, amb['a1'], amb['alfa'], 'N-100')
    assente = _apparecchio_in(app, amb['a1'], amb['alfa'], 'VECCHIO-777')
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1')
    riepilogo = _riepilogo(invii)
    assert "non presenti nell'inventario" in riepilogo
    assert 'VECCHIO-777' in riepilogo and f'/apparecchi/{assente}' in riepilogo
    conferma = [c for d, _, c in invii if d == 'tecnico@ditta.it'][-1]
    assert 'VECCHIO-777' in conferma
    # N-100 abbinato e N-101 appena inserito dall'import: non segnalati.
    sezione = riepilogo[riepilogo.index("non presenti nell'inventario"):]
    assert 'N-100' not in sezione and 'N-101' not in sezione
    # Nessuna scheda cambia stato.
    assert _q(app, "SELECT stato FROM apparecchi WHERE id = ?",
              (assente,))[0]['stato'] == 'funzionante'


PRIMA_META = [{'marca': 'ACME', 'modello': 'Z9',
               'matricola': 'META-1111'}]
SECONDA_META = [{'marca': 'ACME', 'modello': 'Z9',
                 'matricola': 'META-2222'}]


def _divisione_spezzata(app, amb):
    """A1 con due apparecchi presenti in due file diversi e uno assente."""
    for matricola in ('META-1111', 'META-2222', 'VECCHIO-777'):
        _apparecchio_in(app, amb['a1'], amb['alfa'], matricola)


def test_due_inventari_stessa_divisione_una_segnalazione(app, amb, ia, invii):
    _divisione_spezzata(app, amb)
    ia.predefinito = _ric(amb, 'inventario')
    ia.inventari = [PRIMA_META, SECONDA_META]
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inv1.csv', _csv(100)),
                                                       ('inv2.csv', _csv(200))])})
    _elabora(app, casella, b'1')
    riepilogo = _riepilogo(invii)
    assert riepilogo.count('VECCHIO-777') == 1
    # Ognuno dei due e' nell'altro file: l'unione non li segnala.
    assert 'META-1111' not in riepilogo and 'META-2222' not in riepilogo


def test_inventario_rimandato_niente_segnalazione_poi_unione(app, amb, ia, invii,
                                                            monkeypatch):
    from import_email import FATTO, RIPROVA
    _divisione_spezzata(app, amb)
    originale = coda_import.prenota
    risposte = iter([True])
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: next(risposte, False))
    ia.predefinito = _ric(amb, 'inventario')
    ia.inventari = [PRIMA_META, SECONDA_META]
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inv1.csv', _csv(100)),
                                                       ('inv2.csv', _csv(200))])})
    # Primo giro: il secondo file resta in coda, l'unione e' incompleta.
    assert _elabora(app, casella, b'1') == RIPROVA
    assert "non presenti nell'inventario" not in _riepilogo(invii)
    # Secondo giro: il primo file e' gia' ricevuto ma conta nell'unione.
    monkeypatch.setattr(coda_import, 'prenota', originale)
    assert _elabora(app, casella, b'1') == FATTO
    riepilogo = _riepilogo(invii)
    assert riepilogo.count('VECCHIO-777') == 1
    assert 'META-1111' not in riepilogo and 'META-2222' not in riepilogo


def test_inventario_da_assegnare_senza_segnalazione(app, amb, ia, invii):
    _apparecchio_in(app, amb['a1'], amb['alfa'], 'VECCHIO-777')
    ia.predefinito = _ric(amb, 'inventario', sicurezza='bassa')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1')
    assert "non presenti nell'inventario" not in _riepilogo(invii)


def test_errore_nella_segnalazione_non_ferma_il_riepilogo(app, amb, ia, invii, monkeypatch):
    import inventario_assenti

    def _rotto(*a, **k):
        raise RuntimeError('rotto')
    monkeypatch.setattr(inventario_assenti, 'calcola', _rotto)
    _apparecchio_in(app, amb['a1'], amb['alfa'], 'VECCHIO-777')
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio(TECNICO, [('inventario.csv', _csv(100))])})
    _elabora(app, casella, b'1')
    assert 'Esito: importato' in _riepilogo(invii)
