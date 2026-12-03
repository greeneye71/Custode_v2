"""Riconoscimento di mittente, struttura e divisione (3.0.0).

Il modulo non si fida mai di un id restituito dall'IA: ogni test qui sotto
verifica che un id fuori dal perimetro del mittente non passi.
"""
import json
import os
import sqlite3

import pytest

from riconoscimento_struttura import (
    Riconoscimento, SISTEMA_RICONOSCIMENTO, componi_richiesta,
    indirizzo_mittente, interpreta_risposta, perimetro, riconosci,
    trova_mittente,
)

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _struttura(conn, nome, attiva=1, piva=None):
    cur = conn.execute(
        "INSERT INTO strutture (nome, codice, attiva, partita_iva, indirizzo) "
        "VALUES (?, ?, ?, ?, ?)", (nome, nome.upper(), attiva, piva, f'Via {nome} 1'))
    return cur.lastrowid


def _divisione(conn, struttura_id, nome, attiva=1):
    cur = conn.execute(
        "INSERT INTO divisioni (nome, codice, struttura_id, attiva) VALUES (?, ?, ?, ?)",
        (nome, f'{nome}-{struttura_id}', struttura_id, attiva))
    return cur.lastrowid


def _utente(conn, email, ruolo, struttura_id=None, attivo=1, eliminato=None):
    cur = conn.execute(
        "INSERT INTO utenti (email, password_hash, nome, cognome, ruolo, "
        "struttura_id, attivo, eliminato_il) VALUES (?, 'x', 'Mario', 'Rossi', ?, ?, ?, ?)",
        (email, ruolo, struttura_id, attivo, eliminato))
    return cur.lastrowid


class Banca(sqlite3.Connection):
    """Connessione che accetta attributi, per portarsi dietro gli id creati."""


@pytest.fixture
def conn():
    c = sqlite3.connect(':memory:', factory=Banca)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys = ON')
    with open(os.path.join(RADICE, 'schema.sql'), encoding='utf-8') as f:
        c.executescript(f.read())
    c.alfa = _struttura(c, 'Alfa', piva='01234567890')
    c.d1 = _divisione(c, c.alfa, 'Radiologia')
    c.d2 = _divisione(c, c.alfa, 'Cardiologia')
    c.chiusa = _divisione(c, c.alfa, 'Chiusa', attiva=0)
    c.beta = _struttura(c, 'Beta')
    c.d_beta = _divisione(c, c.beta, 'Unica')
    c.gamma = _struttura(c, 'Gamma', attiva=0)
    c.sa = _utente(c, 'super@x.it', 'superadmin')
    c.ad = _utente(c, 'admin@x.it', 'admin', c.alfa)
    c.tec = _utente(c, 'Tecnico@Ditta.IT', 'tecnico')
    c.execute("INSERT INTO tecnici_strutture VALUES (?, ?)", (c.tec, c.alfa))
    c.execute("INSERT INTO tecnici_strutture VALUES (?, ?)", (c.tec, c.gamma))
    _utente(c, 'utente@x.it', 'utente', c.alfa)
    _utente(c, 'spento@x.it', 'tecnico', attivo=0)
    _utente(c, 'tolto@x.it', 'tecnico', eliminato='2026-01-01 00:00:00')
    c.commit()
    yield c
    c.close()


@pytest.fixture
def per_tecnico(conn):
    return perimetro(conn, trova_mittente(conn, 'tecnico@ditta.it'))


@pytest.fixture
def per_super(conn):
    return perimetro(conn, trova_mittente(conn, 'super@x.it'))


class ChiamaFinta:
    def __init__(self, risposta=''):
        self.risposta = risposta
        self.chiamate = []

    def __call__(self, sistema, testo):
        self.chiamate.append((sistema, testo))
        return self.risposta


def _json(**kw):
    return json.dumps(kw)


def test_mittente_con_nome_e_maiuscole(conn):
    assert indirizzo_mittente('"Mario Rossi" <Tecnico@Ditta.IT>') == 'tecnico@ditta.it'
    m = trova_mittente(conn, 'tecnico@ditta.it')
    assert m.ruolo == 'tecnico' and m.id == conn.tec


def test_from_illeggibile_e_sconosciuto():
    assert indirizzo_mittente('nessun indirizzo') == ''
    assert indirizzo_mittente('') == ''


def test_ruolo_utente_e_disattivato_non_ammessi(conn):
    assert trova_mittente(conn, 'utente@x.it') is None
    assert trova_mittente(conn, 'spento@x.it') is None
    assert trova_mittente(conn, 'tolto@x.it') is None
    assert trova_mittente(conn, 'ignoto@x.it') is None
    assert trova_mittente(conn, '') is None


def test_perimetro_per_ruolo(conn):
    assert [s.nome for s in perimetro(conn, trova_mittente(conn, 'tecnico@ditta.it'))] == ['Alfa']
    assert [s.nome for s in perimetro(conn, trova_mittente(conn, 'admin@x.it'))] == ['Alfa']
    assert [s.nome for s in perimetro(conn, trova_mittente(conn, 'super@x.it'))] == ['Alfa', 'Beta']


def test_perimetro_solo_divisioni_attive(per_tecnico, conn):
    assert [d[0] for d in per_tecnico[0].divisioni] == [conn.d1, conn.d2]


def test_perimetro_struttura_fissa(conn):
    tecnico = trova_mittente(conn, 'tecnico@ditta.it')
    assert [s.id for s in perimetro(conn, tecnico, struttura_fissa=conn.beta)] == [conn.beta]
    assert perimetro(conn, tecnico, struttura_fissa=conn.gamma) == []


def test_risposta_valida_alta(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, divisione_id=conn.d1, sicurezza='alta',
                                  motivo='nome file', tipo='inventario', dati_letti={}), per_tecnico)
    assert r.tutto_alto() and r.struttura_alta() and r.tipo == 'inventario'
    assert (r.struttura_id, r.divisione_id) == (conn.alfa, conn.d1)


def test_struttura_fuori_perimetro_diventa_bassa(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.beta, sicurezza='alta'), per_tecnico)
    assert r.struttura_id is None and r.sicurezza_struttura == 'bassa' and 'perimetro' in r.motivo
    assert r.divisione_id is None and not r.struttura_alta()


def test_struttura_inesistente_diventa_bassa(per_tecnico):
    r = interpreta_risposta(_json(struttura_id=9999, sicurezza='alta'), per_tecnico)
    assert r.struttura_id is None and r.sicurezza_struttura == 'bassa'


def test_divisione_di_altra_struttura_rifiutata(conn, per_super):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, divisione_id=conn.d_beta,
                                  sicurezza='alta'), per_super)
    assert (r.struttura_id, r.divisione_id, r.sicurezza_divisione) == (conn.alfa, None, 'bassa')
    assert not r.tutto_alto()


def test_divisione_disattivata_rifiutata(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, divisione_id=conn.chiusa, sicurezza='alta'), per_tecnico)
    assert r.divisione_id is None and r.sicurezza_divisione == 'bassa'


def test_struttura_con_una_sola_divisione_la_sceglie_d_ufficio(conn, per_super):
    r = interpreta_risposta(_json(struttura_id=conn.beta, divisione_id=None, sicurezza='alta'), per_super)
    assert r.divisione_id == conn.d_beta and r.sicurezza_divisione == 'alta'


def test_divisione_d_ufficio_eredita_la_sicurezza_della_struttura(conn, per_super):
    r = interpreta_risposta(_json(struttura_id=conn.beta, sicurezza='media'), per_super)
    assert r.divisione_id == conn.d_beta and r.sicurezza_divisione == 'media'


def test_id_booleano_o_lista_rifiutato(conn, per_tecnico):
    for valore in (True, [conn.alfa], {'id': conn.alfa}, 3.5):
        r = interpreta_risposta(json.dumps({'struttura_id': valore, 'sicurezza': 'alta'}), per_tecnico)
        assert r.struttura_id is None and r.sicurezza_struttura == 'bassa'


def test_id_stringa_numerica_accettato(conn, per_tecnico):
    r = interpreta_risposta(json.dumps({'struttura_id': str(conn.alfa), 'sicurezza': 'alta',
                                        'divisione_id': str(conn.d1)}), per_tecnico)
    assert r.struttura_id == conn.alfa and r.divisione_id == conn.d1


def test_sicurezza_e_tipo_sconosciuti(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, sicurezza='certissima', tipo='fattura'), per_tecnico)
    assert r.sicurezza_struttura == 'bassa' and r.tipo is None


def test_risposta_non_json_e_bassa(per_tecnico):
    r = interpreta_risposta('Non lo so', per_tecnico)
    assert r.sicurezza_struttura == 'bassa' and r.struttura_id is None


def test_risposta_json_non_oggetto_e_bassa(per_tecnico):
    assert interpreta_risposta('[1, 2]', per_tecnico).sicurezza_struttura == 'bassa'
    assert interpreta_risposta('', per_tecnico).sicurezza_struttura == 'bassa'


def test_json_dentro_blocco_markdown_accettato(conn, per_tecnico):
    testo = '```json\n' + _json(struttura_id=conn.alfa, divisione_id=conn.d1, sicurezza='alta') + '\n```'
    assert interpreta_risposta(testo, per_tecnico).struttura_id == conn.alfa


def test_nessuna_corrispondenza_conserva_i_dati_letti(per_tecnico):
    r = interpreta_risposta(_json(struttura_id=None, sicurezza='bassa',
                                  dati_letti={'denominazione': 'Studio Nuovo',
                                              'partita_iva': '01234567890', 'altro': 'x'}), per_tecnico)
    assert r.struttura_id is None and r.dati_letti['partita_iva'] == '01234567890'
    assert 'altro' not in r.dati_letti


def test_dati_letti_non_dict_ignorati(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, sicurezza='alta', dati_letti='boh'), per_tecnico)
    assert r.dati_letti == {}


def test_motivo_tagliato(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, sicurezza='alta', motivo='x' * 1000), per_tecnico)
    assert len(r.motivo) <= 300


def test_struttura_fissa_ignora_la_risposta_sulla_struttura(conn, per_super):
    per_beta = [s for s in per_super if s.id == conn.beta]
    r = interpreta_risposta(_json(struttura_id=999, divisione_id=conn.d_beta, sicurezza='media'),
                            per_beta, struttura_fissa=conn.beta)
    assert (r.struttura_id, r.sicurezza_struttura) == (conn.beta, 'alta')
    assert r.divisione_id == conn.d_beta


def test_struttura_fissa_fuori_dal_perimetro_e_bassa(conn, per_tecnico):
    r = interpreta_risposta(_json(sicurezza='alta'), per_tecnico, struttura_fissa=conn.beta)
    assert r.struttura_id is None and r.sicurezza_struttura == 'bassa'


def test_errore_del_modello_diventa_bassa_senza_dettagli(per_tecnico):
    def esplode(s, t):
        raise RuntimeError('https://api?key=SEGRETA')
    r = riconosci('f.csv', 'ogg', 'testo', per_tecnico, esplode)
    assert r.sicurezza_struttura == 'bassa' and 'SEGRETA' not in r.motivo
    assert 'RuntimeError' in r.motivo


def test_perimetro_vuoto_non_chiama_il_modello():
    chiama = ChiamaFinta('{}')
    assert riconosci('f.csv', '', '', [], chiama).sicurezza_struttura == 'bassa'
    assert chiama.chiamate == []


def test_riconosci_passa_dal_modello(conn, per_tecnico):
    chiama = ChiamaFinta(_json(struttura_id=conn.alfa, divisione_id=conn.d1, sicurezza='alta', tipo='inventario'))
    r = riconosci('Alfa.xlsx', 'Inventario', 'Studio Alfa', per_tecnico, chiama)
    assert r.tutto_alto() and len(chiama.chiamate) == 1
    assert chiama.chiamate[0][0] == SISTEMA_RICONOSCIMENTO


def test_richiesta_contiene_solo_il_perimetro(per_tecnico):
    testo = componi_richiesta('Studio Alfa.xlsx', 'Verifiche', 'intestazione', per_tecnico)
    assert 'Alfa' in testo and 'Beta' not in testo and 'Radiologia' in testo
    assert '01234567890' in testo


def test_richiesta_taglia_l_intestazione(per_tecnico):
    testo = componi_richiesta('f.csv', 'o', 'Q' * 10000, per_tecnico)
    assert testo.count('Q') == 3000


def test_prompt_di_sistema_dichiara_le_regole():
    for parola in ('struttura_id', 'divisione_id', 'sicurezza', 'dati_letti', 'null', 'alta'):
        assert parola in SISTEMA_RICONOSCIMENTO


def test_andata_e_ritorno_json(conn, per_tecnico):
    r = interpreta_risposta(_json(struttura_id=conn.alfa, divisione_id=conn.d1, sicurezza='alta',
                                  tipo='inventario', motivo='m', dati_letti={'denominazione': 'Alfa'}), per_tecnico)
    assert Riconoscimento.da_json(r.in_json()) == r


def test_da_json_illeggibile_e_tutto_basso():
    for testo in (None, '', 'non json', '[1]'):
        r = Riconoscimento.da_json(testo)
        assert r.sicurezza_struttura == 'bassa' and r.sicurezza_divisione == 'bassa'
        assert r.struttura_id is None


def _per_beta(conn, per_super):
    return [s for s in per_super if s.id == conn.beta]


def test_struttura_fissa_resta_se_il_modello_fallisce(conn, per_super):
    """Struttura unica: un errore del modello non manda il file tra i 'da assegnare'."""
    def esplode(s, t):
        raise RuntimeError('https://api?key=SEGRETA')
    r = riconosci('f.csv', 'ogg', 'testo', _per_beta(conn, per_super), esplode,
                  struttura_fissa=conn.beta)
    assert (r.struttura_id, r.sicurezza_struttura) == (conn.beta, 'alta')
    assert r.divisione_id == conn.d_beta
    assert 'RuntimeError' in r.motivo and 'SEGRETA' not in r.motivo


@pytest.mark.parametrize('risposta', ['Non lo so', '[1, 2]', ''])
def test_struttura_fissa_resta_se_la_risposta_e_illeggibile(conn, per_super, risposta):
    r = interpreta_risposta(risposta, _per_beta(conn, per_super), struttura_fissa=conn.beta)
    assert (r.struttura_id, r.sicurezza_struttura) == (conn.beta, 'alta')
    assert r.divisione_id == conn.d_beta
    assert 'non leggibile' in r.motivo
    assert r.tipo is None
