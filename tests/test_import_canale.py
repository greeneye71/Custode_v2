"""Cuore condiviso dell'import automatico fra mail e Telegram (3.1.0).

`elabora_allegati` riceve gli allegati e un contesto: il canale finisce nel
record, ogni voce nata da un allegato porta l'hash del file, e con
`chiedi_divisione` un inventario con la divisione incerta aspetta la scelta
del mittente invece di andare in analisi. IA e SMTP sempre finti.
"""
import hashlib
import sqlite3

import pytest

import ai_service
import coda_import
import posta
from riconoscimento_struttura import Riconoscimento
from telegram_finta import contesto
from test_import_email_messaggio import CasellaFinta, IAFinta, _messaggio

TECNICO = 'tecnico@ditta.it'


def _csv(n):
    return (f"Ospedale Alfa - Reparto A1 - elenco {n}\n"
            "descrizione,marca,modello,matricola\n"
            f"Pulsossimetro,ACME,P1,N-{n}\n").encode('utf-8')


CSV_VERIFICHE = (b"Ospedale Alfa - Verifiche di sicurezza elettrica\n"
                 b"matricola,data,esito\nN-100,2026-01-10,positivo\n")


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


@pytest.fixture
def invii(monkeypatch):
    registro = []

    def _invia(cfg, destinatario, msg):
        registro.append((destinatario, msg['Subject']))
        return True
    monkeypatch.setattr(posta, 'invia', _invia)
    return registro


@pytest.fixture
def amb(app):
    from models import execute
    app.config['APP_CONFIG'].update({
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
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('sa@x.it','x','Sara','Super','superadmin',0)")
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tecnico@ditta.it','x','Tino','Tecnico','tecnico',0)").lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                (tec, alfa))
    yield {'alfa': alfa, 'a1': a1, 'a2': a2, 'tec': tec}
    coda_import.azzera()


def _ric(amb, tipo, sicurezza='alta', divisione='a1'):
    return {'struttura_id': amb['alfa'],
            'divisione_id': amb[divisione] if divisione else None,
            'sicurezza': sicurezza, 'motivo': 'intestazione', 'tipo': tipo}


def _allegato(nome, dati):
    from import_email import AllegatoEmail
    return AllegatoEmail(nome, dati, nome.rsplit('.', 1)[1],
                         hashlib.sha256(dati).hexdigest())


def _elabora(app, allegati, **opzioni):
    from import_email import elabora_allegati
    ctx = contesto(app, TECNICO, **opzioni)
    with app.app_context():
        return elabora_allegati([_allegato(n, d) for n, d in allegati], [], ctx)


def _record(app, import_id):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM import_history WHERE id = ?",
                                 (import_id,)).fetchone())
    finally:
        conn.close()


# ---------------------------------------------------------------------------


def test_elabora_allegati_scrive_canale_e_account(app, amb, ia):
    from import_email import FATTO
    ia.predefinito = _ric(amb, 'inventario')
    voci, esito = _elabora(app, [('inv.csv', _csv(1))])
    assert esito == FATTO
    (voce,) = voci
    assert voce.esito == 'importato'
    rec = _record(app, voce.import_id)
    assert rec['canale'] == 'telegram' and rec['email_subject'] == 'Telegram'
    assert rec['email_from'] == 'tecnico@ditta.it'
    assert rec['imported_by'] == amb['tec']


def test_mail_lascia_canale_null(app, amb, ia, invii):
    from import_email import FATTO, elabora_messaggio
    ia.predefinito = _ric(amb, 'inventario')
    casella = CasellaFinta({b'1': _messaggio('"Tino" <tecnico@ditta.it>',
                                             [('inv.csv', _csv(1))])})
    with app.app_context():
        assert elabora_messaggio(casella, b'1', app.config['APP_CONFIG']) == FATTO
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        (rec,) = [dict(r) for r in conn.execute("SELECT * FROM import_history")]
    finally:
        conn.close()
    assert rec['canale'] is None
    assert rec['email_subject'] == 'Documenti'


def test_ogni_voce_porta_l_hash(app, amb, ia, monkeypatch):
    import import_email
    ia.predefinito = _ric(amb, 'inventario')
    dati = {'buono.csv': _csv(1), 'doppio.csv': _csv(1),
            'illeggibile.csv': _csv(2), 'rotto.csv': _csv(3)}

    originale_riconosci = import_email.riconosci_file

    def riconosci(allegato, ctx):
        if allegato.filename == 'illeggibile.csv':
            raise RuntimeError('riconoscimento finto non riuscito')
        return originale_riconosci(allegato, ctx)
    monkeypatch.setattr(import_email, 'riconosci_file', riconosci)

    originale_importa = import_email._importa

    def importa(fr, ctx, inventari_confermati):
        if fr.allegato.filename == 'rotto.csv':
            raise RuntimeError('import finto non riuscito')
        return originale_importa(fr, ctx, inventari_confermati)
    monkeypatch.setattr(import_email, '_importa', importa)

    voci, _ = _elabora(app, list(dati.items()))
    per_nome = {v.filename: v for v in voci}
    assert per_nome['buono.csv'].esito == 'importato'
    assert per_nome['doppio.csv'].esito == 'gia_ricevuto'
    assert per_nome['illeggibile.csv'].esito == 'fallito'
    assert per_nome['rotto.csv'].esito == 'fallito'
    assert all(v.hash_sha256 == hashlib.sha256(dati[v.filename]).hexdigest()
               for v in voci)

    # Secondo giro: lo stesso file e' "gia' ricevuto" per l'import precedente,
    # e con la coda piena i nuovi file sono rimandati; tutti con l'hash.
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: False)
    nuovi = {'buono.csv': _csv(1), 'nuovo.csv': _csv(4), 'altro.csv': _csv(5)}
    voci, esito = _elabora(app, list(nuovi.items()))
    assert esito == import_email.RIPROVA
    assert sorted(v.esito for v in voci) == ['gia_ricevuto', 'rimandato', 'rimandato']
    assert all(v.hash_sha256 == hashlib.sha256(nuovi[v.filename]).hexdigest()
               for v in voci)


def test_struttura_incerta_chiede_la_struttura(app, amb, ia):
    ia.predefinito = _ric(amb, 'inventario', sicurezza='media')
    (voce,), _ = _elabora(app, [('inv.csv', _csv(1))])
    assert voce.esito == 'da_confermare'
    assert voce.scelta == 'struttura'
    rec = _record(app, voce.import_id)
    assert rec['struttura_id'] is None
    assert ia.analisi == []


def test_inventario_divisione_incerta_chiede_la_divisione_senza_analisi(app, amb, ia,
                                                                         monkeypatch):
    from import_email import NOTA_ATTESA_DIVISIONE
    prenotazioni = []
    monkeypatch.setattr(coda_import, 'prenota',
                        lambda *a, **k: prenotazioni.append(a) or True)
    # Struttura certa, divisione null: alfa ha A1 e A2, quindi divisione None.
    ia.predefinito = _ric(amb, 'inventario', divisione=None)
    (voce,), _ = _elabora(app, [('inv.csv', _csv(1))])
    assert voce.esito == 'da_confermare'
    assert voce.scelta == 'divisione' and ia.analisi == []
    assert voce.nota == NOTA_ATTESA_DIVISIONE
    assert prenotazioni == []
    rec = _record(app, voce.import_id)
    assert rec['stato'] == 'pending' and rec['divisione_id'] is None
    assert rec['struttura_id'] == amb['alfa']
    assert rec['errori_dettaglio'] == NOTA_ATTESA_DIVISIONE
    assert rec['filepath'].startswith(f"strutture/{amb['alfa']}/import/")
    assert rec['canale'] == 'telegram'


def test_mail_con_divisione_incerta_analizza_come_oggi(app, amb, ia):
    ia.predefinito = _ric(amb, 'inventario', divisione=None)
    (voce,), _ = _elabora(app, [('inv.csv', _csv(1))], canale=None,
                          chiedi_divisione=False)
    assert ia.analisi == ['inventario']
    assert voce.scelta is None
    assert _record(app, voce.import_id)['canale'] is None


@pytest.mark.parametrize('canale', ['telegram', None])
def test_assenti_con_un_inventario_in_attesa_di_scelta(app, amb, ia, canale):
    """Telegram: un inventario in attesa della scelta rende l'unione
    incompleta, niente segnalazione. Mail: il file da assegnare aspetta il
    superadmin, la segnalazione resta quella di oggi."""
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    try:
        conn.execute("INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,"
                     "modello,stato) VALUES (?,?,'VECCHIO-777','ACME','Z9','funzionante')",
                     (amb['a1'], amb['alfa']))
        conn.commit()
    finally:
        conn.close()
    ia.per_file = {'a.csv': _ric(amb, 'inventario'),
                   'b.csv': _ric(amb, 'inventario', sicurezza='media')}
    voci, _ = _elabora(app, [('a.csv', _csv(1)), ('b.csv', _csv(2))], canale=canale,
                       chiedi_divisione=canale is not None)
    a = next(v for v in voci if v.filename == 'a.csv')
    b = next(v for v in voci if v.filename == 'b.csv')
    assert a.esito == 'importato' and b.scelta == 'struttura'
    if canale is None:
        assert a.assenti is not None and not a.assenti.vuota
    else:
        assert a.assenti is None


def test_verifica_con_divisione_incerta_non_chiede(app, amb, ia):
    ia.predefinito = _ric(amb, 'verifica_elettrica', divisione=None)
    (voce,), _ = _elabora(app, [('verifiche.csv', CSV_VERIFICHE)])
    assert ia.analisi == ['verifica_elettrica']
    assert voce.scelta is None


def test_scelta_mittente_round_trip():
    r = Riconoscimento(1, 2, 'alta', 'alta', 'inventario', 'm', {}, scelta_mittente=True)
    assert Riconoscimento.da_json(r.in_json()) == r
    assert Riconoscimento.da_json('{"scelta_mittente": "si"}').scelta_mittente is False
    assert Riconoscimento.da_json('{"scelta_mittente": 1}').scelta_mittente is False
    assert Riconoscimento.da_json(Riconoscimento(
        1, 2, 'alta', 'alta', 'inventario', 'm', {}).in_json()).scelta_mittente is False


# --- Riepilogo e anteprima con il canale (Task 3) ---------------------------

from test_attesa_inventario import (  # noqa: E402
    _attesa, _inventario, _lancia, amb as amb_attesa)


def test_controlla_attese_porta_il_canale(app, amb_attesa, monkeypatch):
    import import_email
    from models import execute
    from riepilogo_import_email import componi_riepilogo
    raccolti = []
    monkeypatch.setattr(import_email, 'invia_riepiloghi',
                        lambda config, conn, r, indirizzo: raccolti.append(r))
    iid = _attesa(app, amb_attesa)
    with app.app_context():
        execute("UPDATE import_history SET canale = 'telegram' WHERE id = ?", (iid,))
    _inventario(app, amb_attesa)
    riepiloghi = _lancia(app, amb_attesa, 1)
    assert riepiloghi[0].canale == 'telegram' and raccolti[0].canale == 'telegram'
    assert componi_riepilogo(raccolti[0])[0].startswith('[Custode] Import da Telegram')


def test_anteprima_mostra_il_canale(client, app, amb_attesa):
    from models import execute
    from werkzeug.security import generate_password_hash
    iid = _attesa(app, amb_attesa)
    with app.app_context():
        execute("UPDATE import_history SET canale = 'telegram', stato = 'completed' "
                "WHERE id = ?", (iid,))
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('sup@x.it',?,'S','S','superadmin',0)",
                (generate_password_hash('Passw0rd!'),))
    client.post('/login', data={'email': 'sup@x.it', 'password': 'Passw0rd!'})
    r = client.get(f'/import/{iid}/preview')
    assert r.status_code == 200 and 'Telegram' in r.get_data(as_text=True)
