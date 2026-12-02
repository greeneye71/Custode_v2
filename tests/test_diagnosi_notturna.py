"""Diagnosi notturna nello scheduler: orario, una volta per notte, mail solo su errori nuovi."""
import os
from datetime import datetime as _orig_datetime

import pytest

import scheduler as scheduler_module
import stato_sistema
from scheduler import BackgroundScheduler


def _utente(conn, email, ruolo, struttura_id=None, attivo=1):
    conn.execute(
        """INSERT INTO utenti (email, password_hash, nome, cognome, ruolo,
                               struttura_id, attivo)
           VALUES (?, 'x', 'N', 'C', ?, ?, ?)""",
        (email, ruolo, struttura_id, attivo))
    conn.commit()


class _Ambiente:
    """Orologio finto dello scheduler e invio registrato."""

    def __init__(self, app, monkeypatch):
        self.app = app
        self.ora = _orig_datetime(2026, 12, 3, 3, 0, 0)
        self.inviati = []
        self.esito_invio = True
        ambiente = self

        class _Orologio(_orig_datetime):
            @classmethod
            def now(cls, tz=None):
                return ambiente.ora

        def finto_invia(cfg, destinatario, messaggio):
            self.inviati.append((destinatario, messaggio))
            return self.esito_invio

        monkeypatch.setattr(scheduler_module, 'datetime', _Orologio)
        monkeypatch.setattr(scheduler_module, 'invia', finto_invia)
        app.config['APP_CONFIG']['smtp_host'] = 'smtp.x.it'
        app.config['APP_CONFIG']['smtp_user'] = 'm@x.it'
        self.percorso = stato_sistema.percorso_stato(app.config['DATABASE_PATH'])

    def notte(self, giorno, ora=3):
        self.ora = _orig_datetime(2026, 12, giorno, ora, 0, 0)
        BackgroundScheduler(self.app)._diagnosi_notturna()


@pytest.fixture
def amb(app, monkeypatch):
    return _Ambiente(app, monkeypatch)


@pytest.fixture
def scenario(conn, scenario_base):
    """Struttura Alfa senza admin, un superadmin e un file in uploads."""
    _utente(conn, 'super@x.it', 'superadmin')
    return scenario_base


def test_lo_scheduler_registra_la_diagnosi_notturna(app):
    s = BackgroundScheduler(app)
    s.start()
    try:
        assert 'diagnosi_notturna' in [t['name'] for t in s._tasks]
    finally:
        s.stop()


def test_errori_mandano_una_mail_ai_superadmin(amb, scenario):
    amb.notte(3)
    assert [d for d, _m in amb.inviati] == ['super@x.it']
    assert 'Struttura senza amministratore attivo' in amb.inviati[0][1].get_payload(decode=True).decode('utf-8')
    assert stato_sistema.leggi_stato(amb.percorso)['ultima']['origine'] == 'notturna'


def test_stesso_errore_non_rimanda_la_mail(amb, scenario):
    amb.notte(3)
    amb.notte(4)
    assert len(amb.inviati) == 1


def test_errore_diverso_rimanda_la_mail(amb, scenario, conn):
    amb.notte(3)
    conn.execute("INSERT INTO strutture (nome, codice) VALUES ('Beta', 'beta')")
    conn.commit()
    amb.notte(4)
    assert len(amb.inviati) == 2


def test_errore_risolto_e_poi_ricomparso_rimanda_la_mail(amb, scenario, conn):
    sid = scenario['struttura_id']
    amb.notte(3)
    _utente(conn, 'admin@alfa.it', 'admin', sid)
    amb.notte(4)
    assert len(amb.inviati) == 1
    assert stato_sistema.leggi_stato(amb.percorso)['notifica']['impronta'] is None
    conn.execute("UPDATE utenti SET attivo = 0 WHERE email = 'admin@alfa.it'")
    conn.commit()
    amb.notte(5)
    assert len(amb.inviati) == 2


def test_solo_avvisi_nessuna_mail(amb, scenario, conn):
    _utente(conn, 'admin@alfa.it', 'admin', scenario['struttura_id'])
    _utente(conn, 'spento@alfa.it', 'utente', scenario['struttura_id'], attivo=0)
    amb.notte(3)
    ultima = stato_sistema.leggi_stato(amb.percorso)['ultima']
    assert ultima['errori'] == 0
    assert amb.inviati == []
    assert ultima['avvisi'] >= 1


def test_invio_fallito_ritenta_la_notte_dopo(amb, scenario):
    amb.esito_invio = False
    amb.notte(3)
    assert 'notifica' not in stato_sistema.leggi_stato(amb.percorso)
    amb.esito_invio = True
    amb.notte(4)
    assert len(amb.inviati) == 2
    assert stato_sistema.leggi_stato(amb.percorso)['notifica']['impronta'] is not None


def test_prima_delle_due_non_gira(amb, scenario):
    amb.notte(3, ora=1)
    assert not os.path.exists(amb.percorso)
    assert amb.inviati == []


def test_una_sola_volta_per_notte(amb, scenario, monkeypatch):
    chiamate = []
    originale = stato_sistema.esegui_diagnosi

    def contata(*a, **k):
        chiamate.append(1)
        return originale(*a, **k)

    monkeypatch.setattr(stato_sistema, 'esegui_diagnosi', contata)
    amb.notte(3, ora=3)
    amb.notte(3, ora=4)
    assert len(chiamate) == 1


def test_senza_smtp_non_segna_la_notifica(amb, scenario):
    amb.app.config['APP_CONFIG']['smtp_host'] = ''
    amb.notte(3)
    assert amb.inviati == []
    assert 'notifica' not in stato_sistema.leggi_stato(amb.percorso)


def test_un_guasto_non_esce_dal_task(amb, scenario, monkeypatch):
    def guasta(*a, **k):
        raise RuntimeError('boom')

    monkeypatch.setattr(stato_sistema, 'esegui_diagnosi', guasta)
    amb.notte(3)  # non deve sollevare
    assert amb.inviati == []
