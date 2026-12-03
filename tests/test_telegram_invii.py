"""Bot Telegram (3.1.0): invii, esito in chat, bottoni, coda piena, fine attesa.

API Telegram finta (`FintaAPI`), IA finta (`IAFinta`), SMTP finto, orologio
finto: nessuna rete, nessuna attesa vera. Il thread di lavoro non gira: i
test chiamano `lavora_una_volta`.
"""
import os
import sqlite3
from datetime import datetime, timezone

import pytest

import ai_service
import coda_import
import import_email
import telegram_bot
from telegram_api import MAX_BYTE_FILE
from telegram_finta import FintaAPI, update_callback, update_documento
from telegram_logica import (TESTO_ALTRO, TESTO_CODA_PIENA, TESTO_NON_COLLEGATO,
                             TESTO_SCELTA_IN_CORSO, TESTO_SCELTA_NON_VALIDA,
                             codifica_altro,
                             codifica_divisione, codifica_struttura)
from test_import_email_messaggio import IAFinta, invii  # noqa: F401 - fixture

TEC_TG = 424242
TEC2_TG = 434343

CSV = ("Ospedale Alfa - elenco\n"
       "descrizione,marca,modello,matricola\n"
       "Pulsossimetro,ACME,P1,N-1\n").encode('utf-8')
CSV2 = ("Ospedale Alfa - elenco reparto due\n"
        "descrizione,marca,modello,matricola\n"
        "Monitor,ACME,M1,N-2\n").encode('utf-8')
CSV_VERIFICHE = (b"Ospedale Alfa - Verifiche di sicurezza elettrica\n"
                 b"matricola,data,esito\nN-100,2026-01-10,positivo\n")


class Orologio:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def api():
    return FintaAPI()


@pytest.fixture
def orologio():
    return Orologio()


@pytest.fixture
def bot(app, api, orologio):
    b = telegram_bot.Bot(app, api, orologio=orologio)
    yield b
    telegram_bot.ferma()


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


@pytest.fixture
def amb(app):
    """Alfa (A1, A2) e Beta (B1) nel perimetro del tecnico, Gamma fuori."""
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
        gamma = execute("INSERT INTO strutture (nome,codice,attiva) "
                        "VALUES ('Casa Gamma','GAMMA',1)").lastrowid
        g1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('G1','G1',?)",
                     (gamma,)).lastrowid
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('sa@x.it','x','Sara','Super','superadmin',0)")
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso,"
            "telegram_id,telegram_collegato_il) VALUES ('tecnico@ditta.it','x','Tino',"
            "'Tecnico','tecnico',0,?,'2026-12-01 10:00:00')", (TEC_TG,)).lastrowid
        tec2 = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso,"
            "telegram_id,telegram_collegato_il) VALUES ('altro@ditta.it','x','Aldo',"
            "'Altro','tecnico',0,?,'2026-12-01 10:00:00')", (TEC2_TG,)).lastrowid
        for s in (alfa, beta):
            execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                    (tec, s))
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                (tec2, alfa))
    yield {'alfa': alfa, 'a1': a1, 'a2': a2, 'beta': beta, 'b1': b1, 'gamma': gamma,
           'g1': g1, 'tec': tec, 'tec2': tec2}
    coda_import.azzera()


def _ric(amb, tipo='inventario', sicurezza='alta', divisione='a1'):
    return {'struttura_id': amb['alfa'],
            'divisione_id': amb[divisione] if divisione else None,
            'sicurezza': sicurezza, 'motivo': 'intestazione', 'tipo': tipo}


def _sql(app, sql, parametri=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        righe = [dict(r) for r in conn.execute(sql, parametri).fetchall()]
        conn.commit()
        return righe
    finally:
        conn.close()


def _n_import(app):
    return _sql(app, "SELECT COUNT(*) n FROM import_history")[0]['n']


def _rec(app, iid):
    return _sql(app, "SELECT * FROM import_history WHERE id = ?", (iid,))[0]


def _ultimo_import(app):
    return _sql(app, "SELECT * FROM import_history ORDER BY id DESC LIMIT 1")[0]


def _riepiloghi(invii):
    return [(o, c) for d, o, c in invii if d == 'sa@x.it']


def _riepilogo(invii):
    return _riepiloghi(invii)[-1][1]


def _testi(api, chat=None):
    return [t for c, t, _ in api.inviati if chat is None or c == chat]


def _manda(bot, api, orologio, file, *, tg=TEC_TG, primo=10, dimensioni=None):
    """Un invio di `file` [(nome, dati)] chiuso dopo la pausa; gli update_id."""
    ids = []
    for n, (nome, dati) in enumerate(file):
        uid = primo + n
        api.file[f'file-{uid}'] = dati
        dimensione = (dimensioni or {}).get(nome, len(dati))
        bot.gestisci_update(update_documento(uid, tg, nome, dimensione=dimensione))
        ids.append(uid)
    orologio.t += 6
    bot.chiudi_invii_pronti()
    return ids


def _tastiera(api, indice=-1):
    """(message_id, testo, bottoni) del messaggio con tastiera numero `indice`."""
    con = [(n, t, k) for n, (_, t, k) in enumerate(api.inviati) if k]
    n, testo, righe = con[indice]
    # FintaAPI numera i messaggi da 1000, nell'ordine di invio.
    return 1000 + n, testo, [b for riga in righe for b in riga]


def _premi(bot, uid, dati, message_id=1000, tg=TEC_TG, chat='private'):
    bot.gestisci_update(update_callback(uid, tg, dati, message_id=message_id, chat=chat))


# --- invii -----------------------------------------------------------------

def test_csv_importato_esito_in_chat_e_riepilogo(bot, api, amb, ia, invii, orologio):
    ia.predefinito = _ric(amb)
    ids = _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert api.inviati[0][1] == 'Ricevuti 1 file, analisi in corso.'
    assert bot.registro.offset() == ids[0]
    assert bot.lavora_una_volta()
    assert 'importato in Ospedale Alfa / A1' in api.inviati[-1][1]
    assert any(d == 'sa@x.it' and o.startswith('[Custode] Import da Telegram')
               for d, o, _ in invii)
    assert not any(d == 'tecnico@ditta.it' for d, _, _ in invii)
    assert bot.registro.offset() == ids[-1] + 1
    rec = _ultimo_import(app=bot.app)
    assert rec['canale'] == 'telegram' and rec['email_subject'] == 'Telegram'
    assert rec['email_from'] == 'tecnico@ditta.it'


def test_due_file_un_invio_inventario_prima(bot, api, amb, ia, invii, orologio):
    ia.per_file = {'verifiche.csv': _ric(amb, 'verifica_elettrica'),
                   'inv.csv': _ric(amb)}
    _manda(bot, api, orologio, [('verifiche.csv', CSV_VERIFICHE), ('inv.csv', CSV)])
    assert api.inviati[0][1] == 'Ricevuti 2 file, analisi in corso.'
    assert bot.lavora_una_volta()
    assert ia.analisi == ['inventario', 'verifica_elettrica']
    assert len(_riepiloghi(invii)) == 1
    esito = api.inviati[-1][1]
    assert 'inv.csv: importato' in esito and 'verifiche.csv' in esito


def test_file_oltre_20_mb_non_scaricato(bot, api, amb, ia, invii, orologio):
    _manda(bot, api, orologio, [('grande.pdf', b'%PDF-1.4')],
           dimensioni={'grande.pdf': MAX_BYTE_FILE + 1})
    assert bot.lavora_una_volta()
    assert api.scaricati == []
    assert 'File troppo grande' in api.inviati[-1][1]
    assert _n_import(bot.app) == 0


def test_formato_non_supportato(bot, api, amb, ia, invii, orologio):
    _manda(bot, api, orologio, [('note.docx', b'PK\x03\x04')])
    assert bot.lavora_una_volta()
    assert api.scaricati == []
    assert 'note.docx: non elaborato: formato non supportato' in api.inviati[-1][1]


def test_contenuto_non_valido_scartato(bot, api, amb, ia, invii, orologio):
    _manda(bot, api, orologio, [('finto.pdf', b'non sono un pdf')])
    assert bot.lavora_una_volta()
    assert api.scaricati == ['file-10']
    assert 'finto.pdf: non elaborato' in api.inviati[-1][1]
    assert _n_import(bot.app) == 0 and ia.riconoscimenti == 0


def test_download_fallito(bot, api, amb, ia, invii, orologio):
    bot.gestisci_update(update_documento(10, TEC_TG, 'inv.csv', dimensione=10))
    orologio.t += 6
    bot.chiudi_invii_pronti()
    assert bot.lavora_una_volta()
    assert 'inv.csv: non elaborato' in api.inviati[-1][1]
    assert bot.registro.offset() == 11


def _file_sotto(cartella):
    return sorted(os.path.join(r, f) for r, _, fs in os.walk(cartella) for f in fs)


def test_ia_non_configurata_nessun_file_salvato(bot, api, app, amb, ia, invii, orologio):
    app.config['APP_CONFIG']['default_anthropic_api_key'] = ''
    uploads = app.config['UPLOADS_PATH']
    prima = _file_sotto(uploads)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert 'Servizio non disponibile' in api.inviati[-1][1]
    assert _n_import(app) == 0 and _file_sotto(uploads) == prima
    assert api.scaricati == [] and bot.registro.offset() == 11


@pytest.mark.parametrize('modifica', ["attivo = 0", "ruolo = 'utente'",
                                      "eliminato_il = '2026-12-02 10:00:00'"])
def test_utente_disattivato_durante_l_invio(bot, api, app, amb, ia, invii, orologio,
                                           modifica):
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    _sql(app, f"UPDATE utenti SET {modifica} WHERE id = ?", (amb['tec'],))
    assert bot.lavora_una_volta()
    assert api.inviati[-1][1] == TESTO_NON_COLLEGATO
    assert _n_import(app) == 0 and api.scaricati == [] and ia.riconoscimenti == 0
    assert bot.registro.offset() == 11


def test_coda_piena_riprova_dopo_un_minuto_senza_bloccare(bot, api, app, amb, ia, invii,
                                                         orologio, monkeypatch):
    ia.predefinito = _ric(amb)
    vera = coda_import.prenota
    chiamate = []

    def _prenota(sid, config=None):
        chiamate.append(sid)
        return False if len(chiamate) == 1 else vera(sid, config)
    monkeypatch.setattr(coda_import, 'prenota', _prenota)

    primo = _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert _testi(api, TEC_TG).count(TESTO_CODA_PIENA) == 1
    assert bot.registro.offset() == primo[0]

    # Nel frattempo un altro tecnico manda un file: passa subito.
    _manda(bot, api, orologio, [('altro.csv', CSV2)], tg=TEC2_TG, primo=20)
    assert bot.lavora_una_volta()
    assert any('importato' in t for t in _testi(api, TEC2_TG))
    assert bot.lavora_una_volta() is False      # il primo aspetta ancora
    assert bot.registro.offset() == primo[0]

    orologio.t += 61
    assert bot.lavora_una_volta()
    assert 'inv.csv: importato in Ospedale Alfa / A1' in _testi(api, TEC_TG)[-1]
    assert _testi(api, TEC_TG).count(TESTO_CODA_PIENA) == 1
    assert len([c for _, c in _riepiloghi(invii) if 'tecnico@ditta.it' in c]) == 1
    assert bot.registro.offset() == 21
    assert coda_import.stato() == (0, {})


def test_coda_piena_e_riconoscimento_fallito_un_solo_esito(bot, api, app, amb, ia, invii,
                                                          orologio, monkeypatch):
    """P15: il file fallito si ritenta e l'esito finale lo elenca una volta."""
    ia.predefinito = _ric(amb)
    vero = import_email.riconosci_file
    falliti = []

    def _riconosci(allegato, ctx):
        if allegato.filename == 'a.csv' and not falliti:
            falliti.append(1)
            raise RuntimeError('IA giù')
        return vero(allegato, ctx)
    monkeypatch.setattr(import_email, 'riconosci_file', _riconosci)
    vera = coda_import.prenota
    chiamate = []

    def _prenota(sid, config=None):
        chiamate.append(sid)
        return False if len(chiamate) == 1 else vera(sid, config)
    monkeypatch.setattr(coda_import, 'prenota', _prenota)

    _manda(bot, api, orologio, [('a.csv', CSV), ('b.csv', CSV2)])
    assert bot.lavora_una_volta()
    assert api.inviati[-1][1] == TESTO_CODA_PIENA
    orologio.t += 61
    assert bot.lavora_una_volta()
    esito = api.inviati[-1][1]
    righe = esito.splitlines()
    assert len([r for r in righe if r.startswith('- a.csv:')]) == 1
    assert len([r for r in righe if r.startswith('- b.csv:')]) == 1
    assert '- a.csv: importato' in esito and '- b.csv: importato' in esito
    assert len(_riepiloghi(invii)) == 1


def test_update_riconsegnati_dopo_riavvio_gia_ricevuto(bot, api, app, amb, ia, invii,
                                                      orologio):
    ia.predefinito = _ric(amb)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    # Riavvio prima che l'offset arrivi a Telegram: stessi update, bot nuovo.
    nuovo = telegram_bot.Bot(app, api, orologio=orologio)
    _manda(nuovo, api, orologio, [('inv.csv', CSV)])
    assert nuovo.lavora_una_volta()
    assert 'inv.csv: già ricevuto' in api.inviati[-1][1]
    assert _n_import(app) == 1


# --- bottoni ---------------------------------------------------------------

def _da_assegnare(bot, api, amb, ia, orologio):
    ia.predefinito = _ric(amb, sicurezza='media')
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    return _ultimo_import(bot.app)['id']


def test_struttura_incerta_bottoni_solo_del_perimetro(bot, api, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    assert 'inv.csv: in revisione' in api.inviati[-2][1]
    _, testo, bottoni = _tastiera(api)
    assert testo == 'inv.csv: a quale struttura appartiene?'
    nomi = [b['text'] for b in bottoni]
    assert 'Ospedale Alfa' in nomi and 'Clinica Beta' in nomi
    assert not any('Gamma' in n for n in nomi)
    assert bottoni[-1]['callback_data'] == codifica_altro(iid)
    assert bottoni[0]['callback_data'] == codifica_struttura(iid, amb['alfa'])
    assert all(len(b['callback_data'].encode()) <= 64 for b in bottoni)


def test_bottoni_struttura_poi_divisione_poi_conferma(bot, api, app, amb, ia, invii,
                                                     orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    message_id, _, _ = _tastiera(api)
    _premi(bot, 50, codifica_struttura(iid, amb['alfa']), message_id)
    assert bot.registro.offset() == 51
    assert (TEC_TG, message_id) in api.tastiere_rimosse
    id_divisioni, testo, bottoni = _tastiera(api)
    assert testo == 'inv.csv: per quale divisione di Ospedale Alfa?'
    assert [b['text'] for b in bottoni][:2] == ['A1', 'A2']
    assert _rec(app, iid)['struttura_id'] is None       # nulla applicato finora

    _premi(bot, 51, codifica_divisione(iid, amb['alfa'], amb['a1']), id_divisioni)
    assert bot.registro.offset() == 51                  # aperto finche' non elaborato
    assert ia.analisi == []
    assert bot.lavora_una_volta()
    assert ia.analisi == ['inventario']
    assert 'inv.csv: importato in Ospedale Alfa / A1' in api.inviati[-1][1]
    assert (TEC_TG, id_divisioni) in api.tastiere_rimosse
    assert 'Destinazione scelta dal tecnico' in _riepilogo(invii)
    assert bot.registro.offset() == 52
    assert {r[0] for r in api.risposte_callback} == {'cb-50', 'cb-51'}


def test_struttura_con_una_divisione_si_applica_subito(bot, api, app, amb, ia, invii,
                                                      orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    message_id, _, _ = _tastiera(api)
    _premi(bot, 50, codifica_struttura(iid, amb['beta']), message_id)
    assert bot.lavora_una_volta()
    rec = _rec(app, iid)
    assert rec['struttura_id'] == amb['beta'] and rec['divisione_id'] == amb['b1']
    assert 'inv.csv: importato in Clinica Beta / B1' in api.inviati[-1][1]


def test_callback_di_un_altro_tecnico_rifiutata(bot, api, app, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    prima = _rec(app, iid)
    _premi(bot, 50, codifica_struttura(iid, amb['alfa']), tg=TEC2_TG)
    assert _testi(api, TEC2_TG) == [TESTO_SCELTA_NON_VALIDA]
    assert api.risposte_callback[-1] == ('cb-50', TESTO_SCELTA_NON_VALIDA)
    assert bot.lavora_una_volta() is False
    assert _rec(app, iid) == prima and bot.registro.offset() == 51


def test_callback_fuori_perimetro_rifiutata(bot, api, app, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    prima = _rec(app, iid)
    _premi(bot, 50, codifica_struttura(iid, amb['gamma']))
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    _premi(bot, 51, codifica_divisione(iid, amb['gamma'], amb['g1']))
    assert bot.lavora_una_volta()
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    assert _rec(app, iid) == prima and bot.registro.offset() == 52


def test_callback_non_nostra_rifiutata(bot, api, amb, ia, invii, orologio):
    _premi(bot, 50, 'z:1:2')
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    assert bot.registro.offset() == 51


def test_callback_da_chat_di_gruppo_ignorata(bot, api, app, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    n = len(api.inviati)
    _premi(bot, 50, codifica_struttura(iid, amb['alfa']), chat='group')
    assert len(api.inviati) == n and api.risposte_callback == []
    assert bot.registro.offset() == 51


@pytest.mark.parametrize('modifica', ["ruolo = 'utente'", "attivo = 0"])
def test_tecnico_non_piu_ammesso_dopo_la_tastiera(bot, api, app, amb, ia, invii,
                                                 orologio, modifica):
    """P16: la tastiera c'e' gia', ma chi preme non e' piu' un mittente ammesso."""
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    prima = _rec(app, iid)
    _sql(app, f"UPDATE utenti SET {modifica} WHERE id = ?", (amb['tec'],))
    _premi(bot, 50, codifica_struttura(iid, amb['alfa']))
    _premi(bot, 51, codifica_divisione(iid, amb['alfa'], amb['a1']))
    assert bot.lavora_una_volta() is False
    assert _testi(api)[-2:] == [TESTO_SCELTA_NON_VALIDA, TESTO_SCELTA_NON_VALIDA]
    assert _rec(app, iid) == prima and ia.analisi == []


def test_scelta_in_coda_e_tecnico_disattivato_prima_del_lavoro(bot, api, app, amb, ia,
                                                              invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    prima = _rec(app, iid)
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['a1']))
    _sql(app, "UPDATE utenti SET attivo = 0 WHERE id = ?", (amb['tec'],))
    assert bot.lavora_una_volta()
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    assert _rec(app, iid) == prima and bot.registro.offset() == 51


def test_scelta_con_coda_piena_riprova(bot, api, app, amb, ia, invii, orologio,
                                      monkeypatch):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    vera = coda_import.prenota
    chiamate = []

    def _prenota(sid, config=None):
        chiamate.append(sid)
        return False if len(chiamate) == 1 else vera(sid, config)
    monkeypatch.setattr(coda_import, 'prenota', _prenota)
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['a1']))
    assert bot.lavora_una_volta()
    assert api.inviati[-1][1] == TESTO_CODA_PIENA
    assert _rec(app, iid)['struttura_id'] == amb['alfa']   # scelta applicata
    assert bot.lavora_una_volta() is False and bot.registro.offset() == 50
    orologio.t += 61
    assert bot.lavora_una_volta()
    assert 'inv.csv: importato in Ospedale Alfa / A1' in api.inviati[-1][1]
    assert _testi(api).count(TESTO_CODA_PIENA) == 1
    assert bot.registro.offset() == 51


def test_inventario_divisione_incerta_niente_analisi_prima_della_scelta(
        bot, api, app, amb, ia, invii, orologio):
    ia.predefinito = _ric(amb, divisione=None)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert ia.analisi == []
    iid = _ultimo_import(app)['id']
    message_id, testo, bottoni = _tastiera(api)
    assert testo == 'inv.csv: per quale divisione di Ospedale Alfa?'
    assert [b['callback_data'] for b in bottoni] == [
        codifica_divisione(iid, amb['alfa'], amb['a1']),
        codifica_divisione(iid, amb['alfa'], amb['a2']), codifica_altro(iid)]
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['a2']), message_id)
    assert ia.analisi == []
    assert bot.lavora_una_volta()
    assert ia.analisi == ['inventario']
    assert 'inv.csv: importato in Ospedale Alfa / A2' in api.inviati[-1][1]


def _disattiva_durante_l_import(monkeypatch, app, ids):
    """Disattiva divisioni dopo l'import, prima dei bottoni (P2)."""
    originale = import_email.segnala_assenti

    def _e_disattiva(*a, **k):
        for d in ids:
            _sql(app, "UPDATE divisioni SET attiva = 0 WHERE id = ?", (d,))
        return originale(*a, **k)
    monkeypatch.setattr(import_email, 'segnala_assenti', _e_disattiva)


def test_divisione_unica_rimasta_si_sceglie_da_sola(bot, api, app, amb, ia, invii,
                                                   orologio, monkeypatch):
    ia.predefinito = _ric(amb, divisione=None)
    _disattiva_durante_l_import(monkeypatch, app, [amb['a2']])
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert not any(k for _, _, k in api.inviati)        # nessuna tastiera vuota
    assert bot.lavora_una_volta()                       # la scelta automatica
    assert 'inv.csv: importato in Ospedale Alfa / A1' in api.inviati[-1][1]


def test_nessuna_divisione_attiva_lascia_all_amministratore(bot, api, app, amb, ia,
                                                           invii, orologio, monkeypatch):
    ia.predefinito = _ric(amb, divisione=None)
    _disattiva_durante_l_import(monkeypatch, app, [amb['a1'], amb['a2']])
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert not any(k for _, _, k in api.inviati)
    assert api.inviati[-1][1] == f'inv.csv: {TESTO_ALTRO}'
    assert bot.lavora_una_volta() is False and ia.analisi == []


def test_altro_lascia_al_superadmin(bot, api, app, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    message_id, _, _ = _tastiera(api)
    _premi(bot, 50, codifica_altro(iid), message_id)
    assert api.inviati[-1][1] == TESTO_ALTRO
    assert (TEC_TG, message_id) in api.tastiere_rimosse
    rec = _rec(app, iid)
    assert rec['struttura_id'] is None and rec['stato'] == 'pending'
    assert 'email_senza_struttura' in rec['filepath']
    assert bot.lavora_una_volta() is False and bot.registro.offset() == 51


def _log_altro(app):
    return _sql(app, "SELECT * FROM log_attivita WHERE azione = 'telegram_scelta_altro'")


def test_altro_registra_il_log(bot, api, app, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    _premi(bot, 50, codifica_altro(iid))
    assert [r['entita_id'] for r in _log_altro(app)] == [iid]


def test_altro_dopo_la_conferma_non_valido(bot, api, app, amb, ia, invii, orologio):
    ia.predefinito = _ric(amb)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    iid = _ultimo_import(app)['id']
    prima = _rec(app, iid)
    assert prima['completed_at'] is not None
    _premi(bot, 50, codifica_altro(iid))
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    assert api.tastiere_rimosse == [] and _log_altro(app) == []
    assert _rec(app, iid) == prima


def test_altro_dopo_una_scelta_applicata_non_valido(bot, api, app, amb, ia, invii,
                                                   orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['a1']))
    assert bot.lavora_una_volta()
    prima = _rec(app, iid)
    _premi(bot, 51, codifica_altro(iid))
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    assert _log_altro(app) == [] and _rec(app, iid) == prima


def test_altro_con_una_scelta_in_coda_non_valido(bot, api, app, amb, ia, invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['a1']))
    _premi(bot, 51, codifica_altro(iid))
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA and _log_altro(app) == []
    assert bot.lavora_una_volta()
    assert 'inv.csv: importato in Ospedale Alfa / A1' in api.inviati[-1][1]


def test_altro_su_inventario_in_attesa_della_divisione(bot, api, app, amb, ia, invii,
                                                      orologio):
    ia.predefinito = _ric(amb, divisione=None)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    iid = _ultimo_import(app)['id']
    _premi(bot, 50, codifica_altro(iid))
    assert api.inviati[-1][1] == TESTO_ALTRO and len(_log_altro(app)) == 1


def test_divisione_di_un_altra_struttura_rifiutata(bot, api, app, amb, ia, invii,
                                                  orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    prima = _rec(app, iid)
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['b1']))
    assert bot.lavora_una_volta()
    assert api.inviati[-1][1] == TESTO_SCELTA_NON_VALIDA
    assert _rec(app, iid) == prima and ia.analisi == []


def test_errore_nei_bottoni_non_perde_il_riepilogo(bot, api, app, amb, ia, invii,
                                                  orologio, monkeypatch, caplog):
    def _esplode(*a, **k):
        raise RuntimeError('guasto nei bottoni')
    monkeypatch.setattr(bot, '_chiedi_scelte', _esplode)
    ia.predefinito = _ric(amb, sicurezza='media')
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert 'inv.csv: in revisione' in api.inviati[-1][1]
    assert not any('Errore imprevisto' in t for t in _testi(api))
    assert len(_riepiloghi(invii)) == 1
    assert bot.registro.offset() == 11
    assert 'RuntimeError' in caplog.text and 'guasto nei bottoni' not in caplog.text


def test_errore_nell_esito_in_chat_non_perde_il_riepilogo(bot, api, app, amb, ia, invii,
                                                         orologio, monkeypatch):
    def _esplode(*a, **k):
        raise RuntimeError('guasto in chat')
    monkeypatch.setattr(bot, '_esito_in_chat', _esplode)
    ia.predefinito = _ric(amb)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    assert len(_riepiloghi(invii)) == 1
    assert not any('Errore imprevisto' in t for t in _testi(api))
    assert bot.registro.offset() == 11


# --- fine attesa, testi ----------------------------------------------------

def test_fine_attesa_esito_in_chat(bot, api, app, amb, ia, invii, orologio, monkeypatch):
    from models import execute
    from scheduler import BackgroundScheduler
    ia.predefinito = _ric(amb, 'verifica_elettrica')
    _manda(bot, api, orologio, [('verifiche.csv', CSV_VERIFICHE)])
    assert bot.lavora_una_volta()
    assert 'verifiche.csv: in revisione' in api.inviati[-1][1]
    attesa = _ultimo_import(app)
    assert attesa['attesa_inventario_fino'] is not None and attesa['canale'] == 'telegram'

    # Arriva l'inventario con la matricola mancante.
    quando = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    with app.app_context():
        execute("INSERT INTO import_history (tipo_import, filename, filepath, divisione_id,"
                " struttura_id, stato, imported_by, righe_importate, completed_at, "
                "created_at) VALUES ('inventario','i.csv','x/i.csv',?,?,'completed',?,1,?,?)",
                (amb['a1'], amb['alfa'], amb['tec'], quando, attesa['created_at']))
        execute("INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,"
                "stato) VALUES (?,?,'N-100','ACME','P1','funzionante')",
                (amb['a1'], amb['alfa']))
    import email_monitor
    monkeypatch.setattr(email_monitor, 'check_all_emails', lambda app_: None)
    monkeypatch.setattr(telegram_bot, '_bot', bot)
    n = len(api.inviati)
    BackgroundScheduler(app)._check_emails()
    nuovi = api.inviati[n:]
    assert any(c == TEC_TG and 'verifiche.csv: importato' in t for c, t, _ in nuovi)
    assert _rec(app, attesa['id'])['completed_at'] is not None


def test_notifica_attese_senza_bot_non_fa_nulla(app):
    telegram_bot.notifica_attese([object()])
    telegram_bot.notifica_attese(None)


def test_chat_senza_motivi_link_ne_anomalie(bot, api, app, amb, ia, invii, orologio):
    ia.per_file = {'verifiche.csv': _ric(amb, 'verifica_elettrica'),
                   'dubbio.csv': _ric(amb, sicurezza='media'),
                   'inv.csv': _ric(amb, divisione=None)}
    _manda(bot, api, orologio, [('verifiche.csv', CSV_VERIFICHE), ('dubbio.csv', CSV),
                                ('inv.csv', CSV2)])
    assert bot.lavora_una_volta()
    assert len(api.inviati) >= 4
    assert all('/import/' not in t and '/apparecchi/' not in t and 'intestazione' not in t
               and 'Anomalia' not in t and 'matricol' not in t.lower()
               for _, t, _ in api.inviati)
    # Il superadmin invece ha tutto.
    assert '/import/' in _riepilogo(invii) and 'intestazione' in _riepilogo(invii)


def test_messaggi_entro_4096_caratteri(bot, api, app, amb, ia, invii, orologio):
    from models import execute
    with app.app_context():
        for n in range(60):
            execute("INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,"
                    "modello,stato) VALUES (?,?,?,?,?,'funzionante')",
                    (amb['a1'], amb['alfa'], f'ASSENTE-{n:03d}-' + 'X' * 60,
                     'Marca ' + 'M' * 80, 'Modello ' + 'Z' * 80))
    ia.predefinito = _ric(amb)
    # Nomi lunghi ma non troppo: oltre ~150 caratteri il percorso temporaneo
    # supera MAX_PATH di Windows (limite di import_email, non del bot).
    nomi = [f"{'inventario-lungo-' * 3}{n}.csv" for n in range(10)]
    _manda(bot, api, orologio, [(nome, CSV.replace(b'N-1', f'N-{n}'.encode()))
                                for n, nome in enumerate(nomi)])
    assert bot.lavora_una_volta()
    assert "non presenti nell'inventario" in ''.join(_testi(api))
    assert all(len(t) <= 4096 for _, t, _ in api.inviati)
    assert len(api.inviati) > 2                         # esito spezzato


# --- inventario spezzato in due file, uno in attesa della scelta (3.0.3) ------

PRIMA_META = [{'marca': 'ACME', 'modello': 'Z9', 'matricola': 'META-1111'}]
SECONDA_META = [{'marca': 'ACME', 'modello': 'Z9', 'matricola': 'META-2222'}]
ASSENTI = "non presenti nell'inventario"


def _divisione_spezzata(app, amb):
    """A1: due apparecchi, uno per file, e uno davvero assente."""
    for matricola in ('META-1111', 'META-2222', 'VECCHIO-777'):
        _sql(app, "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,"
                  "modello,stato) VALUES (?,?,?,'ACME','Z9','funzionante')",
             (amb['a1'], amb['alfa'], matricola))


@pytest.mark.parametrize('incerta', ['divisione', 'struttura'])
def test_inventario_spezzato_con_scelta_segnala_solo_i_veri_assenti(
        bot, api, app, amb, ia, invii, orologio, incerta):
    _divisione_spezzata(app, amb)
    ia.per_file = {'inv1.csv': _ric(amb),
                   'inv2.csv': (_ric(amb, divisione=None) if incerta == 'divisione'
                                else _ric(amb, sicurezza='media'))}
    ia.inventari = [PRIMA_META, SECONDA_META]
    _manda(bot, api, orologio, [('inv1.csv', CSV), ('inv2.csv', CSV2)])
    assert bot.lavora_una_volta()
    assert ia.analisi == ['inventario']
    # inv2 aspetta la scelta: l'unione di A1 e' incompleta, nessuna segnalazione.
    primo = '\n'.join(_testi(api))
    assert 'inv1.csv: importato' in primo and ASSENTI not in primo
    assert ASSENTI not in _riepilogo(invii)
    iid = _sql(app, "SELECT id FROM import_history WHERE filename = 'inv2.csv'")[0]['id']

    gia_mandati = len(api.inviati)
    message_id, _, _ = _tastiera(api)
    if incerta == 'struttura':
        _premi(bot, 50, codifica_struttura(iid, amb['alfa']), message_id)
        message_id, _, _ = _tastiera(api)
    _premi(bot, 51, codifica_divisione(iid, amb['alfa'], amb['a1']), message_id)
    assert bot.lavora_una_volta()
    assert ia.analisi == ['inventario', 'inventario']

    # Dopo la scelta: unione dei due file, solo il vero assente.
    dopo = '\n'.join(t for _, t, _ in api.inviati[gia_mandati:])
    assert 'inv2.csv: importato in Ospedale Alfa / A1' in dopo
    assert ASSENTI in dopo and 'VECCHIO-777' in dopo
    assert 'META-1111' not in dopo and 'META-2222' not in dopo
    riepilogo = _riepilogo(invii)
    assert riepilogo.count('VECCHIO-777') == 1
    assert 'META-1111' not in riepilogo and 'META-2222' not in riepilogo


def test_scelta_con_un_altro_inventario_ancora_in_attesa_niente_segnalazione(
        bot, api, app, amb, ia, invii, orologio):
    _divisione_spezzata(app, amb)
    ia.predefinito = _ric(amb, divisione=None)
    ia.inventari = [PRIMA_META, SECONDA_META]
    _manda(bot, api, orologio, [('inv1.csv', CSV), ('inv2.csv', CSV2)])
    assert bot.lavora_una_volta()
    iid1, iid2 = [r['id'] for r in _sql(
        app, "SELECT id FROM import_history ORDER BY id")]
    primo_msg, _, _ = _tastiera(api, 0)
    secondo_msg, _, _ = _tastiera(api, 1)

    # Scelto inv1, inv2 aspetta ancora: niente segnalazione (inv2 mancherebbe).
    _premi(bot, 50, codifica_divisione(iid1, amb['alfa'], amb['a1']), primo_msg)
    assert bot.lavora_una_volta()
    assert ASSENTI not in api.inviati[-1][1]
    # Scelto anche inv2: unione completa, solo il vero assente.
    _premi(bot, 51, codifica_divisione(iid2, amb['alfa'], amb['a1']), secondo_msg)
    assert bot.lavora_una_volta()
    ultimo = api.inviati[-1][1]
    assert ASSENTI in ultimo and 'VECCHIO-777' in ultimo
    assert 'META-1111' not in ultimo and 'META-2222' not in ultimo


# --- doppio tocco, bottoni anteriori all'avvio ------------------------------

def test_doppio_tocco_sulla_divisione_una_sola_scelta(bot, api, app, amb, ia, invii,
                                                     orologio):
    ia.predefinito = _ric(amb, divisione=None)
    _manda(bot, api, orologio, [('inv.csv', CSV)])
    assert bot.lavora_una_volta()
    iid = _ultimo_import(app)['id']
    message_id, _, _ = _tastiera(api)
    _premi(bot, 50, codifica_divisione(iid, amb['alfa'], amb['a1']), message_id)
    # La tastiera sparisce appena la scelta e' in coda.
    assert (TEC_TG, message_id) in api.tastiere_rimosse
    mandati = len(api.inviati)
    _premi(bot, 51, codifica_divisione(iid, amb['alfa'], amb['a2']), message_id)
    assert ('cb-51', TESTO_SCELTA_IN_CORSO) in api.risposte_callback
    assert len(api.inviati) == mandati                 # nessun messaggio in chat
    assert bot.registro.offset() == 50                 # 51 concluso, 50 ancora aperto
    assert bot.lavora_una_volta()
    assert not bot.lavora_una_volta()                  # nessuna seconda scelta
    assert ia.analisi == ['inventario']
    assert 'inv.csv: importato in Ospedale Alfa / A1' in api.inviati[-1][1]
    assert bot.registro.offset() == 52


def test_doppio_tocco_durante_l_elaborazione(bot, api, app, amb, ia, invii, orologio,
                                            monkeypatch):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    message_id, _, _ = _tastiera(api)
    originale = import_email.rianalizza

    def _e_ripremi(*a, **k):
        # Il secondo tocco arriva mentre il lavoro e' fuori dalla coda.
        _premi(bot, 51, codifica_struttura(iid, amb['beta']), message_id)
        return originale(*a, **k)
    monkeypatch.setattr(import_email, 'rianalizza', _e_ripremi)
    _premi(bot, 50, codifica_struttura(iid, amb['beta']), message_id)
    assert bot.lavora_una_volta()
    assert ('cb-51', TESTO_SCELTA_IN_CORSO) in api.risposte_callback
    assert not bot.lavora_una_volta()
    assert ia.analisi == ['inventario']
    assert 'inv.csv: importato in Clinica Beta / B1' in api.inviati[-1][1]


def test_bottone_di_una_tastiera_anteriore_all_avvio_ignorato(bot, api, app, amb, ia,
                                                             invii, orologio):
    iid = _da_assegnare(bot, api, amb, ia, orologio)
    prima = _rec(app, iid)
    mandati = len(api.inviati)
    vecchia = int(bot.avviato_il) - 3600
    bot.gestisci_update(update_callback(50, TEC_TG, codifica_struttura(iid, amb['beta']),
                                        date=vecchia))
    assert api.risposte_callback[-1] == ('cb-50', TESTO_SCELTA_NON_VALIDA)
    assert len(api.inviati) == mandati
    assert not bot.lavora_una_volta()
    assert _rec(app, iid) == prima
    assert bot.registro.offset() == 51
