"""
MedInventory - Email Monitor
IMAP email monitoring for automatic maintenance report (verbale) import.
Checks configured email accounts for PDF attachments, parses them with AI,
and creates maintenance records or queues them for manual review.
"""

import os
import email
import imaplib
import base64
import hashlib
import json
import tempfile
import logging
import uuid
import traceback
from datetime import datetime, timedelta
from werkzeug.utils import secure_filename
import allegati
from validazione_dominio import (valida_manutenzione, valida_verifica,
                                 messaggio_errori, TIPO_NON_CLASSIFICATO)

logger = logging.getLogger('medinventory.email')


def _get_fernet(encryption_key):
    """Deriva la chiave Fernet da encryption_key usando SHA-256 (compatibile con scheduler.py)."""
    from cryptography.fernet import Fernet
    fernet_key = base64.urlsafe_b64encode(hashlib.sha256(encryption_key.encode()).digest())
    return Fernet(fernet_key)


def get_fernet(config):
    """Get Fernet cipher from app config."""
    key = config.get('encryption_key', config['secret_key'])
    return _get_fernet(key)


def decrypt_password(encrypted_password, config):
    """Decrypt an IMAP password stored in the database."""
    f = get_fernet(config)
    return f.decrypt(encrypted_password.encode()).decode()


def _struttura_unica(db_path):
    """Id dell'unica struttura attiva, o None se ce n'è più di una (o nessuna)."""
    import sqlite3
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            rows = conn.execute(
                "SELECT id FROM strutture WHERE attiva = 1 LIMIT 2").fetchall()
        finally:
            conn.close()
        return rows[0][0] if len(rows) == 1 else None
    except Exception as e:
        logger.warning(f"Impossibile determinare la struttura per l'import email: {e}")
        return None


def check_emails_for_division(email_cfg, app_config, db_path):
    """
    Check IMAP mailbox for a single division's email config.
    Downloads PDF attachments and processes them with AI.

    Args:
        email_cfg: dict from email_config table
        app_config: application config dict
        db_path: path to the SQLite database
    """
    account = email_cfg['email_account']
    server = email_cfg['imap_server']
    port = email_cfg.get('imap_port', 993)
    divisione_id = email_cfg.get('divisione_id')

    # Password: either plaintext (from config.json) or encrypted (legacy DB record)
    if 'password' in email_cfg:
        password = email_cfg['password']
    else:
        try:
            password = decrypt_password(email_cfg['email_password_encrypted'], app_config)
        except Exception as e:
            logger.error(f"Errore decrittazione password per {account}: {e}")
            return

    # Configurazione AI risolta una volta per giro di casella: vale per tutti
    # i messaggi e gli allegati di questo giro.
    from ai_service import get_ai_config, check_ai_configured
    struttura_id = email_cfg.get('struttura_id')
    cfg_ia = get_ai_config(struttura_id=struttura_id, config=app_config)
    # Vale per ogni provider (non solo la chiave Anthropic) e comprende
    # l'interruttore del principale: una struttura spenta non analizza
    # nemmeno i verbali che arrivano per email.
    ai_ok, ai_errore = check_ai_configured(cfg_ia=cfg_ia, uso='email')
    if not ai_ok:
        logger.info("Analisi email di %s saltata: %s", account, ai_errore)
        return

    # Connect to IMAP
    mail = None
    try:
        use_ssl = email_cfg.get('imap_ssl', True)
        if use_ssl:
            mail = imaplib.IMAP4_SSL(server, port, timeout=30)
        else:
            mail = imaplib.IMAP4(server, port, timeout=30)
            mail.starttls()
        mail.login(account, password)
        mail.select('INBOX')

        # Search for UNSEEN emails
        status, messages = mail.search(None, 'UNSEEN')
        if status != 'OK' or not messages[0]:
            logger.info(f"Nessuna nuova email per {account}")
            if email_cfg.get('id'):
                _update_ultima_verifica(db_path, email_cfg['id'])
            return

        msg_ids = messages[0].split()
        logger.info(f"Trovate {len(msg_ids)} nuove email per {account}")

        # Gli allegati sostano sotto uploads/strutture/<id>/email/ come tutto
        # il resto: uploads/email/ era fuori dal perimetro del tenant, e
        # /uploads/<path> isola soltanto i percorsi che iniziano per strutture/.
        from models import upload_subdir as _upload_subdir
        # Gli upload sono <cartella del db>/../uploads: vale finche' database_path e'
        # data/<file>, cosa che deploy/podman/config_container.py garantisce nel container.
        _uploads_base = os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(db_path)), '..', 'uploads')
        )
        uploads_dir, uploads_rel = _upload_subdir(
            'email', struttura_id,
            uploads_base=_uploads_base,
            single_struttura=(app_config or {}).get('single_struttura', False)
        )

        for msg_id in msg_ids:
            try:
                _process_email(
                    mail, msg_id, divisione_id, cfg_ia,
                    uploads_dir, db_path, account, app_config=app_config,
                    struttura_id=struttura_id, uploads_rel=uploads_rel
                )
            except Exception as e:
                # Il messaggio resta UNSEEN e viene ritentato al giro dopo:
                # la ricerca e' su UNSEEN, e con il vecchio fetch RFC822 —
                # che segna \Seen da solo — un errore qui perdeva il verbale.
                logger.error(f"Errore processando email {msg_id} per {account}: {e}")
                continue
            _segna_letta(mail, msg_id, account)

        if email_cfg.get('id'):
            _update_ultima_verifica(db_path, email_cfg['id'])

    except imaplib.IMAP4.error as e:
        logger.error(f"Errore IMAP per {account}: {e}")
    except Exception as e:
        logger.error(f"Errore generico email per {account}: {e}")
    finally:
        if mail:
            try:
                mail.close()
                mail.logout()
            except Exception:
                pass


def _segna_letta(mail, msg_id, account):
    """Marca il messaggio come letto dopo che e' stato elaborato."""
    try:
        mail.store(msg_id, '+FLAGS', r'\Seen')
    except Exception as e:
        logger.warning(f"Impossibile segnare come letta l'email {msg_id} di {account}: {e}")


def _scarica_messaggio(mail, msg_id):
    """Il messaggio `msg_id` senza segnarlo come letto. Solleva se il FETCH fallisce."""
    # BODY.PEEK[] non tocca il flag \Seen: e' chi chiama a segnare il
    # messaggio come letto, e solo se l'elaborazione e' arrivata in fondo.
    status, data = mail.fetch(msg_id, '(BODY.PEEK[])')
    # Un errore qui deve *sollevare*: chi chiama segna il messaggio come letto
    # subito dopo il ritorno, e un return silenzioso su un FETCH fallito
    # bruciava il messaggio senza averlo mai letto davvero.
    if status != 'OK':
        raise RuntimeError(f"FETCH non riuscito per l'email {msg_id}: {status}")
    if not data or not data[0] or not isinstance(data[0], (tuple, list)) or len(data[0]) < 2:
        raise RuntimeError(f"Risposta FETCH incompleta per l'email {msg_id}")

    raw_email = data[0][1]
    msg = email.message_from_bytes(raw_email)
    return msg


def _process_email(mail, msg_id, divisione_id, cfg_ia, uploads_dir, db_path, account, app_config=None, struttura_id=None, uploads_rel='email'):
    """Process a single email message: extract PDF attachments and analyze.

    `cfg_ia` e' la configurazione AI gia' risolta dal giro di casella.
    """
    import sqlite3
    import ai_service

    msg = _scarica_messaggio(mail, msg_id)

    subject = _decode_header(msg['Subject']) or '(nessun oggetto)'
    sender = _decode_header(msg['From']) or '(sconosciuto)'
    date_str = msg['Date'] or ''

    logger.info(f"Processando email: {subject} da {sender}")

    # Find PDF attachments
    pdf_attachments = []
    for part in msg.walk():
        content_type = part.get_content_type()
        filename = part.get_filename()

        if filename:
            filename = _decode_header(filename)

        if content_type == 'application/pdf' or (filename and filename.lower().endswith('.pdf')):
            pdf_data = part.get_payload(decode=True)
            if pdf_data:
                # M05: il mittente sceglie nome e content-type dell'allegato.
                # Un file che si dichiara PDF ma non lo e' finiva comunque in
                # uploads/ e restava scaricabile dalla coda import.
                if not allegati.contenuto_coerente(pdf_data[:4096], 'pdf'):
                    logger.warning(
                        f"Allegato scartato, non e' un PDF: {filename}")
                    continue
                pdf_attachments.append({
                    'filename': filename or 'allegato.pdf',
                    'data': pdf_data
                })

    if not pdf_attachments:
        logger.info(f"Nessun PDF allegato in: {subject}")
        return

    # Process each PDF
    for idx, att in enumerate(pdf_attachments):
        safe_name = None
        pdf_path = None
        uso = None
        import_id = None
        errore_pdf = None
        try:
            # Save PDF to disk con nome sicuro (previene path traversal)
            safe_base = secure_filename(att.get('filename', '') or 'allegato.pdf')
            if not safe_base or safe_base == '.pdf':
                safe_base = 'allegato.pdf'
            # Token casuale e non solo timestamp+indice: due allegati con lo
            # stesso nome arrivati nello stesso secondo si sovrascrivevano, e
            # il primo verbale spariva dal disco restando citato a database.
            safe_name = f"{int(datetime.now().timestamp())}_{uuid.uuid4().hex[:8]}_{safe_base}"
            pdf_path = os.path.join(uploads_dir, safe_name)
            with open(pdf_path, 'wb') as f:
                f.write(att['data'])

            # Testo vuoto = PDF scansionato. Un'eccezione = PDF illeggibile:
            # un provider cloud lo riceve comunque intero (via nativa), con
            # un warning; un provider locale no, e il record e' 'failed'.
            try:
                pdf_text = ai_service.extract_from_pdf(pdf_path)
            except Exception as pdfplumber_err:
                # Senza via nativa (provider locale o modello "solo testo")
                # non c'e' altro da tentare.
                if ai_service.capacita_modello(
                        cfg_ia.get('provider'),
                        ai_service.modello_effettivo(cfg_ia, cfg_ia['model_email'])
                ) == ai_service.SOLO_TESTO:
                    raise ValueError(f"PDF illeggibile: {pdfplumber_err}") from pdfplumber_err
                errore_pdf = pdfplumber_err
                pdf_text = ''
                logger.warning("PDF illeggibile per l'estrazione del testo: %s (%s): "
                               "si prova la lettura diretta del modello",
                               att['filename'], type(pdfplumber_err).__name__)
            scanned_pdf = len(pdf_text.strip()) < 20
            ai_model = cfg_ia['model_email']
            uso = ai_service.UsoIA()

            capacita, modello_pdf = ai_service.LEGGE_PDF, None
            avviso_modello = None
            if scanned_pdf:
                logger.info(f"PDF scansionato rilevato: {att['filename']} - analisi diretta del PDF")
                capacita, modello_pdf = ai_service.capacita_pdf(cfg_ia, ai_model)
                if capacita == ai_service.NON_VERIFICATO:
                    avviso_modello = ai_service.avviso_pdf_non_verificato(modello_pdf)
                    logger.warning('%s: %s', att['filename'], avviso_modello)

            # Classifica tipo documento. Un modello "solo testo" non legge un
            # PDF scansionato: nessuna chiamata, il documento va in coda.
            if capacita == ai_service.SOLO_TESTO:
                doc_type = TIPO_NON_CLASSIFICATO
            elif scanned_pdf:
                doc_type = ai_service.classify_email_document_type_from_pdf_document(
                    pdf_path, cfg_ia, ai_model, uso=uso)
            else:
                doc_type = ai_service.classify_email_document_type(
                    pdf_text, cfg_ia, ai_model, uso=uso)
            logger.info(f"Tipo documento rilevato: {doc_type} per {att['filename']}")

            # La classificazione del PDF ingoia gli errori: su un PDF
            # illeggibile "non classificato" vuol dire che nemmeno il modello
            # lo ha letto.
            if errore_pdf is not None and doc_type == TIPO_NON_CLASSIFICATO:
                raise ValueError('il modello non ha riconosciuto il documento')

            # M14: se il tipo non e' riconosciuto il documento non viene
            # importato come manutenzione "per default": finisce in coda,
            # da classificare a mano.
            errore_coda = 'In attesa di revisione manuale'

            if capacita == ai_service.SOLO_TESTO:
                logger.info("PDF scansionato e modello %s solo testo: %s in coda",
                            modello_pdf, att['filename'])
                tipo_import_value = 'verbale_email'
                apparecchio_id = None
                ai_response = None
                parsed_data_str = None
                righe_preview = []
                totale = 0
                righe_imp = 0
                errore_coda = ai_service.messaggio_pdf_scansionato(modello_pdf)

            elif doc_type == TIPO_NON_CLASSIFICATO:
                logger.info(
                    "Documento non classificato: %s messo in coda per revisione",
                    att['filename'])
                tipo_import_value = 'verbale_email'
                apparecchio_id = None
                ai_response = None
                parsed_data_str = None
                righe_preview = []
                totale = 0
                righe_imp = 0
                errore_coda = ('Tipo di documento non riconosciuto: '
                               'classificare a mano prima di importare')

            elif doc_type == 'verifica_elettrica':
                # Branch verifiche di sicurezza elettrica
                items, ai_response = ai_service.analizza_testo_o_pdf(
                    ai_service.analyze_verifiche_with_ai,
                    ai_service.analyze_verifiche_from_pdf_document,
                    pdf_text, pdf_path, scanned_pdf, cfg_ia, ai_model, uso=uso)
                apparecchio_id = None
                tipo_import_value = 'verifica_elettrica'
                righe_preview = []
                verifiche_importate = 0

                conn = sqlite3.connect(db_path, timeout=10)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                try:
                    for item in items:
                        matricola = (item.get('matricola') or '').strip()
                        item_app_id = _find_apparecchio(
                            conn, matricola, divisione_id, struttura_id=struttura_id,
                            modello=item.get('modello'), marca=item.get('marca'))

                        if not item_app_id:
                            righe_preview.append(_riga_preview(
                                item, None, False,
                                'Apparecchio non individuato dalla matricola'))
                            continue
                        # M14: stessa validazione del form e dell'import
                        # manuale. Una data illeggibile o un esito che l'AI
                        # non ha capito mandano la riga in revisione, non in
                        # archivio con un 'positivo' inventato.
                        puliti, errori = valida_verifica(item)
                        if errori:
                            righe_preview.append(_riga_preview(
                                item, item_app_id, False,
                                messaggio_errori(errori)))
                            continue
                        try:
                            periodicita_v = puliti['periodicita_giorni']
                            prossima = puliti['prossima_scadenza']
                            if not prossima:
                                d = datetime.strptime(puliti['data_verifica'], '%Y-%m-%d')
                                d += timedelta(days=periodicita_v)
                                prossima = d.strftime('%Y-%m-%d')

                            conn.execute(
                                """INSERT INTO verifiche
                                   (apparecchio_id, data_verifica, prossima_scadenza,
                                    periodicita_giorni, esito, tecnico_ditta, note)
                                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                                (
                                    item_app_id,
                                    puliti['data_verifica'],
                                    prossima,
                                    periodicita_v,
                                    puliti['esito'],
                                    item.get('tecnico_ditta'),
                                    item.get('note'),
                                )
                            )
                            verifiche_importate += 1
                            apparecchio_id = item_app_id
                            righe_preview.append(_riga_preview(item, item_app_id, True))
                            logger.info(f"Auto-importata verifica per apparecchio {matricola}")
                        except Exception as e:
                            logger.error(f"Errore auto-import verifica: {e}")
                            righe_preview.append(_riga_preview(
                                item, item_app_id, False,
                                f"Errore in fase di inserimento: {e}"))
                    conn.commit()
                finally:
                    conn.close()

                parsed_data_str = json.dumps(items)
                totale = len(items)
                righe_imp = verifiche_importate

            else:
                # Branch manutenzioni — il documento può contenere più interventi
                tipo_import_value = 'verbale_email'
                (parsed_items, ai_response, righe_preview, righe_imp,
                 apparecchio_id) = _inserisci_verbale_pdf(
                    pdf_path, safe_base, pdf_text, scanned_pdf, cfg_ia, ai_model, uso,
                    divisione_id, struttura_id, db_path, app_config)
                parsed_data_str = json.dumps(parsed_items)
                totale = len(parsed_items)

            # Save import record.
            # 'completed' solo se *ogni* elemento estratto e' stato importato:
            # fino alla 2.8.0 bastava un intervento su dieci, e gli altri nove
            # sparivano dalla coda sopravvivendo solo dentro il JSON grezzo.
            completato = totale > 0 and righe_imp >= totale
            import_id = _save_email_import(
                db_path, divisione_id, att['filename'],
                f"{uploads_rel}/{safe_name}", sender, subject,
                tipo_import_value=tipo_import_value,
                stato='completed' if completato else 'pending',
                ai_prompt=f"[System prompt + PDF text ({len(pdf_text)} chars)]",
                ai_response=ai_response,
                parsed_data=parsed_data_str,
                apparecchio_id=apparecchio_id,
                errori=_errori_con_avviso(None if completato else errore_coda,
                                          avviso_modello),
                totale_righe=totale,
                righe_importate=righe_imp,
                struttura_id=struttura_id,
                righe=righe_preview
            )

        except Exception as e:
            tb = traceback.format_exc()
            err_safe = str(e).encode('ascii', errors='replace').decode('ascii')
            logger.error(f"Errore processando PDF {att['filename']}: {err_safe}\n{tb}")
            errori = str(e)
            if errore_pdf is not None:
                # Anche la via nativa e' fallita: il motivo dice tutte e due.
                errori = f"PDF illeggibile: {errore_pdf}; lettura diretta non riuscita: {e}"
            import_id = _save_email_import(
                db_path, divisione_id, att['filename'],
                f"{uploads_rel}/{safe_name}" if safe_name else '',
                sender, subject,
                stato='failed', errori=errori,
                struttura_id=struttura_id
            )

        # Fuori dal try: il registro non deve poter produrre un secondo record
        # 'failed' per lo stesso allegato. Anche un'analisi fallita dopo aver
        # chiamato il modello e' stata pagata.
        _registra_uso_email(cfg_ia, uso, import_id, pdf_path, struttura_id, db_path)


def _inserisci_verbale_pdf(pdf_path, safe_base, pdf_text, scanned_pdf, cfg_ia, ai_model,
                           uso, divisione_id, struttura_id, db_path, app_config):
    """Analizza un verbale PDF e inserisce le manutenzioni degli apparecchi trovati.

    Il PDF viene copiato fra i verbali e allegato a ogni manutenzione inserita;
    le righe senza apparecchio, o non valide, restano `pending` con la nota.
    Restituisce (parsed_items, ai_response, righe_preview, importati,
    ultimo_apparecchio_id).
    """
    import sqlite3
    import ai_service

    parsed_items, ai_response = ai_service.analizza_testo_o_pdf(
        ai_service.parse_verbale_with_ai,
        ai_service.parse_verbale_from_pdf_document,
        pdf_text, pdf_path, scanned_pdf, cfg_ia, ai_model, uso=uso)

    imported_count = 0
    last_apparecchio_id = None
    righe_preview = []

    # Copy PDF to verbali folder for attachment to manutenzioni
    from models import upload_subdir as _upload_subdir
    _uploads_base = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(db_path)), '..', 'uploads')
    )
    verbali_dir, verbale_rel_prefix = _upload_subdir(
        'verbali', struttura_id,
        uploads_base=_uploads_base,
        single_struttura=(app_config or {}).get('single_struttura', False)
    )
    verbale_name = f"{int(datetime.now().timestamp())}_{uuid.uuid4().hex[:8]}_{safe_base}"
    verbale_dest = os.path.join(verbali_dir, verbale_name)
    import shutil
    shutil.copy2(pdf_path, verbale_dest)
    verbale_rel_path = f"{verbale_rel_prefix}/{verbale_name}"

    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        for parsed_data in parsed_items:
            matricola = (parsed_data.get('matricola') or '').strip()
            apparecchio_id = _find_apparecchio(
                conn, matricola, divisione_id, struttura_id=struttura_id,
                modello=parsed_data.get('modello'), marca=parsed_data.get('marca'))

            if apparecchio_id:
                last_apparecchio_id = apparecchio_id
            else:
                righe_preview.append(_riga_preview(
                    parsed_data, None, False,
                    'Apparecchio non individuato dalla matricola'))
                continue
            # M14: stessa validazione del form e dell'import
            # manuale; una riga incoerente resta in revisione.
            puliti, errori = valida_manutenzione(parsed_data)
            if errori:
                righe_preview.append(_riga_preview(
                    parsed_data, apparecchio_id, False,
                    messaggio_errori(errori)))
                continue
            try:
                tipo_m = puliti['tipo']
                conn.execute(
                    """INSERT INTO manutenzioni
                       (apparecchio_id, tipo, data_intervento, prossima_scadenza,
                        periodicita_giorni, tecnico_ditta, descrizione, esito, costo,
                        verbale_path)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        apparecchio_id,
                        tipo_m,
                        puliti['data_intervento'],
                        puliti['prossima_scadenza'],
                        puliti['periodicita_giorni'],
                        parsed_data.get('tecnico_ditta'),
                        parsed_data.get('descrizione'),
                        parsed_data.get('esito'),
                        puliti['costo'],
                        verbale_rel_path
                    )
                )
                imported_count += 1
                righe_preview.append(_riga_preview(parsed_data, apparecchio_id, True))
                logger.info(f"Auto-importata manutenzione per apparecchio {matricola} con verbale allegato")
            except Exception as e:
                logger.error(f"Errore auto-import manutenzione {matricola}: {e}")
                righe_preview.append(_riga_preview(
                    parsed_data, apparecchio_id, False,
                    f"Errore in fase di inserimento: {e}"))
        conn.commit()
    finally:
        conn.close()

    return parsed_items, ai_response, righe_preview, imported_count, last_apparecchio_id


def _registra_uso_email(cfg_ia, uso, import_id, pdf_path, struttura_id, db_path):
    """Una riga di uso_ia_principale per l'allegato analizzato, se l'ha
    pagato il deployment e se almeno una chiamata e' arrivata al provider.
    Senza divisione ne' utente: la posta non ne ha. Non solleva mai."""
    try:
        if not cfg_ia.get('usa_principale') or uso is None or not uso.chiamate:
            return
        import ai_service
        from models import registra_uso_principale
        registra_uso_principale(
            struttura_id, None, None, import_id, 'email',
            cfg_ia.get('provider'),
            ai_service.modello_effettivo(cfg_ia, cfg_ia.get('model_email')),
            ai_service.pagine_documento(pdf_path, 'pdf'), uso, db_path=db_path)
    except Exception:
        logger.exception('registro uso IA non scritto (email, import %s)', import_id)


def _find_apparecchio(conn, matricola, divisione_id=None, struttura_id=None,
                      modello=None, marca=None):
    """Trova l'apparecchio di una matricola dentro lo scope indicato.

    Senza struttura_id né divisione_id non si cerca: la matricola non è unica
    fra strutture diverse e fino alla 2.7.1 il fallback senza scope poteva
    restituire l'apparecchio di un altro tenant, sul quale poi venivano scritte
    manutenzioni e verifiche. Nessuno scope significa nessun risultato.

    Nemmeno dentro lo scope la matricola è una chiave: UNIQUE è su
    struttura+modello+matricola. Se più apparecchi la portano e il documento
    non dice quale, si restituisce None e il verbale finisce in coda per la
    scelta manuale: scrivere una manutenzione sull'apparecchio sbagliato è
    peggio che non scriverla.
    """
    if not matricola:
        return None
    from models import scegli_apparecchio as _scegli

    def _decidi(righe):
        riga, _motivo = _scegli(righe, modello=modello, marca=marca)
        return riga['id'] if riga else None

    # Priorità: filtra per struttura_id se disponibile
    if struttura_id:
        righe = conn.execute(
            "SELECT id, marca, modello FROM apparecchi "
            "WHERE matricola = ? AND struttura_id = ? AND stato != 'dismesso'",
            (matricola, struttura_id)
        ).fetchall()
        if righe:
            return _decidi(righe)
        if not divisione_id:
            return None
    # Fallback: filtra per divisione_id
    if not divisione_id:
        return None
    righe = conn.execute(
        "SELECT id, marca, modello FROM apparecchi "
        "WHERE matricola = ? AND divisione_id = ? AND stato != 'dismesso'",
        (matricola, divisione_id)
    ).fetchall()
    return _decidi(righe)


def _decode_header(value):
    """Decode an email header value."""
    if not value:
        return ''
    decoded_parts = email.header.decode_header(value)
    parts = []
    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            parts.append(part.decode(charset or 'utf-8', errors='replace'))
        else:
            parts.append(part)
    return ' '.join(parts)


def _riga_preview(dati, apparecchio_id, importata, nota=None):
    """Descrive l'esito di un singolo elemento estratto dal documento.

    'imported' e' definitivo, 'pending' significa che l'elemento aspetta la
    revisione manuale: e' il motivo per cui la nota accompagna sempre la riga.
    """
    return {
        'dati': dati,
        'apparecchio_id': apparecchio_id,
        'confidenza': 1.0 if apparecchio_id else None,
        'stato': 'imported' if importata else 'pending',
        'nota': nota
    }


def _errori_con_avviso(errore_coda, avviso):
    """Unisce il motivo della coda e l'avviso sul modello non verificato."""
    if errore_coda and avviso:
        return f'{errore_coda}; {avviso}'
    return errore_coda or avviso or None


def _save_email_import(db_path, divisione_id, filename, filepath, email_from, email_subject,
                       tipo_import_value='verbale_email', stato='pending', ai_prompt=None,
                       ai_response=None, parsed_data=None, apparecchio_id=None, errori=None,
                       totale_righe=1, righe_importate=None, struttura_id=None, righe=None,
                       imported_by=None, hash_sha256=None, riconoscimento=None):
    """Salva il record di import e una riga import_preview per ogni elemento.

    Le righe sono l'unico posto in cui un elemento non importato resta
    raggiungibile: senza di esse la revisione manuale vedeva solo il primo
    intervento del PDF e gli altri erano leggibili solo nel JSON grezzo.
    `imported_by`, `hash_sha256` e `riconoscimento` (JSON) servono al flusso
    automatico della 3.0.0; il vecchio flusso li lascia NULL.
    Restituisce l'id del record creato.
    """
    if righe_importate is None:
        righe_importate = 1 if stato == 'completed' else 0
    import sqlite3
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        cur = conn.execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, divisione_id, struttura_id,
                email_from, email_subject,
                totale_righe, righe_importate, stato, ai_prompt, ai_response, errori_dettaglio,
                imported_by, hash_sha256, riconoscimento)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tipo_import_value, filename, filepath, divisione_id, struttura_id,
                email_from, email_subject,
                totale_righe, righe_importate,
                stato, ai_prompt, ai_response,
                errori, imported_by, hash_sha256, riconoscimento
            )
        )
        import_id = cur.lastrowid
        for numero, riga in enumerate(righe or [], start=1):
            conn.execute(
                """INSERT INTO import_preview
                   (import_id, riga_numero, dati_estratti, apparecchio_match_id,
                    match_confidence, stato, note_revisione)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    import_id, numero,
                    json.dumps(riga.get('dati') or {}),
                    riga.get('apparecchio_id'),
                    riga.get('confidenza'),
                    riga.get('stato') or 'pending',
                    riga.get('nota')
                )
            )
        conn.commit()
        return import_id
    finally:
        conn.close()


def _update_ultima_verifica(db_path, config_id):
    """Update the last check timestamp for an email config."""
    import sqlite3
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        conn.execute(
            "UPDATE email_config SET ultima_verifica = datetime('now') WHERE id = ?",
            (config_id,)
        )
        conn.commit()
    finally:
        conn.close()


def check_all_emails(app):
    """
    Check configured IMAP mailbox.
    Called by the scheduler. Reads IMAP settings from app config (config.json).
    """
    app_config = app.config['APP_CONFIG']
    db_path = app.config['DATABASE_PATH']

    if not app_config.get('imap_enabled'):
        logger.debug("Monitoraggio email IMAP non abilitato.")
        return

    imap_account = app_config.get('imap_account', '').strip()
    imap_server = app_config.get('imap_server', '').strip()

    if not imap_account or not imap_server:
        logger.warning("IMAP abilitato ma account o server non configurati.")
        return

    # L'account IMAP è configurato a livello globale, quindi non porta con sé una
    # struttura. Se il deployment ne ha una sola, i verbali sono suoi: senza questa
    # attribuzione i record finirebbero con struttura_id NULL e la coda email
    # resterebbe invisibile a ogni utente (che filtra per struttura).
    struttura_id = _struttura_unica(db_path)
    if struttura_id is None:
        # Fino alla 2.7.1 qui si proseguiva con struttura_id None: i verbali
        # finivano senza attribuzione e _find_apparecchio() cercava la matricola
        # su tutto il database, scrivendo manutenzioni e verifiche
        # sull'apparecchio di un'altra struttura. Meglio non importare nulla.
        logger.error(
            "IMAP globale con più strutture attive (o nessuna): import email "
            "sospeso. I verbali non sarebbero attribuibili a una struttura e "
            "potrebbero finire sugli apparecchi di un'altra. Configurare "
            "l'import per struttura."
        )
        return

    email_cfg = {
        'id': None,
        'email_account': imap_account,
        'password': app_config.get('imap_password', ''),
        'imap_server': imap_server,
        'imap_port': app_config.get('imap_port', 993),
        'imap_ssl': app_config.get('imap_ssl', True),
        'divisione_id': None,
        'struttura_id': struttura_id,
    }

    logger.info(f"Controllo account email: {imap_account}")
    try:
        # Lo scheduler gira in un thread senza contesto applicativo, e la
        # configurazione IA di struttura si legge con get_db(): senza questo
        # contesto ogni giro finiva in "Working outside of application
        # context" prima ancora di aprire la casella.
        with app.app_context():
            check_emails_for_division(email_cfg, app_config, db_path)
    except Exception as e:
        logger.error(f"Errore controllo email per {imap_account}: {e}")
