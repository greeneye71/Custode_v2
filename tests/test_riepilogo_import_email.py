"""Riepilogo degli import da email al superadmin e conferma al mittente."""
from dataclasses import replace
from email.mime.text import MIMEText

from werkzeug.security import generate_password_hash

import posta
from riepilogo_import_email import (
    ESITI, RiepilogoMessaggio, VoceFile, componi_conferma_mittente,
    componi_riepilogo, destinatari_riepilogo, invia_riepiloghi)


def _riepilogo():
    importata = VoceFile(
        filename='inventario_alfa.xlsx', esito='importato', import_id=12,
        tipo='inventario', struttura_nome='Alfa', divisione_nome='Reparto',
        motivo="Struttura riconosciuta dal nome del file",
        conteggi={'inseriti': 3, 'aggiornati': 1, 'gia_presenti': 0},
        aggiornati=['MAT-X'], anomalie=['riga 4 senza matricola'])
    attesa = VoceFile(
        filename='verbale_beta.pdf', esito='in_attesa', import_id=13,
        tipo='manutenzione', struttura_nome='Beta',
        motivo='Documento ambiguo', nota='2026-12-03 10:00')
    return RiepilogoMessaggio(
        mittente='tecnico@x.it', mittente_nome='Mario', oggetto='File',
        ricevuto_il='2026-12-02 09:00', voci=[importata, attesa])


def test_esiti_dichiarati():
    assert 'importato' in ESITI and 'rimandato' in ESITI and len(ESITI) == 8


def test_riepilogo_elenca_file_struttura_motivo_conteggi_e_link():
    _, testo = componi_riepilogo(_riepilogo())
    assert 'inventario_alfa.xlsx' in testo and 'Alfa' in testo
    assert 'nome del file' in testo
    assert '/import/12/preview' in testo and '3 inseriti' in testo
    assert 'MAT-X' in testo and 'riga 4' in testo
    assert 'tecnico@x.it' in testo and '2026-12-02 09:00' in testo


def test_oggetto_conta_importati_e_da_confermare():
    r = _riepilogo()
    r.voci[1].esito = 'da_confermare'
    oggetto, _ = componi_riepilogo(r)
    assert oggetto == '[Custode] Import da email: 1 importati, 1 da confermare'


def test_oggetto_mail_rifiutata():
    r = replace(_riepilogo(), rifiutato=True, voci=[])
    oggetto, _ = componi_riepilogo(r)
    assert oggetto == '[Custode] Mail rifiutata da tecnico@x.it'


def test_attesa_mostra_la_scadenza():
    _, testo = componi_riepilogo(_riepilogo())
    assert '2026-12-03 10:00' in testo


def test_conferma_mittente_senza_motivo_ne_anomalie():
    oggetto, testo = componi_conferma_mittente(_riepilogo())
    assert oggetto == 'Custode: ricevuti 2 file'
    assert 'importato in Alfa' in testo and 'in attesa di revisione' in testo
    assert 'nome del file' not in testo and 'MAT-X' not in testo
    assert 'Beta' not in testo and 'riga 4' not in testo
    assert 'ambiguo' not in testo


def test_conferma_mittente_gia_ricevuto_e_non_elaborato():
    r = _riepilogo()
    r.voci = [VoceFile(filename='a.pdf', esito='gia_ricevuto'),
              VoceFile(filename='b.pdf', esito='scartato', motivo='segreto'),
              VoceFile(filename='c.pdf', esito='fallito', struttura_nome='Beta')]
    _, testo = componi_conferma_mittente(r)
    assert 'già ricevuto' in testo and 'non elaborato' in testo
    assert 'segreto' not in testo and 'Beta' not in testo


def _utente(conn, email, ruolo, attivo=1):
    conn.execute(
        "INSERT INTO utenti (email, password_hash, nome, cognome, ruolo, attivo, primo_accesso) "
        "VALUES (?, ?, 'N', 'C', ?, ?, 0)",
        (email, generate_password_hash('x'), ruolo, attivo))
    conn.commit()


def test_destinatari_superadmin_piu_indirizzo_di_sistema_senza_doppioni(conn):
    _utente(conn, 'sa@x.it', 'superadmin')
    assert destinatari_riepilogo(conn, {'email_import_notifiche': 'SA@x.it'}) == ['sa@x.it']
    assert destinatari_riepilogo(conn, {'email_import_notifiche': 'ufficio@x.it'}) == \
        ['sa@x.it', 'ufficio@x.it']
    assert destinatari_riepilogo(conn, {}) == ['sa@x.it']


def test_invio_un_messaggio_per_indirizzo_e_conferma_al_mittente(conn, monkeypatch):
    _utente(conn, 'sa@x.it', 'superadmin')
    invii = []
    monkeypatch.setattr(posta, 'invia', lambda cfg, a, m: invii.append((a, m)) or True)
    invia_riepiloghi({}, conn, _riepilogo(), 'tecnico@x.it')
    assert [a for a, _ in invii] == ['sa@x.it', 'tecnico@x.it']
    assert len({id(m) for _, m in invii}) == 2
    assert all(isinstance(m, MIMEText) for _, m in invii)
    assert invii[1][1]['Subject'].startswith('Custode: ricevuti')


def test_mittente_rifiutato_nessuna_risposta(conn, monkeypatch):
    _utente(conn, 'sa@x.it', 'superadmin')
    invii = []
    monkeypatch.setattr(posta, 'invia', lambda cfg, a, m: invii.append(a) or True)
    invia_riepiloghi({}, conn, replace(_riepilogo(), rifiutato=True), 'estraneo@x.it')
    assert 'estraneo@x.it' not in invii and invii


def test_invio_non_solleva(conn, monkeypatch):
    _utente(conn, 'sa@x.it', 'superadmin')

    def rotto(cfg, a, m):
        raise RuntimeError('smtp giu')
    monkeypatch.setattr(posta, 'invia', rotto)
    invia_riepiloghi({}, conn, _riepilogo(), 'tecnico@x.it')


def test_chiave_di_sistema(client, app, monkeypatch):
    import app as modulo_app
    assert 'email_import_notifiche' in modulo_app.LOCAL_CONFIG_KEYS
    salvate = []
    monkeypatch.setattr(modulo_app, 'save_config', lambda c: salvate.append(dict(c)))
    from models import execute
    with app.app_context():
        execute("INSERT INTO utenti (email,password_hash,nome,cognome,ruolo,primo_accesso) "
                "VALUES ('super@x.it',?,'S','S','superadmin',0)",
                (generate_password_hash('Passw0rd!'),))
    client.post('/login', data={'email': 'super@x.it', 'password': 'Passw0rd!'})
    r = client.post('/admin/configurazione',
                    data={'email_import_notifiche': ' ufficio@x.it '})
    assert r.status_code == 302
    assert salvate and salvate[-1]['email_import_notifiche'] == 'ufficio@x.it'
    assert app.config['APP_CONFIG']['email_import_notifiche'] == 'ufficio@x.it'


# ---------------------------------------------------------------------------
# 3.0.3: apparecchi della divisione non presenti nell'inventario
# ---------------------------------------------------------------------------

def _con_assenti():
    from inventario_assenti import Apparecchio, Assenti
    r = _riepilogo()
    r.voci[0].assenti = Assenti(non_trovati=[
        Apparecchio(41, 'Philips', 'MX40', 'SN-ASSENTE', 'Sala 2')])
    return r


def test_riepilogo_mostra_assenti():
    _, corpo = componi_riepilogo(_con_assenti())
    assert "non presenti nell'inventario" in corpo
    assert 'SN-ASSENTE' in corpo and '/apparecchi/41' in corpo
    assert 'nessuno è stato dismesso' in corpo


def test_conferma_mittente_mostra_assenti():
    _, corpo = componi_conferma_mittente(_con_assenti())
    assert 'SN-ASSENTE' in corpo and '/apparecchi/41' in corpo
    assert 'Motivo' not in corpo and 'Anomalia' not in corpo


def test_senza_assenti_nessuna_sezione():
    from inventario_assenti import Assenti
    r = _riepilogo()
    r.voci[0].assenti = Assenti()
    for _, corpo in (componi_riepilogo(r), componi_conferma_mittente(r)):
        assert "non presenti nell'inventario" not in corpo


def test_oggetto_e_canale_telegram():
    r = _riepilogo()
    r.voci[1].esito = 'da_confermare'
    oggetto, corpo = componi_riepilogo(replace(r, canale='telegram'))
    assert oggetto == '[Custode] Import da Telegram: 1 importati, 1 da confermare'
    assert 'Canale: Telegram' in corpo and 'Oggetto:' not in corpo


def test_destinazione_scelta_dal_tecnico():
    r = _riepilogo()
    r.voci[0].scelta_mittente = True
    _, corpo = componi_riepilogo(r)
    assert 'Destinazione: Alfa / Reparto\n  Destinazione scelta dal tecnico' in corpo
