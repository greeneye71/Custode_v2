"""Annullamento di un import confermato automaticamente (3.0.0)."""
import json
import os
from datetime import datetime, timedelta

import pytest
from werkzeug.security import generate_password_hash

from annulla_import import AnnullamentoRifiutato, annulla, valuta


def entra(client, email):
    client.post('/login', data={'email': email, 'password': 'Passw0rd!'})


def _anteprima(app, amb, tipo, righe):
    """righe: lista di (dati, match_id, confidenza). Restituisce il record."""
    from models import execute, query_one
    with app.app_context():
        iid = execute(
            "INSERT INTO import_history (tipo_import, filename, filepath, divisione_id, "
            "struttura_id, stato, imported_by) VALUES (?, 'f.pdf', 'x/f.pdf', ?, ?, 'completed', ?)",
            (tipo, amb['did'], amb['sid'], amb['tec'])).lastrowid
        for n, (dati, match, conf) in enumerate(righe, start=1):
            execute(
                "INSERT INTO import_preview (import_id, riga_numero, dati_estratti, "
                "apparecchio_match_id, match_confidence, stato) VALUES (?,?,?,?,?,'pending')",
                (iid, n, json.dumps(dati), match, conf))
        return query_one("SELECT * FROM import_history WHERE id = ?", (iid,))


def _conferma(app, amb, rec):
    from conferma_automatica import conferma
    from import_esecuzione import Esecutore
    with app.app_context():
        conferma(rec, Esecutore(amb['tec'], 'tecnico', amb['sid']),
                 uploads_path=app.config['UPLOADS_PATH'])


def _id_apparecchio(app, matricola):
    from models import query_one
    with app.app_context():
        r = query_one("SELECT id FROM apparecchi WHERE matricola = ?", (matricola,))
    return r['id'] if r else None


@pytest.fixture
def amb(app):
    """Alfa con un apparecchio gia' presente (MAT-0), un inventario automatico
    (MAT-1 e MAT-2 nuovi, MAT-0 aggiornato) e un import di verifiche automatico
    abbinato a MAT-0, l'apparecchio che esisteva prima dell'inventario."""
    from models import execute, query_one
    with app.app_context():
        hash_pw = generate_password_hash('Passw0rd!')
        sid = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Alfa','AL',1)").lastrowid
        beta = execute("INSERT INTO strutture (nome,codice,attiva) VALUES ('Beta','BE',1)").lastrowid
        did = execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('Rep','REP',?)",
                      (sid,)).lastrowid
        execute("INSERT INTO divisioni (nome,codice,struttura_id) VALUES ('RepB','REPB',?)", (beta,))
        tec = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
            "VALUES ('tec@i.it',?,'T','A','tecnico',0)", (hash_pw,)).lastrowid
        execute("INSERT INTO tecnici_strutture (tecnico_id,struttura_id) VALUES (?,?)", (tec, sid))
        admin = execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('admin@alfa.it',?,'A','A','admin',?,0)", (hash_pw, sid)).lastrowid
        execute(
            "INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,struttura_id,primo_accesso) "
            "VALUES ('admin@beta.it',?,'A','B','admin',?,0)", (hash_pw, beta))
        esistente = execute(
            "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
            "VALUES (?,?,'MAT-0','Acme','Zero','funzionante')", (did, sid)).lastrowid
    a = {'sid': sid, 'beta': beta, 'did': did, 'tec': tec, 'admin': admin,
         'esistente': esistente}

    inv = _anteprima(app, a, 'inventario', [
        ({'marca': 'Acme', 'modello': 'Uno', 'matricola': 'MAT-1'}, None, 0),
        ({'marca': 'Acme', 'modello': 'Due', 'matricola': 'MAT-2'}, None, 0),
        ({'marca': 'Acme', 'modello': 'Zero', 'matricola': 'MAT-0',
          'ubicazione': 'Sala 3'}, esistente, 1.0),
    ])
    _conferma(app, a, inv)

    pagine = os.path.join(app.config['UPLOADS_PATH'], 'tmp')
    os.makedirs(pagine, exist_ok=True)
    with open(os.path.join(pagine, 'pagina1.pdf'), 'wb') as f:
        f.write(b'%PDF-1.4 finto')
    ver = _anteprima(app, a, 'verifica_elettrica', [
        ({'matricola': 'MAT-0', 'data_verifica': '2026-11-10', 'esito': 'positivo',
          '_page_file': 'tmp/pagina1.pdf'}, esistente, 1.0),
    ])
    _conferma(app, a, ver)

    with app.app_context():
        completato = query_one("SELECT completed_at FROM import_history WHERE id = ?",
                               (inv['id'],))['completed_at']
    a.update(inv=inv['id'], ver=ver['id'],
             completato=datetime.strptime(completato, '%Y-%m-%d %H:%M:%S'))
    a['adesso'] = a['completato'] + timedelta(days=1)
    a['mat1'] = _id_apparecchio(app, 'MAT-1')
    a['mat2'] = _id_apparecchio(app, 'MAT-2')
    return a


def _testo(v):
    return ' '.join(v.motivi)


# ---------------------------------------------------------------------------
# Modulo
# ---------------------------------------------------------------------------

def test_annulla_cancella_solo_le_righe_inserite(conn, amb):
    v, file = annulla(conn, amb['inv'], amb['adesso'])
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM apparecchi WHERE import_id = ?",
                        (amb['inv'],)).fetchone()[0] == 0
    esistente = conn.execute("SELECT * FROM apparecchi WHERE id = ?",
                             (amb['esistente'],)).fetchone()
    assert esistente is not None and esistente['ubicazione'] == 'Sala 3'
    rec = conn.execute("SELECT annullato_il FROM import_history WHERE id = ?",
                       (amb['inv'],)).fetchone()
    assert rec['annullato_il'] and len(v.aggiornati) == 1
    assert {a['matricola'] for a in v.apparecchi} == {'MAT-1', 'MAT-2'}
    # La verifica dell'altro import, su MAT-0, resta.
    assert conn.execute("SELECT COUNT(*) FROM verifiche WHERE import_id = ?",
                        (amb['ver'],)).fetchone()[0] == 1
    assert file == []


def test_annulla_verifiche_restituisce_i_file(conn, amb):
    v, file = annulla(conn, amb['ver'], amb['adesso'])
    conn.commit()
    assert len(v.verifiche) == 1 and v.apparecchi == [] and v.aggiornati == []
    assert len(file) == 1 and file[0].endswith('pagina1.pdf')
    assert conn.execute("SELECT COUNT(*) FROM verifiche").fetchone()[0] == 0


def test_rifiutato_dopo_sette_giorni(conn, amb):
    v = valuta(conn, amb['inv'], amb['completato'] + timedelta(days=8))
    assert not v.annullabile and '7 giorni' in _testo(v)


def test_rifiutato_se_non_automatico(conn, amb):
    conn.execute("UPDATE import_history SET conferma_automatica = 0 WHERE id = ?", (amb['inv'],))
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile and 'automatic' in _testo(v)


def test_rifiutato_se_gia_annullato(conn, amb):
    annulla(conn, amb['inv'], amb['adesso'])
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile and 'annullato' in _testo(v)
    with pytest.raises(AnnullamentoRifiutato) as e:
        annulla(conn, amb['inv'], amb['adesso'])
    assert e.value.motivi


def test_rifiutato_con_manutenzione_aggiunta_dopo(conn, amb):
    conn.execute(
        "INSERT INTO manutenzioni (apparecchio_id, tipo, data_intervento) "
        "VALUES (?, 'preventiva', '2026-11-20')", (amb['mat1'],))
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile
    assert any('manutenz' in m and 'MAT-1' in m for m in v.motivi)


def test_rifiutato_con_documento_accessorio_o_verifica_di_altro_import(conn, amb):
    conn.execute(
        "INSERT INTO documenti (apparecchio_id, tipo, filename, filepath) "
        "VALUES (?, 'manuale', 'm.pdf', 'x/m.pdf')", (amb['mat1'],))
    conn.execute("INSERT INTO accessori (apparecchio_id, descrizione) VALUES (?, 'Cavo')",
                 (amb['mat2'],))
    conn.execute(
        "INSERT INTO verifiche (apparecchio_id, data_verifica, esito) "
        "VALUES (?, '2026-11-20', 'positivo')", (amb['mat2'],))
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile
    assert any('document' in m and 'MAT-1' in m for m in v.motivi)
    assert any('accessor' in m and 'MAT-2' in m for m in v.motivi)
    assert any('verific' in m and 'MAT-2' in m for m in v.motivi)


def test_bloccato_da_verifiche_di_altro_import_sui_nuovi_apparecchi(app, conn, amb):
    """P9: verifiche di un altro import abbinate ai NUOVI apparecchi dell'inventario."""
    altro = _anteprima(app, amb, 'verifica_elettrica', [
        ({'matricola': 'MAT-1', 'data_verifica': '2026-11-11', 'esito': 'positivo'},
         amb['mat1'], 1.0),
    ])
    _conferma(app, amb, altro)
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile
    assert any('verific' in m and 'MAT-1' in m for m in v.motivi)
    with pytest.raises(AnnullamentoRifiutato):
        annulla(conn, amb['inv'], amb['adesso'])
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM apparecchi WHERE import_id = ?",
                        (amb['inv'],)).fetchone()[0] == 2


def test_rifiutato_se_apparecchio_modificato(conn, amb):
    conn.execute("UPDATE apparecchi SET updated_by = ? WHERE id = ?", (amb['admin'], amb['mat2']))
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile and any('MAT-2' in m for m in v.motivi)


def test_rifiutato_se_verifica_modificata(conn, amb):
    vid = conn.execute("SELECT id FROM verifiche WHERE import_id = ?", (amb['ver'],)).fetchone()[0]
    conn.execute(
        "INSERT INTO log_attivita (utente_id, azione, entita, entita_id, struttura_id) "
        "VALUES (?, 'modifica', 'verifiche', ?, ?)", (amb['admin'], vid, amb['sid']))
    conn.commit()
    v = valuta(conn, amb['ver'], amb['adesso'])
    assert not v.annullabile and any('MAT-0' in m for m in v.motivi)


def test_annulla_con_verifiche_in_attesa_abbinate(app, conn, amb):
    attesa = _anteprima(app, amb, 'verifica_elettrica', [
        ({'matricola': 'MAT-1', 'data_verifica': '2026-11-11', 'esito': 'positivo'},
         amb['mat1'], 1.0),
    ])
    conn.execute("UPDATE import_history SET stato = 'pending', completed_at = NULL WHERE id = ?",
                 (attesa['id'],))
    conn.commit()
    annulla(conn, amb['inv'], amb['adesso'])
    conn.commit()
    riga = conn.execute("SELECT apparecchio_match_id FROM import_preview WHERE import_id = ?",
                        (attesa['id'],)).fetchone()
    assert riga['apparecchio_match_id'] is None


def test_import_annullato_non_si_riconferma(app, conn, amb):
    from import_esecuzione import Esecutore, ImportNonEseguibile, esegui_import
    annulla(conn, amb['inv'], amb['adesso'])
    conn.commit()
    with app.app_context():
        from models import query_one
        rec = query_one("SELECT * FROM import_history WHERE id = ?", (amb['inv'],))
        with pytest.raises(ImportNonEseguibile):
            esegui_import(rec, [], Esecutore(amb['tec'], 'tecnico', amb['sid']),
                          uploads_path=app.config['UPLOADS_PATH'])


# ---------------------------------------------------------------------------
# Rotte
# ---------------------------------------------------------------------------

def _finestra_aperta(app, amb):
    """Le rotte usano l'ora reale: porta completed_at a un'ora fa."""
    from models import execute
    with app.app_context():
        execute("UPDATE import_history SET completed_at = datetime('now', '-1 hour') "
                "WHERE id IN (?, ?)", (amb['inv'], amb['ver']))


def test_rotta_get_mostra_conferma_senza_cancellare(client, app, amb):
    _finestra_aperta(app, amb)
    entra(client, 'admin@alfa.it')
    pagina = client.get(f"/import/{amb['inv']}/annulla").get_data(as_text=True)
    assert 'Conferma annullamento' in pagina and 'MAT-1' in pagina
    assert 'csrf_token' in pagina
    from models import query_one
    with app.app_context():
        assert query_one("SELECT COUNT(*) n FROM apparecchi")['n'] == 3


def test_admin_della_struttura_annulla_e_registra(client, app, amb):
    _finestra_aperta(app, amb)
    from models import query_one
    with app.app_context():
        doc = query_one("SELECT documento_path FROM verifiche WHERE import_id = ?",
                        (amb['ver'],))['documento_path']
    percorso = os.path.join(app.config['UPLOADS_PATH'], doc)
    assert os.path.exists(percorso)
    entra(client, 'admin@alfa.it')
    client.post(f"/import/{amb['ver']}/annulla", follow_redirects=True)
    with app.app_context():
        rec = query_one("SELECT annullato_il FROM import_history WHERE id = ?", (amb['ver'],))
        log = query_one("SELECT * FROM log_attivita WHERE azione = 'import_annullato'")
    assert rec['annullato_il']
    assert log and log['struttura_id'] == amb['sid'] and log['entita_id'] == amb['ver']
    assert '0 apparecchi, 1 verifiche cancellati' in log['dettagli']
    assert not os.path.exists(percorso)


@pytest.mark.parametrize('email', ['admin@beta.it', 'tec@i.it'])
def test_admin_di_altra_struttura_e_tecnico_respinti(client, app, amb, email):
    _finestra_aperta(app, amb)
    entra(client, email)
    pagina = client.post(f"/import/{amb['inv']}/annulla",
                         follow_redirects=True).get_data(as_text=True)
    assert 'Import non trovato.' in pagina
    pagina = client.get(f"/import/{amb['inv']}/annulla",
                        follow_redirects=True).get_data(as_text=True)
    assert 'Import non trovato.' in pagina
    from models import query_one
    with app.app_context():
        assert query_one("SELECT annullato_il FROM import_history WHERE id = ?",
                         (amb['inv'],))['annullato_il'] is None


def test_post_bloccato_non_cancella(client, app, amb):
    _finestra_aperta(app, amb)
    from models import execute, query_one
    with app.app_context():
        execute("INSERT INTO accessori (apparecchio_id, descrizione) VALUES (?, 'Cavo')",
                (amb['mat1'],))
    entra(client, 'admin@alfa.it')
    pagina = client.post(f"/import/{amb['inv']}/annulla",
                         follow_redirects=True).get_data(as_text=True)
    assert 'MAT-1' in pagina
    with app.app_context():
        assert query_one("SELECT annullato_il FROM import_history WHERE id = ?",
                         (amb['inv'],))['annullato_il'] is None
        assert query_one("SELECT COUNT(*) n FROM apparecchi")['n'] == 3


def test_storico_mostra_badge_e_pulsante(client, app, amb):
    _finestra_aperta(app, amb)
    entra(client, 'admin@alfa.it')
    pagina = client.get('/import/storico').get_data(as_text=True)
    assert 'Automatico' in pagina and f"/import/{amb['inv']}/annulla" in pagina


def test_storico_badge_annullato_senza_pulsante(client, app, amb):
    _finestra_aperta(app, amb)
    entra(client, 'admin@alfa.it')
    client.post(f"/import/{amb['ver']}/annulla")
    pagina = client.get('/import/storico').get_data(as_text=True)
    assert 'Annullato' in pagina and f"/import/{amb['ver']}/annulla" not in pagina


def test_preview_mostra_mittente_e_motivo(client, app, amb):
    from models import execute
    with app.app_context():
        execute("UPDATE import_history SET email_from = 'lab@fornitore.it', riconoscimento = ? "
                "WHERE id = ?",
                (json.dumps({'struttura_id': amb['sid'], 'divisione_id': amb['did'],
                             'sicurezza_struttura': 'alta', 'sicurezza_divisione': 'alta',
                             'tipo': 'inventario', 'motivo': '<b>Intestazione</b> riconosciuta',
                             'dati_letti': {}}), amb['inv']))
    entra(client, 'admin@alfa.it')
    pagina = client.get(f"/import/{amb['inv']}/preview").get_data(as_text=True)
    assert 'lab@fornitore.it' in pagina and 'Automatico' in pagina
    assert '&lt;b&gt;Intestazione&lt;/b&gt; riconosciuta' in pagina


# ---------------------------------------------------------------------------
# Correzioni round 1
# ---------------------------------------------------------------------------

def test_rifiutato_dopo_fusione_su_scheda_importata(conn, amb):
    """I-1: la fusione non tocca updated_by; senza blocco l'annullamento
    cancellerebbe la superstite e con lei la scheda preesistente fusa."""
    from fusione_service import fondi_apparecchi
    vecchia = conn.execute(
        "INSERT INTO apparecchi (divisione_id,struttura_id,matricola,marca,modello,stato) "
        "VALUES (?,?,'MAT-1X','Acme','Uno','funzionante')", (amb['did'], amb['sid'])).lastrowid
    fondi_apparecchi(conn, amb['mat1'], vecchia)
    # Come fa la rotta di fusione in apparecchi.py.
    conn.execute("INSERT INTO log_attivita (utente_id, azione, entita, entita_id, struttura_id) "
                 "VALUES (?, 'fusione', 'apparecchi', ?, ?)", (amb['admin'], amb['mat1'], amb['sid']))
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile
    assert any('MAT-1' in m and 'modificata' in m for m in v.motivi)
    with pytest.raises(AnnullamentoRifiutato):
        annulla(conn, amb['inv'], amb['adesso'])
    assert conn.execute("SELECT COUNT(*) FROM apparecchi WHERE id = ?",
                        (amb['mat1'],)).fetchone()[0] == 1


def test_manutenzione_dell_import_modificata_blocca(conn, amb):
    """I-2: una manutenzione inserita dall'import e poi modificata (anche solo
    per caricare il verbale) blocca l'annullamento."""
    mid = conn.execute(
        "INSERT INTO manutenzioni (apparecchio_id, tipo, data_intervento, import_id) "
        "VALUES (?, 'preventiva', '2026-11-20', ?)", (amb['mat1'], amb['inv'])).lastrowid
    conn.commit()
    assert valuta(conn, amb['inv'], amb['adesso']).annullabile
    conn.execute("INSERT INTO log_attivita (utente_id, azione, entita, entita_id, struttura_id) "
                 "VALUES (?, 'modifica', 'manutenzioni', ?, ?)", (amb['admin'], mid, amb['sid']))
    conn.commit()
    v = valuta(conn, amb['inv'], amb['adesso'])
    assert not v.annullabile
    assert any('Manutenzione' in m and 'MAT-1' in m for m in v.motivi)


def test_finestra_al_limite_dei_sette_giorni(conn, amb):
    """completed_at e' datetime('now') di SQLite (UTC): il confronto e' in UTC."""
    from datetime import timezone
    limite = amb['completato'] + timedelta(days=7)
    assert valuta(conn, amb['inv'], limite).annullabile
    assert not valuta(conn, amb['inv'], limite + timedelta(seconds=1)).annullabile
    # Un 'adesso' con fuso viene riportato a UTC prima del confronto.
    roma = timezone(timedelta(hours=1))
    assert valuta(conn, amb['inv'],
                  limite.replace(tzinfo=timezone.utc).astimezone(roma)).annullabile


def test_annulla_prende_il_lock_prima_dei_controlli(app, conn, amb, monkeypatch):
    import sqlite3
    import annulla_import
    originale = annulla_import.valuta
    durante = []

    def spia(c, *a):
        # Il lock di scrittura deve esserci gia' mentre si controlla.
        durante.append(c.in_transaction)
        return originale(c, *a)
    monkeypatch.setattr(annulla_import, 'valuta', spia)
    annulla_import.annulla(conn, amb['inv'], amb['adesso'])
    assert durante == [True]
    altra = sqlite3.connect(app.config['DATABASE_PATH'], timeout=0)
    try:
        with pytest.raises(sqlite3.OperationalError):
            altra.execute("INSERT INTO accessori (apparecchio_id, descrizione) VALUES (?, 'x')",
                          (amb['esistente'],))
    finally:
        altra.close()
    conn.rollback()


def test_rifiuto_non_lascia_transazioni_aperte(conn, amb):
    conn.execute("UPDATE import_history SET conferma_automatica = 0 WHERE id = ?", (amb['inv'],))
    conn.commit()
    with pytest.raises(AnnullamentoRifiutato):
        annulla(conn, amb['inv'], amb['adesso'])
    assert not conn.in_transaction


def test_allegato_su_altra_unita_non_da_errore(app):
    from import_bp import _rimuovi_allegati_annullati
    with app.test_request_context():
        _rimuovi_allegati_annullati(['Z:\\fuori\\file.pdf', '../../fuori.pdf'])
