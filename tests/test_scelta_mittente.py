"""Destinazione scelta dal mittente su Telegram e nuova analisi (3.1.0).

`applica_scelta` porta un import Telegram nella struttura (e divisione)
scelta con i bottoni, `rianalizza` ne fa l'analisi a nome del mittente.
`avvia_analisi_email` non avvia mai un inventario senza divisione. IA e
coda finte: nessuna chiamata esce dal processo.
"""
import hashlib
import sqlite3
from datetime import datetime, timedelta

import pytest

import ai_service
import coda_import
from riconoscimento_struttura import Riconoscimento
from telegram_finta import contesto
from test_import_email_messaggio import IAFinta

TECNICO = 'tecnico@ditta.it'

CSV = ("Ospedale Alfa - elenco\n"
       "descrizione,marca,modello,matricola\n"
       "Pulsossimetro,ACME,P1,N-1\n").encode('utf-8')
CSV_VERIFICHE = (b"Ospedale Alfa - Verifiche di sicurezza elettrica\n"
                 b"matricola,data,esito\nN-100,2026-01-10,positivo\n")


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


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
        beta = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Clinica Beta','BETA',1)").lastrowid
        b1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('B1','B1',?)",
                     (beta,)).lastrowid
        sa = execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                     "VALUES ('sa@x.it','x','Sara','Super','superadmin',0)").lastrowid
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tecnico@ditta.it','x','Tino','Tecnico','tecnico',0)").lastrowid
        for s in (alfa, beta):
            execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                    (tec, s))
    yield {'alfa': alfa, 'a1': a1, 'a2': a2, 'beta': beta, 'b1': b1, 'tec': tec, 'sa': sa}
    coda_import.azzera()


def _ric(amb, tipo='inventario', sicurezza='alta', divisione='a1'):
    return {'struttura_id': amb['alfa'],
            'divisione_id': amb[divisione] if divisione else None,
            'sicurezza': sicurezza, 'motivo': 'intestazione', 'tipo': tipo}


def _invio(app, nome='inv.csv', dati=CSV, **opzioni):
    """Un file inviato dal tecnico; restituisce la sua voce."""
    from import_email import AllegatoEmail, elabora_allegati
    ctx = contesto(app, TECNICO, **opzioni)
    allegato = AllegatoEmail(nome, dati, nome.rsplit('.', 1)[1],
                             hashlib.sha256(dati).hexdigest())
    with app.app_context():
        (voce,), _ = elabora_allegati([allegato], [], ctx)
    return voce


def _da_assegnare(app, amb, ia, **opzioni):
    ia.predefinito = _ric(amb, sicurezza='media')
    voce = _invio(app, **opzioni)
    assert voce.scelta == 'struttura'
    return voce.import_id


def _in_attesa_divisione(app, amb, ia):
    ia.predefinito = _ric(amb, divisione=None)
    voce = _invio(app)
    assert voce.scelta == 'divisione'
    return voce.import_id


def _q(app, sql, params=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _rec(app, iid):
    return _q(app, "SELECT * FROM import_history WHERE id = ?", (iid,))[0]


def _log_assegnati(app):
    return _q(app, "SELECT * FROM log_attivita WHERE azione = 'import_assegnato'")


def _applica(app, *args, **kwargs):
    from import_email import applica_scelta
    with app.app_context():
        return applica_scelta(*args, **kwargs)


def _rifiutata(app, amb, iid, *args, **kwargs):
    """La scelta e' rifiutata e il record resta com'era."""
    from import_email import SceltaNonValida
    prima = _rec(app, iid)
    with pytest.raises(SceltaNonValida, match='Scelta non più valida.'):
        _applica(app, iid, *args, **kwargs)
    assert _rec(app, iid) == prima


def _rianalizza(app, iid):
    from import_email import rianalizza
    ctx = contesto(app, TECNICO)
    with app.app_context():
        return rianalizza(iid, ctx)


# ---------------------------------------------------------------------------


def test_scelta_struttura_e_rianalisi_si_conferma_da_sola(app, amb, ia):
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    rec = _rec(app, iid)
    assert rec['struttura_id'] == amb['alfa'] and rec['divisione_id'] == amb['a1']
    assert 'email_senza_struttura' not in rec['filepath']
    ric = Riconoscimento.da_json(rec['riconoscimento'])
    assert ric.scelta_mittente
    assert (ric.struttura_id, ric.divisione_id) == (amb['alfa'], amb['a1'])
    assert (ric.sicurezza_struttura, ric.sicurezza_divisione) == ('alta', 'alta')
    assert ric.tipo == 'inventario' and ric.motivo == 'intestazione'
    assert ia.analisi == []

    voce = _rianalizza(app, iid)
    assert voce.esito == 'importato' and voce.scelta_mittente
    assert voce.import_id == iid
    assert voce.hash_sha256 == hashlib.sha256(CSV).hexdigest()
    assert ia.analisi == ['inventario']
    rec_dopo = _rec(app, iid)
    assert rec_dopo['conferma_automatica'] == 1 and rec_dopo['completed_at'] is not None
    assert coda_import.stato() == (0, {})


def test_scelta_fuori_perimetro_rifiutata(app, amb, ia):
    from models import execute
    iid = _da_assegnare(app, amb, ia)
    with app.app_context():
        execute("DELETE FROM tecnici_strutture WHERE tecnico_id = ? AND struttura_id = ?",
                (amb['tec'], amb['beta']))
    _rifiutata(app, amb, iid, amb['tec'], amb['beta'], amb['b1'])


def test_scelta_di_un_altro_utente_rifiutata(app, amb, ia):
    iid = _da_assegnare(app, amb, ia)
    _rifiutata(app, amb, iid, amb['sa'], amb['alfa'], amb['a1'])


def test_scelta_di_un_tecnico_non_piu_ammesso_rifiutata(app, amb, ia):
    from models import execute
    iid = _da_assegnare(app, amb, ia)
    with app.app_context():
        execute("UPDATE utenti SET ruolo = 'utente' WHERE id = ?", (amb['tec'],))
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['a1'])


def test_scelta_dopo_24_ore_rifiutata(app, amb, ia):
    iid = _da_assegnare(app, amb, ia)
    creato = datetime.strptime(_rec(app, iid)['created_at'], '%Y-%m-%d %H:%M:%S')
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['a1'],
               adesso=creato + timedelta(hours=25))
    # Entro le 24 ore la stessa scelta passa.
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'],
             adesso=creato + timedelta(hours=23))
    assert _rec(app, iid)['struttura_id'] == amb['alfa']


def test_scelta_su_import_gia_assegnato_rifiutata(app, amb, ia):
    from import_email import assegna_struttura
    iid = _da_assegnare(app, amb, ia)
    with app.app_context():
        assegna_struttura(iid, amb['alfa'], amb['a1'], attore_id=amb['sa'])
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['a1'])
    _rifiutata(app, amb, iid, amb['tec'], amb['beta'], amb['b1'])


def test_divisione_di_altra_struttura_rifiutata(app, amb, ia):
    iid = _da_assegnare(app, amb, ia)
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['b1'])


def test_import_da_mail_non_accetta_scelte(app, amb, ia):
    iid = _da_assegnare(app, amb, ia, canale=None, chiedi_divisione=False)
    assert _rec(app, iid)['canale'] is None
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['a1'])


def test_import_annullato_non_accetta_scelte(app, amb, ia):
    from models import execute
    iid = _da_assegnare(app, amb, ia)
    with app.app_context():
        execute("UPDATE import_history SET annullato_il = datetime('now') WHERE id = ?",
                (iid,))
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['a1'])


def test_scelta_ripetuta_e_idempotente(app, amb, ia):
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    dopo_la_prima = _rec(app, iid)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    assert _rec(app, iid) == dopo_la_prima
    assert len(_log_assegnati(app)) == 1
    # Una scelta diversa, invece, non vale piu'.
    _rifiutata(app, amb, iid, amb['tec'], amb['alfa'], amb['a2'])


def test_divisione_per_inventario_in_attesa(app, amb, ia):
    from import_email import NOTA_ATTESA_DIVISIONE
    iid = _in_attesa_divisione(app, amb, ia)
    assert _rec(app, iid)['errori_dettaglio'] == NOTA_ATTESA_DIVISIONE
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a2'])
    rec = _rec(app, iid)
    assert rec['divisione_id'] == amb['a2'] and rec['stato'] == 'pending'
    assert rec['errori_dettaglio'] != NOTA_ATTESA_DIVISIONE
    ric = Riconoscimento.da_json(rec['riconoscimento'])
    assert ric.scelta_mittente and ric.divisione_id == amb['a2'] and ric.tutto_alto()
    (log,) = _log_assegnati(app)
    assert log['dettagli'] == 'inv.csv: divisione A2 scelta dal mittente'
    assert log['utente_id'] == amb['tec'] and log['struttura_id'] == amb['alfa']
    assert ia.analisi == []

    # Callback riconsegnata: nulla cambia.
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a2'])
    assert len(_log_assegnati(app)) == 1

    voce = _rianalizza(app, iid)
    assert ia.analisi == ['inventario']
    assert voce.esito == 'importato' and voce.scelta_mittente
    assert voce.divisione_nome == 'A2'
    assert _rec(app, iid)['divisione_id'] == amb['a2']


def test_divisioni_da_chiedere(app, amb, ia):
    from import_email import SceltaNonValida, divisioni_da_chiedere
    iid = _in_attesa_divisione(app, amb, ia)
    with app.app_context():
        assert divisioni_da_chiedere(iid, amb['tec'], amb['alfa']) == [
            (amb['a1'], 'A1'), (amb['a2'], 'A2')]
        with pytest.raises(SceltaNonValida):
            divisioni_da_chiedere(iid, amb['sa'], amb['alfa'])
        with pytest.raises(SceltaNonValida):
            divisioni_da_chiedere(iid, amb['tec'], amb['beta'])
    with pytest.raises(SceltaNonValida):
        _applica(app, iid, amb['tec'], amb['alfa'], None)

    # Da assegnare: le divisioni della struttura scelta; una sola => nessuna.
    da_assegnare = _da_assegnare(app, amb, ia, nome='altro.csv', dati=CSV + b'x\n')
    with app.app_context():
        assert divisioni_da_chiedere(da_assegnare, amb['tec'], amb['alfa']) == [
            (amb['a1'], 'A1'), (amb['a2'], 'A2')]
        assert divisioni_da_chiedere(da_assegnare, amb['tec'], amb['beta']) == []
    # Divisione unica: si usa quella.
    _applica(app, da_assegnare, amb['tec'], amb['beta'], None)
    rec = _rec(app, da_assegnare)
    assert (rec['struttura_id'], rec['divisione_id']) == (amb['beta'], amb['b1'])
    # Callback della struttura riconsegnata dopo la scelta: nulla da chiedere,
    # e la stessa scelta non fa nulla.
    with app.app_context():
        assert divisioni_da_chiedere(da_assegnare, amb['tec'], amb['beta']) == []
        with pytest.raises(SceltaNonValida):
            divisioni_da_chiedere(da_assegnare, amb['tec'], amb['alfa'])
    _applica(app, da_assegnare, amb['tec'], amb['beta'], None)
    assert _rec(app, da_assegnare) == rec


def test_divisioni_da_chiedere_vuote_se_non_inventario(app, amb, ia):
    from import_email import divisioni_da_chiedere
    ia.predefinito = _ric(amb, tipo='verifica_elettrica', sicurezza='media')
    voce = _invio(app, nome='verifiche.csv', dati=CSV_VERIFICHE)
    with app.app_context():
        assert divisioni_da_chiedere(voce.import_id, amb['tec'], amb['alfa']) == []
    # Una verifica senza divisione resta senza divisione.
    _applica(app, voce.import_id, amb['tec'], amb['alfa'], None)
    rec = _rec(app, voce.import_id)
    assert rec['struttura_id'] == amb['alfa'] and rec['divisione_id'] is None
    ric = Riconoscimento.da_json(rec['riconoscimento'])
    assert ric.scelta_mittente and ric.sicurezza_divisione == 'bassa'


def test_rianalisi_con_coda_piena_lascia_il_record_fermo(app, amb, ia, monkeypatch):
    from import_email import CodaPiena
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    prima = _rec(app, iid)
    monkeypatch.setattr(coda_import, 'prenota', lambda *a: False)
    with pytest.raises(CodaPiena):
        _rianalizza(app, iid)
    rec = _rec(app, iid)
    assert rec['stato'] == 'pending' and rec == prima
    assert ia.analisi == []


def test_rianalisi_con_ia_non_pronta_resta_da_confermare(app, amb, ia):
    from ai_service import MESSAGGIO_PRINCIPALE_NON_CONSENTITO
    from models import execute
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    with app.app_context():
        execute("UPDATE strutture SET ia_principale_consentita = 0 WHERE id = ?",
                (amb['alfa'],))
    prima = _rec(app, iid)
    voce = _rianalizza(app, iid)
    assert voce.esito == 'da_confermare' and voce.scelta_mittente
    assert voce.nota == MESSAGGIO_PRINCIPALE_NON_CONSENTITO
    assert voce.hash_sha256 == prima['hash_sha256']
    assert _rec(app, iid) == prima
    assert ia.analisi == [] and coda_import.stato() == (0, {})


def test_rianalisi_senza_scelta_rifiutata(app, amb, ia):
    from import_email import SceltaNonValida, assegna_struttura
    iid = _da_assegnare(app, amb, ia)
    with app.app_context():
        assegna_struttura(iid, amb['alfa'], amb['a1'], attore_id=amb['sa'])
    with pytest.raises(SceltaNonValida):
        _rianalizza(app, iid)
    assert _rec(app, iid)['stato'] == 'pending' and ia.analisi == []


# --- avvia_analisi_email non avvia un inventario senza divisione (P3) -------


def _avvia(app, iid):
    from import_email import avvia_analisi_email
    with app.app_context():
        return avvia_analisi_email(app, iid)


def _avvia_sincrono(struttura_id, target, args=(), nome=None):
    try:
        target(*args)
    finally:
        coda_import.rilascia(struttura_id)


def test_avvio_rifiuta_inventario_in_attesa_della_divisione(app, amb, ia, monkeypatch):
    from import_email import NOTA_ATTESA_DIVISIONE
    monkeypatch.setattr(coda_import, 'avvia', _avvia_sincrono)
    iid = _in_attesa_divisione(app, amb, ia)
    assert _avvia(app, iid) is False
    rec = _rec(app, iid)
    assert rec['stato'] == 'pending' and rec['errori_dettaglio'] == NOTA_ATTESA_DIVISIONE
    assert ia.analisi == [] and coda_import.stato() == (0, {})
    # Il mittente puo' ancora scegliere.
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    assert _rec(app, iid)['divisione_id'] == amb['a1']


def test_avvio_rifiuta_ogni_inventario_senza_divisione(app, amb, ia, monkeypatch):
    from import_email import MESSAGGIO_SCEGLI_DIVISIONE, assegna_struttura
    from models import execute
    monkeypatch.setattr(coda_import, 'avvia', _avvia_sincrono)
    iid = _da_assegnare(app, amb, ia)
    with app.app_context():
        assegna_struttura(iid, amb['alfa'], None, attore_id=amb['sa'])
    assert _avvia(app, iid) is False
    rec = _rec(app, iid)
    assert rec['stato'] == 'pending' and rec['errori_dettaglio'] == MESSAGGIO_SCEGLI_DIVISIONE
    assert ia.analisi == [] and coda_import.stato() == (0, {})

    # Scelta la divisione (riquadro del superadmin), l'analisi parte.
    with app.app_context():
        execute("UPDATE import_history SET divisione_id = ? WHERE id = ?", (amb['a1'], iid))
    assert _avvia(app, iid) is True
    assert ia.analisi == ['inventario']
    assert _rec(app, iid)['stato'] == 'completed'


# --- Correzioni del giro 1 --------------------------------------------------


@pytest.mark.parametrize('cambio', [
    "DELETE FROM tecnici_strutture WHERE tecnico_id = :tec AND struttura_id = :alfa",
    "UPDATE utenti SET attivo = 0 WHERE id = :tec",
    "UPDATE divisioni SET attiva = 0 WHERE id = :a1",
], ids=['tolto_dalla_struttura', 'disattivato', 'divisione_disattivata'])
def test_rianalisi_ricontrolla_il_mittente(app, amb, ia, cambio):
    from import_email import SceltaNonValida, rianalizza
    from models import execute
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    # Il contesto e' quello costruito prima del cambio (coda piena, riavvio).
    ctx = contesto(app, TECNICO)
    with app.app_context():
        execute(cambio, amb)
    prima = _rec(app, iid)
    with app.app_context(), pytest.raises(SceltaNonValida):
        rianalizza(iid, ctx)
    assert _rec(app, iid) == prima
    assert ia.analisi == [] and coda_import.stato() == (0, {})


def test_rianalisi_che_non_parte_non_lascia_processing(app, amb, ia, monkeypatch):
    import import_bp
    from import_email import MESSAGGIO_AVVIO_FALLITO
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])

    def _esplode(*a, **k):
        raise RuntimeError('fuori dal contesto applicativo')
    originale = import_bp._run_import_async
    monkeypatch.setattr(import_bp, '_run_import_async', _esplode)
    voce = _rianalizza(app, iid)
    assert voce.esito == 'da_confermare' and voce.nota == MESSAGGIO_AVVIO_FALLITO
    assert voce.scelta_mittente and voce.hash_sha256 == hashlib.sha256(CSV).hexdigest()
    rec = _rec(app, iid)
    assert (rec['stato'], rec['errori_dettaglio']) == ('pending', MESSAGGIO_AVVIO_FALLITO)
    assert coda_import.stato() == (0, {})

    # Resta fermo: la nuova analisi si puo' ritentare.
    monkeypatch.setattr(import_bp, '_run_import_async', originale)
    assert _rianalizza(app, iid).esito == 'importato'


def test_rianalisi_con_percorso_illeggibile_non_lascia_processing(app, amb, ia,
                                                                   monkeypatch):
    """Percorso ed estensione si calcolano dopo la prenotazione: se sollevano,
    il record torna fermo e lo slot si libera. `filepath` e' NOT NULL nello
    schema: si fa sollevare il calcolo dell'estensione."""
    import allegati
    from import_email import MESSAGGIO_AVVIO_FALLITO
    from models import execute
    iid = _da_assegnare(app, amb, ia)
    _applica(app, iid, amb['tec'], amb['alfa'], amb['a1'])
    with app.app_context():
        execute("UPDATE import_history SET tipo_documento = NULL WHERE id = ?", (iid,))

    def _esplode(nome):
        raise TypeError('nome del file illeggibile')
    monkeypatch.setattr(allegati, 'estensione', _esplode)
    voce = _rianalizza(app, iid)
    assert voce.esito == 'da_confermare' and voce.nota == MESSAGGIO_AVVIO_FALLITO
    rec = _rec(app, iid)
    assert (rec['stato'], rec['errori_dettaglio']) == ('pending', MESSAGGIO_AVVIO_FALLITO)
    assert coda_import.stato() == (0, {}) and ia.analisi == []


def test_divisione_scelta_dal_web_toglie_la_nota_di_attesa(client, app, amb, ia):
    from import_email import MESSAGGIO_DIVISIONE_SCELTA
    from models import execute
    from werkzeug.security import generate_password_hash
    iid = _in_attesa_divisione(app, amb, ia)
    with app.app_context():
        execute("UPDATE utenti SET password_hash = ? WHERE id = ?",
                (generate_password_hash('Passw0rd!'), amb['sa']))
    client.post('/login', data={'email': 'sa@x.it', 'password': 'Passw0rd!'})
    client.post(f'/import/{iid}/divisione', data={'divisione_id': amb['a1']})
    rec = _rec(app, iid)
    assert rec['divisione_id'] == amb['a1']
    assert rec['errori_dettaglio'] == MESSAGGIO_DIVISIONE_SCELTA
