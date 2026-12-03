"""L'esecuzione di un import fuori dalla richiesta HTTP.

Dalla 3.0.0 un import puo' essere confermato anche dal flusso della posta e
dallo scheduler, dove non esistono `g` ne' `request`: chi esegue arriva come
`Esecutore` esplicito, le scelte fatte a mano come `Scelte`. Ogni riga
inserita porta l'`import_id` da cui nasce, base dell'annullamento.
"""
import json

import pytest
from werkzeug.security import generate_password_hash

from import_esecuzione import Esecutore, Scelte, chiudi_import, esegui_import


def entra(client, indirizzo):
    client.post('/login', data={'email': indirizzo, 'password': 'Passw0rd!'})


@pytest.fixture
def ambiente(app):
    """Struttura A con due divisioni, un apparecchio, un admin e un tecnico;
    struttura B con il suo admin, estraneo all'apparecchio."""
    from models import execute
    with app.app_context():
        sid = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica A','EA',1)").lastrowid
        sid_b = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Clinica B','EB',1)").lastrowid
        d1 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div 1','ED1',?)", (sid,)).lastrowid
        d2 = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div 2','ED2',?)", (sid,)).lastrowid
        db_ = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Div B','EDB',?)",
                      (sid_b,)).lastrowid
        pw = generate_password_hash('Passw0rd!')
        admin = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('adminesec@i.it',?,'A','A','admin',?,0)", (pw, sid)).lastrowid
        admin_b = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('adminesecb@i.it',?,'A','B','admin',?,0)", (pw, sid_b)).lastrowid
        tecnico = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tecesec@i.it',?,'T','A','tecnico',0)", (pw,)).lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)", (tecnico, sid))
        aid = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,"
            "descrizione,ubicazione,stato) "
            "VALUES (?,?,'ESI-001','Acme','Uno','Monitor','Sala 1','funzionante')", (d1, sid)
        ).lastrowid
    return {'sid': sid, 'sid_b': sid_b, 'd1': d1, 'd2': d2, 'db': db_, 'admin': admin,
            'admin_b': admin_b, 'tecnico': tecnico, 'aid': aid}


def _import_con_righe(app, ambiente, tipo, righe):
    """Un import in anteprima (`completed`, `completed_at NULL`) con le sue
    righe. `righe`: lista di (dati, apparecchio_match_id). Restituisce
    (record, ids delle righe)."""
    from models import execute, query_one
    with app.app_context():
        import_id = execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, divisione_id, struttura_id, stato, imported_by)
               VALUES (?, 'f.csv', 'x/f.csv', ?, ?, 'completed', ?)""",
            (tipo, ambiente['d1'], ambiente['sid'], ambiente['admin'])
        ).lastrowid
        ids = []
        for numero, (dati, match) in enumerate(righe, start=1):
            ids.append(execute(
                """INSERT INTO import_preview
                   (import_id, riga_numero, dati_estratti, apparecchio_match_id,
                    match_confidence, stato)
                   VALUES (?, ?, ?, ?, 1.0, 'pending')""",
                (import_id, numero, json.dumps(dati), match)
            ).lastrowid)
        rec = query_one("SELECT * FROM import_history WHERE id = ?", (import_id,))
    return rec, ids


def _nuove_schede():
    return [
        ({'marca': 'Beta', 'modello': 'B1', 'matricola': 'NUOVA-1'}, None),
        ({'marca': 'Beta', 'modello': 'B2', 'matricola': 'NUOVA-2'}, None),
    ]


def _uploads(app):
    return app.config['UPLOADS_PATH']


def test_esecuzione_senza_richiesta(app, ambiente):
    from models import query_all
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    with app.app_context():
        esito = esegui_import(rec, ids, Esecutore(ambiente['admin'], 'admin', ambiente['sid']),
                              uploads_path=_uploads(app))
        schede = query_all("SELECT * FROM apparecchi WHERE matricola LIKE 'NUOVA-%'")
    assert esito.importate == 2 and esito.errori == 0
    assert len(esito.apparecchi_inseriti) == 2
    assert {s['created_by'] for s in schede} == {ambiente['admin']}
    assert {s['struttura_id'] for s in schede} == {ambiente['sid']}


def test_import_id_sulle_righe_inserite(app, ambiente):
    from models import query_all
    esecutore = Esecutore(ambiente['admin'], 'admin', ambiente['sid'])

    rec_inv, ids_inv = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    rec_ver, ids_ver = _import_con_righe(app, ambiente, 'verifica_elettrica', [
        ({'matricola': 'CREA-1', 'data_verifica': '2026-01-10', 'esito': 'positivo'}, None),
    ])
    rec_man, ids_man = _import_con_righe(app, ambiente, 'verbale_manutenzione', [
        ({'matricola': 'ESI-001', 'tipo': 'preventiva', 'data_intervento': '2026-02-01'},
         ambiente['aid']),
    ])
    scelte = Scelte(apparecchio={}, crea_nuovo={ids_ver[0]: {
        'marca': 'Gamma', 'modello': 'G1', 'matricola': 'CREA-1',
        'descrizione': 'Nuovo', 'divisione_id': ambiente['d1']}})

    with app.app_context():
        e_inv = esegui_import(rec_inv, ids_inv, esecutore, uploads_path=_uploads(app))
        e_ver = esegui_import(rec_ver, ids_ver, esecutore, scelte, uploads_path=_uploads(app))
        e_man = esegui_import(rec_man, ids_man, esecutore, uploads_path=_uploads(app))
        app_inv = query_all("SELECT import_id FROM apparecchi WHERE matricola LIKE 'NUOVA-%'")
        app_ver = query_all("SELECT import_id FROM apparecchi WHERE matricola = 'CREA-1'")
        verifiche = query_all("SELECT id, import_id FROM verifiche")
        manutenzioni = query_all("SELECT id, import_id FROM manutenzioni")

    assert e_inv.importate == 2 and e_ver.importate == 1 and e_man.importate == 1
    assert {r['import_id'] for r in app_inv} == {rec_inv['id']}
    assert {r['import_id'] for r in app_ver} == {rec_ver['id']}
    assert {r['import_id'] for r in verifiche} == {rec_ver['id']}
    assert {r['import_id'] for r in manutenzioni} == {rec_man['id']}
    assert e_ver.verifiche_inserite == [verifiche[0]['id']]
    assert len(e_ver.apparecchi_inseriti) == 1
    assert e_man.manutenzioni_inserite == [manutenzioni[0]['id']]


def test_apparecchio_invariato_non_aggiornato(app, ambiente):
    from models import query_one
    rec, ids = _import_con_righe(app, ambiente, 'inventario', [
        ({'descrizione': 'Altro testo', 'ubicazione': 'Sala 1'}, ambiente['aid']),
    ])
    with app.app_context():
        esito = esegui_import(rec, ids, Esecutore(ambiente['admin'], 'admin', ambiente['sid']),
                              uploads_path=_uploads(app))
        scheda = query_one("SELECT * FROM apparecchi WHERE id = ?", (ambiente['aid'],))
    assert esito.importate == 1
    assert esito.apparecchi_invariati == [ambiente['aid']]
    assert esito.apparecchi_aggiornati == []
    assert scheda['updated_by'] is None
    assert scheda['descrizione'] == 'Monitor'


def test_apparecchio_aggiornato_elencato(app, ambiente):
    from models import query_one
    rec, ids = _import_con_righe(app, ambiente, 'inventario', [
        ({'ubicazione': 'Sala 2'}, ambiente['aid']),
    ])
    with app.app_context():
        esito = esegui_import(rec, ids, Esecutore(ambiente['admin'], 'admin', ambiente['sid']),
                              uploads_path=_uploads(app))
        scheda = query_one("SELECT * FROM apparecchi WHERE id = ?", (ambiente['aid'],))
    assert esito.apparecchi_aggiornati == [ambiente['aid']]
    assert esito.apparecchi_invariati == []
    assert scheda['updated_by'] == ambiente['admin']
    assert scheda['ubicazione'] == 'Sala 2'


def test_esecutore_di_altra_struttura_non_tocca_l_apparecchio(app, ambiente):
    """Import della struttura B il cui match punta a un apparecchio di A
    (analisi difettosa): l'esecutore di B non deve scriverci sopra."""
    from models import execute, query_one
    rec, ids = _import_con_righe(app, ambiente, 'verifica_elettrica', [
        ({'matricola': 'ESI-001', 'data_verifica': '2026-01-10', 'esito': 'positivo'},
         ambiente['aid']),
    ])
    with app.app_context():
        execute("UPDATE import_history SET struttura_id = ?, divisione_id = ? WHERE id = ?",
                (ambiente['sid_b'], ambiente['db'], rec['id']))
        rec = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
        esito = esegui_import(rec, ids,
                              Esecutore(ambiente['admin_b'], 'admin', ambiente['sid_b']),
                              uploads_path=_uploads(app))
        n = query_one("SELECT COUNT(*) AS n FROM verifiche")['n']
        riga = query_one("SELECT stato FROM import_preview WHERE id = ?", (ids[0],))
    assert esito.importate == 0 and esito.errori == 1
    assert n == 0
    assert riga['stato'] == 'rejected'


def test_tipo_import_sconosciuto(app, ambiente):
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    rec = dict(rec, tipo_import='sconosciuto')
    with app.app_context():
        with pytest.raises(ValueError):
            esegui_import(rec, ids, Esecutore(ambiente['admin'], 'admin', ambiente['sid']),
                          uploads_path=_uploads(app))


def test_chiudi_import_automatico(app, ambiente):
    from models import execute, query_one
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    esecutore = Esecutore(ambiente['tecnico'], 'tecnico', ambiente['sid'])
    with app.app_context():
        execute("UPDATE import_history SET attesa_inventario_fino = '2026-12-04 10:00:00' "
                "WHERE id = ?", (rec['id'],))
        esito = esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        chiudi_import(rec, esito, esecutore, automatica=True)
        dopo = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
        log = query_one("SELECT * FROM log_attivita ORDER BY id DESC LIMIT 1")
    assert (dopo['conferma_automatica'], dopo['attesa_inventario_fino']) == (1, None)
    assert dopo['completed_at']
    assert dopo['stato'] == 'completed'
    assert (dopo['righe_importate'], dopo['righe_errori']) == (2, 0)
    assert log['azione'] == 'import_automatico'
    assert log['struttura_id'] == ambiente['sid']
    assert log['utente_id'] == ambiente['tecnico']
    assert log['entita_id'] == rec['id']


def test_chiudi_import_manuale(app, ambiente):
    from models import query_one
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    esecutore = Esecutore(ambiente['admin'], 'admin', ambiente['sid'])
    with app.app_context():
        esito = esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        chiudi_import(rec, esito, esecutore)
        dopo = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
        log = query_one("SELECT * FROM log_attivita ORDER BY id DESC LIMIT 1")
    assert dopo['conferma_automatica'] == 0
    assert log['azione'] == 'import_esecuzione'


def test_rotta_esegui_invariata(client, app, ambiente):
    from models import execute, query_all, query_one
    # 3.0.3: con un apparecchio della divisione assente dall'inventario la
    # rotta torna all'anteprima; qui la divisione non ne ha.
    with app.app_context():
        execute("UPDATE apparecchi SET stato = 'dismesso' WHERE id = ?", (ambiente['aid'],))
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    entra(client, 'adminesec@i.it')
    risposta = client.post(f'/import/{rec["id"]}/esegui',
                           data={'selected': [str(i) for i in ids]})
    assert risposta.status_code == 302
    assert '/apparecchi' in risposta.headers['Location']
    pagina = client.get(risposta.headers['Location']).data.decode('utf-8')
    assert 'Import completato: 2 importati, 0 errori.' in pagina
    with app.app_context():
        schede = query_all("SELECT import_id FROM apparecchi WHERE matricola LIKE 'NUOVA-%'")
        dopo = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
        log = query_one("SELECT * FROM log_attivita WHERE azione = 'import_esecuzione' "
                        "ORDER BY id DESC LIMIT 1")
    assert {s['import_id'] for s in schede} == {rec['id']}
    assert dopo['completed_at'] and dopo['conferma_automatica'] == 0
    assert log['struttura_id'] == ambiente['sid']


def test_conferma_email_scrive_import_id(client, app, ambiente):
    from models import execute, query_one
    with app.app_context():
        import_id = execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, struttura_id, stato, imported_by)
               VALUES ('verbale_email', 'v.pdf', 'x/v.pdf', ?, 'pending', ?)""",
            (ambiente['sid'], ambiente['admin'])
        ).lastrowid
        preview_id = execute(
            """INSERT INTO import_preview
               (import_id, riga_numero, dati_estratti, stato)
               VALUES (?, 1, '{"matricola":"ESI-001"}', 'pending')""",
            (import_id,)
        ).lastrowid
    entra(client, 'adminesec@i.it')
    client.post(f'/import/email/{import_id}/conferma', data={
        'preview_id': str(preview_id), 'apparecchio_id': str(ambiente['aid']),
        'tipo': 'preventiva', 'data_intervento': '2026-03-01',
    })
    with app.app_context():
        manutenzione = query_one("SELECT * FROM manutenzioni WHERE apparecchio_id = ?",
                                 (ambiente['aid'],))
    assert manutenzione is not None
    assert manutenzione['import_id'] == import_id


# ---------------------------------------------------------------------------
# Correzioni round 1: perimetro dell'import e riesecuzione
# ---------------------------------------------------------------------------

def _conteggi():
    from models import query_one
    return tuple(query_one(f"SELECT COUNT(*) AS n FROM {t}")['n']
                 for t in ('apparecchi', 'verifiche', 'manutenzioni'))


def test_import_senza_struttura_rifiutato(app, ambiente):
    from import_esecuzione import ImportNonEseguibile
    from models import execute, query_one
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    with app.app_context():
        execute("UPDATE import_history SET struttura_id = NULL WHERE id = ?", (rec['id'],))
        prima = _conteggi()
        with pytest.raises(ImportNonEseguibile):
            esegui_import(dict(rec, struttura_id=None), ids,
                          Esecutore(ambiente['admin'], 'admin', ambiente['sid']),
                          uploads_path=_uploads(app))
        assert _conteggi() == prima
        assert query_one("SELECT stato FROM import_preview WHERE id = ?",
                         (ids[0],))['stato'] == 'pending'


def test_import_di_altra_struttura_rifiutato(app, ambiente):
    from import_esecuzione import ImportNonEseguibile
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    with app.app_context():
        prima = _conteggi()
        for sid in (ambiente['sid_b'], None):
            with pytest.raises(ImportNonEseguibile):
                esegui_import(rec, ids, Esecutore(ambiente['admin_b'], 'admin', sid),
                              uploads_path=_uploads(app))
        assert _conteggi() == prima


def test_import_confermato_non_si_riesegue(app, ambiente):
    from import_esecuzione import ImportNonEseguibile
    from models import execute, query_one
    rec, ids = _import_con_righe(app, ambiente, 'verbale_manutenzione', [
        ({'matricola': 'ESI-001', 'tipo': 'preventiva', 'data_intervento': '2026-02-01'},
         ambiente['aid']),
    ])
    esecutore = Esecutore(ambiente['tecnico'], 'tecnico', ambiente['sid'])
    with app.app_context():
        esito = esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        chiudi_import(rec, esito, esecutore, automatica=True)
        # Anche con le righe di nuovo "pending", un import confermato non riparte.
        execute("UPDATE import_preview SET stato = 'pending' WHERE import_id = ?", (rec['id'],))
        prima = _conteggi()
        with pytest.raises(ImportNonEseguibile):
            esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        assert _conteggi() == prima
        assert query_one("SELECT conferma_automatica FROM import_history WHERE id = ?",
                         (rec['id'],))['conferma_automatica'] == 1


def test_import_annullato_non_si_esegue(app, ambiente):
    from import_esecuzione import ImportNonEseguibile
    from models import execute
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    with app.app_context():
        execute("UPDATE import_history SET annullato_il = datetime('now') WHERE id = ?",
                (rec['id'],))
        prima = _conteggi()
        with pytest.raises(ImportNonEseguibile):
            esegui_import(rec, ids, Esecutore(ambiente['admin'], 'admin', ambiente['sid']),
                          uploads_path=_uploads(app))
        assert _conteggi() == prima


def test_rotta_doppio_post_non_duplica(client, app, ambiente):
    from models import query_one
    rec, ids = _import_con_righe(app, ambiente, 'verifica_elettrica', [
        ({'matricola': 'ESI-001', 'data_verifica': '2026-01-10', 'esito': 'positivo'},
         ambiente['aid']),
    ])
    entra(client, 'adminesec@i.it')
    dati = {'selected': [str(i) for i in ids]}
    client.post(f'/import/{rec["id"]}/esegui', data=dati)
    risposta = client.post(f'/import/{rec["id"]}/esegui', data=dati, follow_redirects=True)
    assert risposta.status_code == 200
    assert "Import gia' confermato." in risposta.data.decode('utf-8').replace('&#39;', "'")
    with app.app_context():
        n = query_one("SELECT COUNT(*) AS n FROM verifiche WHERE import_id = ?",
                      (rec['id'],))['n']
    assert n == 1


def test_rotta_superadmin_senza_impersonazione(client, app, ambiente):
    """Il superadmin che non impersona nessuno esegue nella struttura dell'import."""
    from models import execute, query_all
    with app.app_context():
        execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('superesec@i.it',?,'S','A','superadmin',0)",
            (generate_password_hash('Passw0rd!'),))
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    entra(client, 'superesec@i.it')
    client.post(f'/import/{rec["id"]}/esegui', data={'selected': [str(i) for i in ids]})
    with app.app_context():
        schede = query_all("SELECT struttura_id, import_id FROM apparecchi "
                           "WHERE matricola LIKE 'NUOVA-%'")
    assert len(schede) == 2
    assert {(s['struttura_id'], s['import_id']) for s in schede} == {(ambiente['sid'], rec['id'])}


# 3.0.1: due conferme dello stesso import che superano entrambe il controllo
# iniziale (stesso istante) non devono scrivere due volte le stesse righe.
# Si simula l'intreccio eseguendo due volte prima di chiudere.

@pytest.mark.parametrize('tipo, righe', [
    ('inventario', _nuove_schede()),
    ('verbale_manutenzione', [
        ({'matricola': 'ESI-001', 'tipo': 'preventiva', 'data_intervento': '2026-02-01'}, 'AID')]),
    ('verifica_elettrica', [
        ({'matricola': 'ESI-001', 'data_verifica': '2026-01-10', 'esito': 'positivo'}, 'AID')]),
])
def test_due_esecuzioni_intrecciate_non_duplicano(app, ambiente, tipo, righe):
    righe = [(dati, ambiente['aid'] if match == 'AID' else match) for dati, match in righe]
    rec, ids = _import_con_righe(app, ambiente, tipo, righe)
    esecutore = Esecutore(ambiente['admin'], 'admin', ambiente['sid'])
    with app.app_context():
        prima = _conteggi()
        primo = esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        dopo_primo = _conteggi()
        secondo = esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        assert _conteggi() == dopo_primo != prima
    assert primo.importate == len(ids)
    assert (secondo.importate, secondo.errori) == (0, 0)


def test_chiudere_due_volte_non_riscrive_i_conteggi(app, ambiente):
    from import_esecuzione import EsitoEsecuzione
    from models import query_one, query_all
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    esecutore = Esecutore(ambiente['admin'], 'admin', ambiente['sid'])
    with app.app_context():
        esito = esegui_import(rec, ids, esecutore, uploads_path=_uploads(app))
        chiudi_import(rec, esito, esecutore, automatica=True)
        chiudi_import(rec, EsitoEsecuzione(), esecutore)
        dopo = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
        voci = query_all("SELECT 1 FROM log_attivita WHERE entita = 'import_history'"
                         " AND entita_id = ? AND azione LIKE 'import_%'", (rec['id'],))
    assert (dopo['righe_importate'], dopo['conferma_automatica']) == (2, 1)
    assert len(voci) == 1


# ---------------------------------------------------------------------------
# 3.0.3: apparecchi della divisione non presenti nell'inventario
# ---------------------------------------------------------------------------

def test_anteprima_inventario_mostra_assenti(client, app, ambiente):
    rec, _ = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    entra(client, 'adminesec@i.it')
    pagina = client.get(f'/import/{rec["id"]}/preview').data.decode('utf-8')
    assert "non presenti nell&#39;inventario" in pagina or \
        "non presenti nell'inventario" in pagina
    assert 'ESI-001' in pagina and f'/apparecchi/{ambiente["aid"]}' in pagina
    assert 'id="assenti"' in pagina


def test_anteprima_inventario_tutto_abbinato_senza_sezione(client, app, ambiente):
    righe = _nuove_schede() + [({'marca': 'Acme', 'modello': 'Uno',
                                 'matricola': 'ESI-001'}, ambiente['aid'])]
    rec, _ = _import_con_righe(app, ambiente, 'inventario', righe)
    entra(client, 'adminesec@i.it')
    pagina = client.get(f'/import/{rec["id"]}/preview').data.decode('utf-8')
    assert 'id="assenti"' not in pagina


def test_anteprima_verifica_senza_sezione(client, app, ambiente):
    rec, _ = _import_con_righe(app, ambiente, 'verifica_elettrica', [
        ({'matricola': 'ALTRA-9', 'data_verifica': '2026-01-10', 'esito': 'positivo'}, None)])
    entra(client, 'adminesec@i.it')
    pagina = client.get(f'/import/{rec["id"]}/preview').data.decode('utf-8')
    assert 'id="assenti"' not in pagina


def test_esegui_inventario_con_assenti_torna_all_anteprima(client, app, ambiente):
    from models import query_one
    rec, ids = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    entra(client, 'adminesec@i.it')
    risposta = client.post(f'/import/{rec["id"]}/esegui',
                           data={'selected': [str(i) for i in ids]})
    assert risposta.status_code == 302
    assert risposta.headers['Location'].endswith(f'/import/{rec["id"]}/preview#assenti')
    pagina = client.get(risposta.headers['Location']).data.decode('utf-8')
    assert 'ESI-001' in pagina
    with app.app_context():
        assert query_one("SELECT stato FROM apparecchi WHERE id = ?",
                         (ambiente['aid'],))['stato'] == 'funzionante'


def _utente_di_d1(app, ambiente):
    from models import execute
    with app.app_context():
        uid = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,"
            "primo_accesso) VALUES ('utented1@i.it',?,'U','D','utente',?,0)",
            (generate_password_hash('Passw0rd!'), ambiente['sid'])).lastrowid
        execute("INSERT INTO utenti_divisioni (utente_id, divisione_id, ruolo_divisione) "
                "VALUES (?, ?, 'utente')", (uid, ambiente['d1']))


def test_utente_vede_assenti_solo_sull_inventario(client, app, ambiente):
    _utente_di_d1(app, ambiente)
    inv, _ = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    ver, _ = _import_con_righe(app, ambiente, 'verifica_elettrica', [
        ({'matricola': 'ALTRA-9', 'data_verifica': '2026-01-10', 'esito': 'positivo'}, None)])
    entra(client, 'utented1@i.it')
    pagina_inv = client.get(f'/import/{inv["id"]}/preview').data.decode('utf-8')
    pagina_ver = client.get(f'/import/{ver["id"]}/preview').data.decode('utf-8')
    assert 'id="assenti"' in pagina_inv and 'ESI-001' in pagina_inv
    assert 'id="assenti"' not in pagina_ver


def test_import_annullato_senza_sezione(client, app, ambiente):
    from models import execute
    rec, _ = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    with app.app_context():
        execute("UPDATE import_history SET completed_at = datetime('now'), "
                "annullato_il = datetime('now') WHERE id = ?", (rec['id'],))
    entra(client, 'adminesec@i.it')
    pagina = client.get(f'/import/{rec["id"]}/preview').data.decode('utf-8')
    assert 'id="assenti"' not in pagina


def test_matricola_con_html_escapata(client, app, ambiente):
    from models import execute
    with app.app_context():
        execute("UPDATE apparecchi SET matricola = '<b>X-1</b>' WHERE id = ?",
                (ambiente['aid'],))
    rec, _ = _import_con_righe(app, ambiente, 'inventario', _nuove_schede())
    entra(client, 'adminesec@i.it')
    pagina = client.get(f'/import/{rec["id"]}/preview').data.decode('utf-8')
    assert '<b>X-1</b>' not in pagina and '&lt;b&gt;X-1&lt;/b&gt;' in pagina
