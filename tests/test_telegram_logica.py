"""Logica del bot Telegram senza Flask (3.1.0): invii, offset, limiti, callback, testi."""
import threading

from inventario_assenti import Apparecchio, Assenti
from riepilogo_import_email import VoceFile, conteggi_testo
from telegram_logica import (
    LIMITE_ASSENTI_CHAT, MAX_BOTTONI, MAX_FILE_INVIO, MAX_TESTO, PAUSA_INVIO,
    TESTO_AIUTO, TESTO_ALTRO, TESTO_CODA_PIENA, TESTO_CODICE_ERRATO,
    TESTO_NON_COLLEGATO, TESTO_NON_DISPONIBILE, TESTO_SCELTA_NON_VALIDA,
    TESTO_SOLO_FILE, TESTO_TROPPI_TENTATIVI,
    Callback, Documento, LimiteFrequenza, Raccoglitore, RegistroOffset,
    codifica_altro, codifica_divisione, codifica_struttura, decodifica,
    dividi, tastiera, testo_esito, testo_ricevuti,
)


def doc(update_id, nome=None):
    return Documento(update_id, f'F{update_id}', nome or f'f{update_id}.pdf', 1000)


# ---------------------------------------------------------------------------
# Costanti
# ---------------------------------------------------------------------------

def test_costanti():
    assert PAUSA_INVIO == 5.0 and MAX_FILE_INVIO == 10 and MAX_BOTTONI == 20
    assert LIMITE_ASSENTI_CHAT == 20 and MAX_TESTO == 4000 <= 4096


# ---------------------------------------------------------------------------
# Raccoglitore
# ---------------------------------------------------------------------------

def test_documenti_con_pause_fino_a_cinque_secondi_un_invio():
    r = Raccoglitore()
    r.aggiungi(1, 1, doc(10), 0.0)
    r.aggiungi(1, 1, doc(11), 4.0)
    r.aggiungi(1, 1, doc(12), 9.0)
    assert r.pronti(14.0) == []
    (inv,) = r.pronti(14.01)
    assert [d.update_id for d in inv.documenti] == [10, 11, 12]
    assert inv.update_ids == [10, 11, 12] and inv.oltre == []
    assert inv.telegram_id == 1 and inv.chat_id == 1
    # Consegnato una volta sola.
    assert r.pronti(100.0) == []


def test_pausa_oltre_cinque_secondi_due_invii():
    r = Raccoglitore()
    r.aggiungi(1, 1, doc(10), 0.0)
    (primo,) = r.pronti(5.5)
    r.aggiungi(1, 1, doc(11), 6.0)
    (secondo,) = r.pronti(11.5)
    assert primo.update_ids == [10] and secondo.update_ids == [11]


def test_utenti_diversi_invii_separati():
    r = Raccoglitore()
    r.aggiungi(1, 100, doc(10), 0.0)
    r.aggiungi(2, 200, doc(11), 1.0)
    r.aggiungi(1, 100, doc(12), 2.0)
    (inv2,) = r.pronti(6.5)
    assert inv2.telegram_id == 2 and inv2.chat_id == 200
    assert [d.update_id for d in inv2.documenti] == [11]
    (inv1,) = r.pronti(7.5)
    assert inv1.telegram_id == 1 and inv1.chat_id == 100
    assert [d.update_id for d in inv1.documenti] == [10, 12]


def test_undicesimo_file_va_in_oltre():
    r = Raccoglitore()
    for i in range(11):
        r.aggiungi(1, 1, doc(10 + i), float(i))
    (inv,) = r.pronti(100.0)
    assert len(inv.documenti) == 10 and len(inv.oltre) == 1 and len(inv.update_ids) == 11
    assert inv.oltre[0].update_id == 20


def test_raccoglitore_parametri():
    r = Raccoglitore(pausa=1.0, massimo=2)
    for i in range(3):
        r.aggiungi(1, 1, doc(i), 0.0)
    (inv,) = r.pronti(1.01)
    assert len(inv.documenti) == 2 and len(inv.oltre) == 1


# ---------------------------------------------------------------------------
# RegistroOffset
# ---------------------------------------------------------------------------

def test_offset_none_all_avvio():
    assert RegistroOffset().offset() is None
    assert not RegistroOffset().ha_aperti()


def test_offset_fermo_sull_aperto_piu_vecchio():
    reg = RegistroOffset()
    for u in (10, 11, 12):
        assert reg.prendi(u)
    assert reg.offset() == 10 and reg.ha_aperti()
    reg.concludi([11, 12])
    assert reg.offset() == 10 and reg.ha_aperti()
    reg.concludi([10])
    assert reg.offset() == 13 and not reg.ha_aperti()


def test_update_gia_preso_o_confermato_non_si_riprende():
    reg = RegistroOffset()
    assert reg.prendi(10) and not reg.prendi(10)
    reg.concludi([10])
    assert not reg.prendi(10)
    assert not reg.prendi(5)
    assert reg.prendi(11)


def test_concluso_ma_sopra_un_aperto_non_si_riprende():
    reg = RegistroOffset()
    reg.prendi(10)
    reg.prendi(11)
    reg.concludi([11])
    # Telegram lo riconsegna (offset fermo a 10): non va riaccodato.
    assert not reg.prendi(11)


def test_concludi_id_sconosciuti_innocuo():
    reg = RegistroOffset()
    reg.concludi([99])
    assert reg.offset() is None


def test_registro_thread_safe():
    reg = RegistroOffset()
    presi = []

    def lavora(base):
        for u in range(base, base + 500):
            if reg.prendi(u):
                presi.append(u)

    fili = [threading.Thread(target=lavora, args=(0,)) for _ in range(4)]
    for f in fili:
        f.start()
    for f in fili:
        f.join()
    assert sorted(presi) == list(range(500))
    reg.concludi(range(500))
    assert reg.offset() == 500


# ---------------------------------------------------------------------------
# LimiteFrequenza
# ---------------------------------------------------------------------------

def test_limite_cinque_all_ora():
    lim = LimiteFrequenza(5, 3600.0)
    for _ in range(5):
        lim.registra(7, 0.0)
    assert lim.bloccato(7, 10.0) and not lim.bloccato(7, 3601.0)
    assert not lim.bloccato(8, 10.0)


def test_limite_quattro_non_blocca():
    lim = LimiteFrequenza(5, 3600.0)
    for _ in range(4):
        lim.registra(7, 0.0)
    assert not lim.bloccato(7, 1.0)


def test_consenti_registra_solo_se_consentito():
    lim = LimiteFrequenza(1, 3600.0)
    assert lim.consenti('a', 0.0)
    assert not lim.consenti('a', 10.0)
    assert not lim.consenti('a', 3599.0)
    assert lim.consenti('a', 3600.5)


# ---------------------------------------------------------------------------
# Callback
# ---------------------------------------------------------------------------

def test_callback_codifica_e_rifiuti():
    assert codifica_struttura(12, 3) == 's:12:3'
    assert codifica_divisione(12, 3, 4) == 'd:12:3:4'
    assert codifica_altro(12) == 'x:12'
    assert decodifica('s:12:3') == Callback('s', 12, 3, None)
    assert decodifica('d:12:3:4') == Callback('d', 12, 3, 4)
    assert decodifica('x:12') == Callback('x', 12, None, None)
    for cattiva in ('s:12:3:4', 's:-1:3', 'x:1:2', 'z:1', 's:12:' + '9' * 11, '',
                    's:12:3\n', ' s:12:3', 's:١٢:3', 'd:1:2', None, 123):
        assert decodifica(cattiva) is None
    assert len(codifica_divisione(10**9, 10**9, 10**9).encode()) <= 64
    assert decodifica(codifica_divisione(10**9, 10**9, 10**9)) == Callback('d', 10**9, 10**9, 10**9)


def test_tastiera_venti_piu_altro():
    righe = tastiera([(f'S{i}', f's:1:{i}') for i in range(25)], 'x:1')
    assert len(righe) == 21 and righe[-1][0]['text'].startswith('Altro')
    assert righe[-1][0]['callback_data'] == 'x:1'
    assert all(len(r) == 1 for r in righe)
    assert righe[0][0] == {'text': 'S0', 'callback_data': 's:1:0'}


def test_tastiera_senza_altro_e_testo_tagliato():
    righe = tastiera([('N' * 100, 's:1:2')], None)
    assert len(righe) == 1 and len(righe[0][0]['text']) == 60


def test_tastiera_nome_vuoto_ha_un_testo():
    # Telegram rifiuta un bottone con il testo vuoto.
    righe = tastiera([('', 's:1:2'), ('  \n ', 's:1:3'), (None, 's:1:4')], None)
    assert [r[0]['text'] for r in righe] == ['(senza nome)'] * 3
    assert [r[0]['callback_data'] for r in righe] == ['s:1:2', 's:1:3', 's:1:4']


# ---------------------------------------------------------------------------
# Testi
# ---------------------------------------------------------------------------

def test_testi_fissi():
    assert TESTO_NON_COLLEGATO == "Account non collegato: usa /collega"
    assert TESTO_SOLO_FILE == "Manda il PDF o l'Excel come file, non come foto."
    assert TESTO_CODICE_ERRATO == "Codice non valido o scaduto."
    assert TESTO_TROPPI_TENTATIVI == "Troppi tentativi, riprova più tardi."
    assert TESTO_CODA_PIENA == "Molte analisi in corso: i file verranno elaborati appena possibile."
    assert TESTO_NON_DISPONIBILE == "Servizio non disponibile, riprova più tardi."
    assert TESTO_SCELTA_NON_VALIDA == "Scelta non più valida."
    assert TESTO_ALTRO == "Lo assegnerà l'amministratore."
    assert testo_ricevuti(3) == "Ricevuti 3 file, analisi in corso."
    assert '/collega' in TESTO_AIUTO and 'file' in TESTO_AIUTO
    assert len(TESTO_AIUTO) <= MAX_TESTO


def _assenti():
    return Assenti(non_trovati=[Apparecchio(41, 'Philips', 'MX40', 'SN-ASSENTE', 'Sala 2')])


def test_esito_senza_motivi_anomalie_ne_link():
    t = testo_esito([VoceFile('a.pdf', 'da_confermare', import_id=5, motivo='MOTIVO',
                              anomalie=['ANOMALIA'], assenti=_assenti())],
                    {5: ('Alfa', 'A1')})
    assert 'MOTIVO' not in t and 'ANOMALIA' not in t
    assert '/apparecchi/' not in t and '/import/' not in t
    assert 'in revisione' in t
    assert 'SN-ASSENTE' in t and 'Philips MX40' in t


def test_esito_importato_con_destinazione_e_conteggi():
    v = VoceFile('inv.xlsx', 'importato', import_id=7,
                 conteggi={'inseriti': 2, 'aggiornati': 1})
    t = testo_esito([v], {7: ('Alfa', 'A1')})
    assert 'importato in Alfa / A1' in t and '2 inseriti' in t and '1 aggiornati' in t
    assert 'inv.xlsx' in t and '7' not in t.replace('inv.xlsx', '')


def test_esito_importato_destinazione_dai_nomi_della_voce():
    v = VoceFile('inv.xlsx', 'importato', import_id=7, struttura_nome='Beta',
                 divisione_nome=None, conteggi={'verifiche': 3})
    t = testo_esito([v], {})
    assert 'importato in Beta (3 verifiche)' in t


def test_esito_altri_stati():
    voci = [VoceFile('a.pdf', 'in_attesa', import_id=1, nota='24 ore'),
            VoceFile('b.pdf', 'gia_ricevuto'),
            VoceFile('c.pdf', 'fallito', motivo='ERRORE IA', nota='NOTA FALLITO'),
            VoceFile('d.pdf', 'rimandato', nota='NOTA RIMANDATO')]
    t = testo_esito(voci, {})
    righe = t.splitlines()
    assert any('a.pdf' in r and 'in revisione' in r for r in righe)
    assert any('b.pdf' in r and 'già ricevuto' in r for r in righe)
    assert any('c.pdf' in r and 'non elaborato' in r for r in righe)
    assert any('d.pdf' in r and 'non elaborato' in r for r in righe)
    for vietato in ('24 ore', 'ERRORE IA', 'NOTA FALLITO', 'NOTA RIMANDATO'):
        assert vietato not in t


def test_esito_scartato_mostra_la_nota():
    voci = [VoceFile('big.pdf', 'scartato', motivo='MOTIVO_X',
                     nota='File troppo grande (oltre 20 MB).'),
            VoceFile('x.doc', 'ignorato', nota='Formato non ammesso.')]
    t = testo_esito(voci, {})
    assert 'File troppo grande (oltre 20 MB).' in t and 'Formato non ammesso.' in t
    assert 'non elaborato' in t and 'MOTIVO_X' not in t


def test_esito_in_revisione_senza_destinazione():
    # Una destinazione non confermata non si mostra (potrebbe essere un'ipotesi dell'IA).
    t = testo_esito([VoceFile('a.pdf', 'da_confermare', import_id=5,
                              struttura_nome='Gamma')], {5: ('Alfa', 'A1')})
    assert 'Gamma' not in t and 'Alfa' not in t


def test_esito_nome_file_su_una_riga():
    t = testo_esito([VoceFile('a\nb.pdf', 'gia_ricevuto')], {})
    assert 'a b.pdf' in t


def test_esito_assenti_limitati_in_chat():
    molti = Assenti(non_trovati=[Apparecchio(i, 'M', 'X', f'SN{i:03d}', '')
                                 for i in range(LIMITE_ASSENTI_CHAT + 5)])
    t = testo_esito([VoceFile('inv.xlsx', 'importato', assenti=molti)], {})
    assert 'SN019' in t and f'SN{LIMITE_ASSENTI_CHAT:03d}' not in t
    assert 'e altri 5' in t


def test_conteggi_testo_pubblico():
    assert conteggi_testo({'inseriti': 2, 'gia_presenti': 1, 'verifiche': 0}) == \
        '2 inseriti, 1 già presenti'


# ---------------------------------------------------------------------------
# dividi
# ---------------------------------------------------------------------------

def test_dividi_rispetta_il_limite():
    parti = dividi('\n'.join('x' * 100 for _ in range(200)))
    assert all(len(p) <= 4000 for p in parti) and '\n'.join(parti).count('x') == 20000
    assert len(parti) > 1


def test_dividi_non_perde_righe():
    righe = [f'riga {i}' for i in range(1000)]
    parti = dividi('\n'.join(righe), 100)
    assert all(len(p) <= 100 for p in parti)
    assert '\n'.join(parti).split('\n') == righe


def test_dividi_riga_troppo_lunga():
    parti = dividi('a' * 250 + '\nb', 100)
    assert parti == ['a' * 100, 'a' * 100, 'a' * 50 + '\nb']


def test_dividi_testo_corto_e_vuoto():
    assert dividi('ciao') == ['ciao']
    assert dividi('') == []
