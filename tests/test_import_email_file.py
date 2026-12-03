"""Import di un singolo allegato arrivato per email (3.0.0).

Riconoscimento, record, analisi, conferma automatica / anteprima / attesa.
L'IA e' sempre finta: `ai_service._chiama_ia` risponde secondo il prompt di
sistema, con token fissi, e nessuna chiamata esce dal processo.
"""
import hashlib
import json
import logging
import os
import sqlite3

import pytest

import ai_service
import coda_import
from ai_service import MESSAGGIO_PRINCIPALE_NON_CONSENTITO, RispostaIA
from riconoscimento_struttura import SISTEMA_RICONOSCIMENTO, Mittente, perimetro

TOKEN_RICONOSCIMENTO = (50, 5)
TOKEN_ANALISI = (100, 20)

CSV_INVENTARIO = ("Ospedale Alfa - Reparto A1\n"
                  "descrizione,marca,modello,matricola\n"
                  "Pulsossimetro,ACME,P1,N-100\n"
                  "Monitor,ACME,M1,N-101\n")
CSV_VERIFICHE = ("Ospedale Alfa - Verifiche di sicurezza elettrica\n"
                 "matricola,data,esito\n"
                 "MAT-X,2026-01-10,positivo\n")

INVENTARIO = [
    {'descrizione': 'Pulsossimetro', 'marca': 'ACME', 'modello': 'P1', 'matricola': 'N-100'},
    {'descrizione': 'Monitor', 'marca': 'ACME', 'modello': 'M1', 'matricola': 'N-101'},
]
VERIFICHE = [{'matricola': 'MAT-X', 'data_verifica': '2026-01-10', 'esito': 'positivo'}]


class IAFinta:
    """Risposte per prompt di sistema; ogni chiamata conta i suoi token."""

    def __init__(self):
        self.riconoscimento = {}
        self.inventario = INVENTARIO
        self.verifiche = VERIFICHE
        self.verbali = []
        self.chiamate = []

    def __call__(self, cfg_ia, sistema, testo_utente, *, modello, max_tokens,
                 pdf_path=None, timeout=None):
        self.chiamate.append(sistema)
        if sistema == SISTEMA_RICONOSCIMENTO:
            return RispostaIA(json.dumps(self.riconoscimento), *TOKEN_RICONOSCIMENTO,
                              'end_turn', False)
        if sistema == ai_service.INVENTORY_SYSTEM_PROMPT:
            testo = json.dumps(self.inventario)
        elif sistema == ai_service.VERIFICA_BATCH_SYSTEM_PROMPT:
            testo = json.dumps(self.verifiche)
        elif sistema == ai_service.VERBALE_SYSTEM_PROMPT:
            testo = json.dumps(self.verbali)
        else:
            raise AssertionError('chiamata IA inattesa')
        return RispostaIA(testo, *TOKEN_ANALISI, 'end_turn', False)


@pytest.fixture
def ia(monkeypatch):
    finta = IAFinta()
    monkeypatch.setattr(ai_service, '_chiama_ia', finta)
    return finta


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
        alfa = execute("INSERT INTO strutture (nome,codice,attiva,partita_iva) "
                       "VALUES ('Ospedale Alfa','ALFA',1,'01234567890')").lastrowid
        a1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A1','A1',?)",
                     (alfa,)).lastrowid
        a2 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('A2','A2',?)",
                     (alfa,)).lastrowid
        beta = execute("INSERT INTO strutture (nome,codice,attiva) "
                       "VALUES ('Clinica Beta','BETA',1)").lastrowid
        b1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('B1','B1',?)",
                     (beta,)).lastrowid
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tec@ditta.it','x','Tino','Tecnico','tecnico',0)").lastrowid
        for s in (alfa, beta):
            execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)",
                    (tec, s))
        esi = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
            "VALUES (?,?,'ESI-001','Acme','Uno','funzionante')", (a1, alfa)).lastrowid
        altra = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
            "VALUES (?,?,'ESI-002','Acme','Due','funzionante')", (a2, alfa)).lastrowid
    yield {'alfa': alfa, 'a1': a1, 'a2': a2, 'beta': beta, 'b1': b1, 'tec': tec,
           'esi': esi, 'altra': altra}
    coda_import.azzera()


def _ctx(app, amb, struttura_fissa=None):
    from ai_service import get_ai_config
    from import_email import ContestoMessaggio
    config = app.config['APP_CONFIG']
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        mittente = Mittente(amb['tec'], 'tec@ditta.it', 'tecnico', None, 'Tino Tecnico')
        candidati = perimetro(conn, mittente, struttura_fissa)
    finally:
        conn.close()
    return ContestoMessaggio(
        mittente=mittente, perimetro=candidati, oggetto='Documenti Alfa',
        indirizzo='tec@ditta.it', app_config=config,
        cfg_sistema=get_ai_config(struttura_id=None, config=config),
        struttura_fissa=struttura_fissa,
        uploads_path=app.config['UPLOADS_PATH'], db_path=app.config['DATABASE_PATH'])


def _allegato(nome, dati):
    from import_email import AllegatoEmail
    if isinstance(dati, str):
        dati = dati.encode('utf-8')
    return AllegatoEmail(filename=nome, dati=dati, ext=nome.rsplit('.', 1)[-1].lower(),
                         hash_sha256=hashlib.sha256(dati).hexdigest())


def _ric(amb, tipo, divisione='a1', sicurezza='alta', struttura='alfa'):
    return {'struttura_id': amb[struttura] if struttura else None,
            'divisione_id': amb[divisione] if divisione else None,
            'sicurezza': sicurezza, 'motivo': 'denominazione nel documento', 'tipo': tipo,
            'dati_letti': {'denominazione': 'Ospedale Alfa'}}


def _importa(app, amb, nome, dati, inventari=None, struttura_fissa=None):
    from import_email import importa_file, riconosci_file
    with app.app_context():
        ctx = _ctx(app, amb, struttura_fissa)
        fr = riconosci_file(_allegato(nome, dati), ctx)
        voce = importa_file(fr, ctx, inventari if inventari is not None else set())
    return fr, voce


def _q(app, sql, params=()):
    conn = sqlite3.connect(app.config['DATABASE_PATH'])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _rec(app):
    return _q(app, "SELECT * FROM import_history ORDER BY id DESC LIMIT 1")[0]


def _uso(app):
    return _q(app, "SELECT * FROM uso_ia_principale ORDER BY id")


# ---------------------------------------------------------------------------


def test_inventario_con_sicurezza_alta_si_conferma_da_solo(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'inventario')
    _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    rec = _rec(app)
    assert voce.esito == 'importato' and voce.conteggi['inseriti'] == 2
    assert voce.struttura_nome == 'Ospedale Alfa' and voce.import_id == rec['id']
    assert rec['conferma_automatica'] == 1 and rec['imported_by'] == amb['tec']
    assert rec['hash_sha256'] == hashlib.sha256(CSV_INVENTARIO.encode()).hexdigest()
    assert (rec['struttura_id'], rec['divisione_id']) == (amb['alfa'], amb['a1'])
    assert rec['completed_at'] is not None and rec['email_from'] == 'tec@ditta.it'
    nuovi = _q(app, "SELECT * FROM apparecchi WHERE matricola IN ('N-100','N-101')")
    assert len(nuovi) == 2
    assert {a['import_id'] for a in nuovi} == {rec['id']}
    assert {a['created_by'] for a in nuovi} == {amb['tec']}
    ultima = _q(app, "SELECT azione FROM log_attivita ORDER BY id DESC LIMIT 1")[0]
    assert ultima['azione'] == 'import_automatico'


def test_inventario_confermato_entra_negli_inventari_del_messaggio(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'inventario')
    inventari = set()
    _importa(app, amb, 'inventario.csv', CSV_INVENTARIO, inventari)
    assert inventari == {(amb['alfa'], amb['a1'])}


def test_struttura_media_nasce_senza_struttura_e_non_analizza(app, amb, ia, monkeypatch):
    def _esplode(*a, **k):
        raise AssertionError('analisi non prevista')
    monkeypatch.setattr(ai_service, 'analyze_inventory_with_ai', _esplode)
    ia.riconoscimento = _ric(amb, 'inventario', sicurezza='media')
    _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    rec = _rec(app)
    assert voce.esito == 'da_confermare' and 'struttura da assegnare' in voce.nota
    assert voce.struttura_nome is None
    assert rec['struttura_id'] is None and rec['divisione_id'] is None
    assert rec['stato'] == 'pending' and rec['tipo_import'] == 'inventario'
    assert rec['filepath'].startswith('email_senza_struttura/')
    assert os.path.isfile(os.path.join(app.config['UPLOADS_PATH'], rec['filepath']))
    assert json.loads(rec['riconoscimento'])['sicurezza_struttura'] == 'media'
    n_preview = _q(app, "SELECT COUNT(*) n FROM import_preview")[0]['n']
    assert n_preview == 0


def test_divisione_incerta_resta_in_anteprima(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'inventario', divisione=None)
    _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    rec = _rec(app)
    assert (rec['stato'], rec['completed_at'], rec['divisione_id']) == ('completed', None, None)
    assert voce.esito == 'da_confermare' and voce.anomalie
    n_nuovi = _q(app, "SELECT COUNT(*) n FROM apparecchi WHERE matricola IN ('N-100','N-101')")
    assert n_nuovi[0]['n'] == 0


def test_apparecchio_di_altra_divisione_resta_in_anteprima(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'inventario')
    ia.inventario = INVENTARIO + [
        {'descrizione': 'ECG', 'marca': 'Acme', 'modello': 'Due', 'matricola': 'ESI-002'}]
    _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    assert voce.esito == 'da_confermare'
    assert any('altra divisione' in a for a in voce.anomalie)
    assert _rec(app)['completed_at'] is None


def test_verifiche_con_matricole_mancanti_aspettano(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'verifica_elettrica')
    _, voce = _importa(app, amb, 'verifiche.csv', CSV_VERIFICHE)
    rec = _rec(app)
    assert voce.esito == 'in_attesa' and rec['stato'] == 'pending'
    assert rec['attesa_inventario_fino']
    assert "In attesa dell'inventario di Ospedale Alfa/A1 fino al" in rec['errori_dettaglio']
    assert voce.nota and rec['completed_at'] is None


def test_verifiche_dopo_inventario_confermato_non_aspettano(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'verifica_elettrica')
    _, voce = _importa(app, amb, 'verifiche.csv', CSV_VERIFICHE, {(amb['alfa'], amb['a1'])})
    rec = _rec(app)
    assert voce.esito == 'da_confermare' and rec['attesa_inventario_fino'] is None
    assert rec['stato'] == 'completed' and any('MAT-X' in a for a in voce.anomalie)


def test_ia_principale_non_consentita_si_ferma_con_il_messaggio(app, amb, ia):
    from models import execute
    with app.app_context():
        execute("UPDATE strutture SET ia_principale_consentita = 0 WHERE id = ?", (amb['alfa'],))
    ia.riconoscimento = _ric(amb, 'inventario')
    _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    rec = _rec(app)
    assert (rec['stato'], rec['errori_dettaglio']) == ('pending', MESSAGGIO_PRINCIPALE_NON_CONSENTITO)
    assert voce.esito == 'da_confermare'
    assert _q(app, "SELECT COUNT(*) n FROM import_preview")[0]['n'] == 0
    uso = _uso(app)
    assert len(uso) == 1
    assert (uso[0]['origine'], uso[0]['struttura_id'], uso[0]['import_id']) == (
        'email', amb['alfa'], rec['id'])
    assert uso[0]['token_input'] == TOKEN_RICONOSCIMENTO[0]


def test_un_solo_registro_d_uso_per_file_sul_principale(app, amb, ia):
    ia.riconoscimento = _ric(amb, 'inventario')
    _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    rec = _rec(app)
    uso = _uso(app)
    assert len(uso) == 1 and uso[0]['import_id'] == rec['id']
    assert uso[0]['origine'] == 'email'
    assert uso[0]['token_input'] == TOKEN_RICONOSCIMENTO[0] + TOKEN_ANALISI[0]


def test_provider_proprio_registra_solo_il_riconoscimento(app, amb, ia):
    from models import set_struttura_config
    with app.app_context():
        set_struttura_config(amb['alfa'], 'anthropic_api_key', 'chiave-propria-di-test')
    ia.riconoscimento = _ric(amb, 'inventario')
    _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    uso = _uso(app)
    assert len(uso) == 1 and uso[0]['token_input'] == TOKEN_RICONOSCIMENTO[0]
    assert uso[0]['struttura_id'] == amb['alfa']


def test_costo_senza_struttura_solo_nel_log(app, amb, ia, caplog):
    ia.riconoscimento = _ric(amb, 'inventario', struttura=None, divisione=None,
                             sicurezza='bassa')
    with caplog.at_level(logging.INFO):
        _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    assert voce.esito == 'da_confermare'
    assert _uso(app) == [] and 'riconoscimento' in caplog.text


def test_analisi_fallita_da_voce_fallito(app, amb, ia, monkeypatch):
    def _troppo_lungo(*a, **k):
        raise ai_service.TestoTroppoLungo(99999)
    monkeypatch.setattr(ai_service, 'analyze_inventory_with_ai', _troppo_lungo)
    ia.riconoscimento = _ric(amb, 'inventario')
    _, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO)
    rec = _rec(app)
    assert rec['stato'] == 'failed' and voce.esito == 'fallito'
    assert 'troppo lungo' in voce.nota
    assert coda_import.stato() == (0, {})


def test_verbale_pdf_usa_la_logica_di_oggi(app, amb, ia, pdf_verifiche_sintetico):
    ia.riconoscimento = _ric(amb, 'verbale_manutenzione')
    ia.verbali = [{'matricola': 'ESI-001', 'tipo': 'preventiva',
                   'data_intervento': '2026-01-10', 'esito': 'positivo'}]
    with open(pdf_verifiche_sintetico, 'rb') as f:
        dati = f.read()
    _, voce = _importa(app, amb, 'verbale.pdf', dati)
    rec = _rec(app)
    assert rec['tipo_import'] == 'verbale_email' and rec['imported_by'] == amb['tec']
    assert rec['stato'] == 'completed' and rec['hash_sha256']
    man = _q(app, "SELECT * FROM manutenzioni WHERE apparecchio_id = ?", (amb['esi'],))
    assert len(man) == 1 and man[0]['verbale_path']
    assert voce.esito == 'importato' and voce.conteggi['manutenzioni'] == 1
    assert len(_uso(app)) == 1


def test_coda_piena_solleva_senza_scrivere_nulla(app, amb, ia, monkeypatch):
    from import_email import CodaPiena, importa_file, riconosci_file
    monkeypatch.setattr(coda_import, 'prenota', lambda *a, **k: False)
    ia.riconoscimento = _ric(amb, 'inventario')
    with app.app_context():
        ctx = _ctx(app, amb)
        fr = riconosci_file(_allegato('inventario.csv', CSV_INVENTARIO), ctx)
        with pytest.raises(CodaPiena):
            importa_file(fr, ctx, set())
    assert _q(app, "SELECT COUNT(*) n FROM import_history")[0]['n'] == 0
    radice = os.path.join(app.config['UPLOADS_PATH'], 'strutture')
    assert not any(files for _, _, files in os.walk(radice))
    assert not os.path.exists(fr.percorso_tmp)


def test_pdf_scansionato_e_modello_solo_testo_non_chiama(app, amb, ia, tmp_path):
    from fpdf import FPDF
    config = app.config['APP_CONFIG']
    config.update({'default_ai_provider': 'openai',
                   'default_openai_api_key': 'chiave-finta-di-test',
                   'default_ai_email_model': 'gpt-3.5-turbo',
                   'default_ai_import_model': 'gpt-3.5-turbo'})
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(10, 10, 50, 50)
    percorso = tmp_path / 'scansione.pdf'
    pdf.output(str(percorso))
    from import_email import riconosci_file
    with app.app_context():
        ctx = _ctx(app, amb)
        fr = riconosci_file(_allegato('scansione.pdf', percorso.read_bytes()), ctx)
    assert fr.scansionato
    assert fr.riconoscimento.sicurezza_struttura == 'bassa' and ia.chiamate == []
    assert 'non legge i PDF' in fr.riconoscimento.motivo


def test_struttura_fissa_salta_il_riconoscimento_della_struttura(app, amb, ia):
    ia.riconoscimento = {'struttura_id': None, 'divisione_id': amb['b1'],
                         'sicurezza': 'alta', 'motivo': '', 'tipo': 'inventario'}
    fr, voce = _importa(app, amb, 'inventario.csv', CSV_INVENTARIO,
                        struttura_fissa=amb['beta'])
    assert fr.riconoscimento.struttura_id == amb['beta'] and fr.riconoscimento.tutto_alto()
    assert voce.esito == 'importato' and _rec(app)['struttura_id'] == amb['beta']
