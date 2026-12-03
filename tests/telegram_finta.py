"""Supporto condiviso dai test Telegram (3.1.0).

Niente rete: qui vivono gli oggetti finti e i contesti che i test del bot
usano al posto dell'API vera e del thread di lavoro.
"""
import sqlite3

import ai_service
from import_email import ContestoMessaggio
from riconoscimento_struttura import perimetro, trova_mittente


def contesto(app, email: str, *, canale='telegram',
             chiedi_divisione=True) -> ContestoMessaggio:
    """Il contesto di un invio dell'utente `email`, come lo costruisce la mail.

    Perimetro e configurazione IA del riconoscimento come in
    `import_email.elabora_messaggio` (installazione multi-struttura), oggetto
    'Telegram' e indirizzo = email dell'account collegato.
    """
    app_config = app.config['APP_CONFIG']
    db_path = app.config['DATABASE_PATH']
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        mittente = trova_mittente(conn, email)
        assert mittente is not None, f"{email} non e' un mittente ammesso"
        strutture = perimetro(conn, mittente, None)
    finally:
        conn.close()
    with app.app_context():
        cfg_sistema = ai_service.get_ai_config(struttura_id=None, config=app_config)
    return ContestoMessaggio(
        mittente=mittente, perimetro=strutture, oggetto='Telegram', indirizzo=email,
        app_config=app_config, cfg_sistema=cfg_sistema, struttura_fissa=None,
        uploads_path=app.config['UPLOADS_PATH'], db_path=db_path,
        canale=canale, chiedi_divisione=chiedi_divisione)
