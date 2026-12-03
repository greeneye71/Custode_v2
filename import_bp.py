"""
MedInventory - Import Blueprint
AI-powered unified import: upload, classify, analyze, preview, approve.
Supports: inventario, verbale di manutenzione, verifica di sicurezza elettrica.
"""

import dataclasses
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone

from flask import (
    Blueprint, jsonify, render_template, request, redirect, url_for,
    flash, g, current_app
)

import allegati
import annulla_import
import coda_import
import inventario_assenti
from import_esecuzione import (DOC_TYPE_LABELS, Esecutore, Scelte, esegui_import,
                               chiudi_import, ImportNonEseguibile,
                               _rimuovi_file_copiati)  # noqa: F401
from auth import login_required, superadmin_required
from riconoscimento_struttura import Riconoscimento
from models import (query_one, query_all, execute, log_attivita, upload_subdir,
                    nome_file_unico, apparecchio_accessibile,
                    filtro_divisione, scegli_apparecchio, get_db, transazione,
                    rimuovi_allegati_orfani)

import_bp = Blueprint('import', __name__)
logger = logging.getLogger('medinventory.import')

ALLOWED_IMPORT_EXT = {'xlsx', 'xls', 'pdf', 'csv'}


def _parse_email_ai_response(raw):
    """Parse AI response JSON, handling string-wrapped JSON and array responses."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        # FIX 9: se l'AI restituisce un array JSON, usa il primo elemento
        if isinstance(parsed, list) and parsed:
            return parsed[0] if isinstance(parsed[0], dict) else {}
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, str):
            start = parsed.find('{')
            end = parsed.rfind('}') + 1
            if start >= 0 and end > start:
                return json.loads(parsed[start:end])
        return {}
    except (json.JSONDecodeError, TypeError):
        return {}

def _righe_email(record):
    """Le righe di un import email: una per ogni elemento estratto dal documento.

    I record creati prima della 2.8.0 non hanno righe in import_preview: per
    loro si ricostruisce l'unica riga che la revisione manuale mostrava, cosi'
    la coda storica resta lavorabile senza migrazione dei dati.
    """
    righe = query_all(
        """SELECT id, riga_numero, dati_estratti, apparecchio_match_id, stato,
                  note_revisione
           FROM import_preview
           WHERE import_id = ?
           ORDER BY riga_numero, id""",
        (record['id'],)
    )
    if righe:
        return [{
            'preview_id': r['id'],
            'numero': r['riga_numero'] or 0,
            'dati': _parse_email_ai_response(r['dati_estratti']),
            'apparecchio_match_id': r['apparecchio_match_id'],
            'stato': r['stato'] or 'pending',
            'nota': r['note_revisione'],
        } for r in righe]
    return [{
        'preview_id': None,
        'numero': 1,
        'dati': _parse_email_ai_response(record.get('ai_response')),
        'apparecchio_match_id': None,
        'stato': 'imported' if record.get('stato') == 'completed' else 'pending',
        'nota': None,
    }]


def _aggiorna_stato_import(import_id):
    """Allinea import_history alle sue righe.

    Il record esce dalla coda solo quando nessuna riga e' piu' in attesa: fino
    alla 2.8.0 la prima conferma lo marcava 'completed' e gli altri interventi
    dello stesso verbale non erano piu' raggiungibili da nessuna pagina.
    """
    conteggi = query_one(
        """SELECT COUNT(*) AS totale,
                  SUM(CASE WHEN stato = 'imported' THEN 1 ELSE 0 END) AS importate,
                  SUM(CASE WHEN stato = 'pending' THEN 1 ELSE 0 END) AS pendenti
           FROM import_preview WHERE import_id = ?""",
        (import_id,)
    )
    totale = (conteggi or {}).get('totale') or 0
    if not totale:
        # Record storico senza righe: resta il comportamento a riga singola.
        execute(
            """UPDATE import_history SET stato = 'completed', righe_importate = 1,
                      completed_at = datetime('now') WHERE id = ?""",
            (import_id,)
        )
        return 0
    importate = conteggi['importate'] or 0
    pendenti = conteggi['pendenti'] or 0
    if pendenti:
        execute(
            "UPDATE import_history SET stato = 'pending', righe_importate = ? WHERE id = ?",
            (importate, import_id)
        )
    else:
        execute(
            """UPDATE import_history SET stato = ?, righe_importate = ?,
                      completed_at = datetime('now') WHERE id = ?""",
            ('completed' if importate else 'failed', importate, import_id)
        )
    return pendenti


def _ruolo_vede_ogni_divisione():
    """True per i ruoli che leggono l'intera struttura, divisioni comprese.

    Gli import arrivati dalla posta hanno divisione_id NULL: non appartengono
    ad alcun reparto, quindi possono gestirli solo questi ruoli.
    """
    return getattr(g, 'user', {}).get('ruolo') in ('admin', 'tecnico', 'superadmin')


def get_import_in_scope(import_id):
    """Restituisce il record di import solo se e' nello scope di chi chiede.

    Senza questo controllo qualunque utente autenticato potrebbe leggere le
    estrazioni AI di un altro tenant — o eseguirne l'import — indovinando l'id.
    Oltre alla struttura si controlla la divisione: fino alla 2.8.0 un ruolo
    'utente' apriva ed eseguiva gli import dei reparti a cui non e' assegnato.
    """
    struttura_id = getattr(g, 'struttura_id', None)
    if struttura_id is None:
        # Superadmin senza impersonazione: vista globale.
        if g.user['ruolo'] == 'superadmin':
            return query_one("SELECT * FROM import_history WHERE id = ?", (import_id,))
        return None
    rec = query_one(
        "SELECT * FROM import_history WHERE id = ? AND struttura_id = ?",
        (import_id, struttura_id)
    )
    if not rec:
        return None
    if not _ruolo_vede_ogni_divisione():
        ids = [d['id'] for d in getattr(g, 'divisioni', [])]
        if rec['divisione_id'] not in ids:
            return None
    return rec


def _scope_import(alias='ih'):
    """Clausola di scope per gli elenchi di import_history.

    Stessa semantica di get_import_in_scope(): superadmin senza impersonazione
    vede tutto, chi ha una struttura attiva vede la sua, chiunque altro non vede
    nulla. Fino alla 2.7.1 gli elenchi cadevano invece su una query senza
    filtro, e un admin senza struttura attiva leggeva gli import di tutti.
    """
    struttura_id = getattr(g, 'struttura_id', None)
    if struttura_id is None:
        if g.user['ruolo'] == 'superadmin':
            return '', []
        return 'AND 1=0', []
    if _ruolo_vede_ogni_divisione():
        return f'AND {alias}.struttura_id = ?', [struttura_id]
    # Stesso perimetro di get_import_in_scope(): l'elenco non deve mostrare
    # righe che l'utente non potrebbe comunque aprire.
    ids = [d['id'] for d in getattr(g, 'divisioni', [])]
    if not ids:
        return 'AND 1=0', []
    segnaposto = ','.join('?' * len(ids))
    return (f'AND {alias}.struttura_id = ? AND {alias}.divisione_id IN ({segnaposto})',
            [struttura_id] + ids)


@import_bp.route('/import')
@login_required
def upload():
    """Upload page for unified document import."""
    return render_template('import/upload.html', divisioni=g.divisioni)


@import_bp.route('/import/analizza', methods=['POST'])
@login_required
def analizza():
    """Upload file, create pending import record, start AI analysis in background thread."""
    file = request.files.get('file')
    divisione_id = request.form.get('divisione_id')

    if not file or not file.filename:
        flash('Nessun file selezionato.', 'warning')
        return redirect(url_for('import.upload'))

    if not divisione_id:
        flash('Seleziona una divisione.', 'warning')
        return redirect(url_for('import.upload'))

    try:
        divisione_id = int(divisione_id)
    except ValueError:
        flash('Divisione non valida.', 'danger')
        return redirect(url_for('import.upload'))

    # g.divisioni e' gia' scoped alla struttura corrente per ogni ruolo
    # (auth.py): saltare il controllo per l'admin permetteva di attribuire
    # l'import a una divisione di un'altra struttura, semplicemente
    # indovinandone l'id. Nessun ruolo va escluso da questo controllo.
    accessible_ids = [d['id'] for d in g.divisioni]
    if divisione_id not in accessible_ids:
        flash('Divisione non accessibile.', 'danger')
        return redirect(url_for('import.upload'))

    rifiuto = allegati.verifica(
        file, ALLOWED_IMPORT_EXT,
        f'Formato non supportato. Usa: {", ".join(ALLOWED_IMPORT_EXT)}')
    if rifiuto:
        flash(rifiuto, 'danger')
        return redirect(url_for('import.upload'))
    ext = allegati.estensione(file.filename)

    config = current_app.config['APP_CONFIG']

    # struttura_id derivata dalla divisione selezionata (fonte autoritativa)
    _div_row = query_one("SELECT struttura_id FROM divisioni WHERE id = ?", (divisione_id,))
    _struttura_import = _div_row['struttura_id'] if _div_row else getattr(g, 'struttura_id', None)

    # La configurazione AI si risolve una volta sola, qui, per la struttura
    # dell'import (non g.struttura_id: un superadmin che non impersona ha None
    # e avrebbe controllato la configurazione globale). Il thread la riceve
    # gia' risolta e non rilegge strutture_config a ogni pagina.
    from ai_service import check_ai_configured, get_ai_config
    cfg_ia = get_ai_config(struttura_id=_struttura_import, config=config)
    ai_ok, ai_error = check_ai_configured(cfg_ia=cfg_ia, uso='import')
    if not ai_ok:
        flash(ai_error, 'danger')
        return redirect(url_for('import.upload'))

    # M07: uno slot di analisi si prenota prima di salvare il file. Senza tetto
    # ogni upload faceva partire un thread in piu', e bastavano pochi documenti
    # per saturare processo e quota AI. Si rifiuta prima di scrivere su disco:
    # un file salvato e un import 'processing' che non parte sarebbero peggio
    # del rifiuto.
    if not coda_import.prenota(_struttura_import, config):
        flash("Ci sono gia' troppe analisi AI in corso. "
              'Attendi che una finisca e riprova.', 'warning')
        return redirect(url_for('import.upload'))

    # Da qui allo start del lavoro lo slot e' prenotato ma nessuno lo
    # rilascera': se il salvataggio o l'INSERT falliscono va restituito a mano,
    # altrimenti dopo qualche errore il deployment non accetta piu' import.
    try:
        # Save uploaded file (in cartella scoped per struttura: i sorgenti di import
        # sono serviti da /uploads/<path>, che isola solo i percorsi strutture/<id>/)
        uploads_dir, _import_rel_prefix = upload_subdir('import', _struttura_import)
        # Identifica la cartella pages_<...> in cui viene spezzato il PDF: con il
        # solo secondo, due import avviati insieme scrivevano le proprie pagine
        # nella stessa cartella e si mescolavano.
        timestamp = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
        filename = nome_file_unico(file.filename)
        filepath = os.path.join(uploads_dir, filename)
        file.save(filepath)

        # Create import_history record in 'processing' state.
        # tipo_import is set to 'inventario' as placeholder; the background thread
        # will update it once the document is classified.
        cursor = execute(
            """INSERT INTO import_history
               (tipo_import, filename, filepath, tipo_documento, divisione_id,
                struttura_id, stato, imported_by)
               VALUES ('inventario', ?, ?, ?, ?, ?, 'processing', ?)""",
            (file.filename, f"{_import_rel_prefix}/{filename}", ext, divisione_id,
             _struttura_import, g.user['id'])
        )
        import_id = cursor.lastrowid

        # Capture request-context values before leaving the request
        app_obj = current_app._get_current_object()
        uploads_path = current_app.config['UPLOADS_PATH']
        # _struttura_import (non g.struttura_id) e' il valore autoritativo: e'
        # lo stesso gia' usato sopra per l'INSERT in import_history.
        # g.struttura_id puo' essere None (superadmin che non impersona, admin
        # la cui struttura e' stata disattivata) mentre l'import ha comunque una
        # struttura precisa, derivata dalla divisione scelta: passare
        # g.struttura_id al thread faceva perdere il filtro di struttura al
        # match automatico degli apparecchi (_match_apparecchi), che allora
        # cercava su tutte le strutture.
        _struttura_id = _struttura_import
        user_id = g.user['id']
        remote_addr = request.remote_addr

        # Lo slot prenotato sopra viene rilasciato da coda_import.avvia() quando
        # il lavoro finisce, riuscito o fallito che sia.
        coda_import.avvia(
            _struttura_id,
            _run_import_async,
            args=(app_obj, import_id, filepath, ext, file.filename, filename,
                  divisione_id, cfg_ia, timestamp,
                  user_id, remote_addr, uploads_path, _struttura_id),
            nome=f'import-{import_id}',
        )
    except Exception:
        coda_import.rilascia(_struttura_import)
        raise

    return redirect(url_for('import.attendi', id=import_id))


@import_bp.route('/import/<int:id>/attendi')
@login_required
def attendi(id):
    """Waiting page: polls status while AI analysis runs in background."""
    import_rec = get_import_in_scope(id)
    if not import_rec:
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))
    # If already done (e.g. page refresh), redirect straight to result
    if import_rec['stato'] == 'completed':
        return redirect(url_for('import.preview', id=id))
    if import_rec['stato'] == 'failed':
        flash(import_rec.get('errori_dettaglio') or 'Analisi fallita.', 'danger')
        return redirect(url_for('import.upload'))
    return render_template('import/attendi.html', import_rec=import_rec)


@import_bp.route('/import/<int:id>/stato')
@login_required
def stato(id):
    """Return current processing status as JSON (polled by attendi.html)."""
    import_rec = get_import_in_scope(id)
    if not import_rec:
        return jsonify({'stato': 'failed', 'errori_dettaglio': 'Import non trovato.'})

    resp = {'stato': import_rec['stato']}
    if import_rec['stato'] == 'completed':
        resp['redirect'] = url_for('import.preview', id=id)
        resp['tipo_label'] = DOC_TYPE_LABELS.get(
            import_rec['tipo_import'], import_rec['tipo_import'])
    elif import_rec['stato'] == 'failed':
        resp['errori_dettaglio'] = import_rec['errori_dettaglio'] or 'Errore sconosciuto.'
    return jsonify(resp)


# ---------------------------------------------------------------------------
# Background async analysis (no Flask request context)
# ---------------------------------------------------------------------------

def _fallisci_import(import_id, messaggio):
    execute("UPDATE import_history SET stato='failed', errori_dettaglio=? WHERE id=?",
            (messaggio, import_id))


def _run_import_async(app, import_id, filepath, ext, orig_name, safe_name,
                      divisione_id, cfg_ia, timestamp,
                      user_id, remote_addr, uploads_path, struttura_id=None,
                      uso=None, origine='import', tipo_noto=None):
    """Thread target: classify + analyze document, populate import_preview.

    `cfg_ia` e' la configurazione AI gia' risolta da analizza(): qui non si
    rilegge. `uso` somma i token di classificazione e analisi; chi ha gia'
    fatto una chiamata (il riconoscimento della posta) passa il proprio, cosi'
    il registro ha una sola riga per documento. `origine` ('import' | 'email')
    va nel registro d'uso; `tipo_noto` salta la classificazione.
    """
    with app.app_context():
        try:
            from ai_service import UsoIA
            if uso is None:
                uso = UsoIA()

            # L'interruttore puo' essere stato spento mentre l'analisi era in
            # coda: si rilegge la sola colonna, il resto di cfg_ia non cambia.
            from ai_service import MESSAGGIO_PRINCIPALE_NON_CONSENTITO
            from models import ia_principale_consentita
            if cfg_ia.get('usa_principale') and not ia_principale_consentita(struttura_id):
                _fallisci_import(import_id, MESSAGGIO_PRINCIPALE_NON_CONSENTITO)
                return

            # Il registro d'uso si scrive qualunque sia l'esito, purche' almeno
            # una chiamata sia arrivata al provider: anche un'analisi che
            # finisce 'failed' dopo aver chiamato il modello e' stata pagata.
            try:
                analizza_import(
                    import_id, filepath, ext, orig_name, safe_name, divisione_id,
                    cfg_ia, timestamp, user_id, remote_addr, uploads_path,
                    struttura_id, uso, tipo_noto=tipo_noto)
            finally:
                _registra_uso_import(cfg_ia, uso, import_id, filepath, ext,
                                     struttura_id, divisione_id, user_id,
                                     origine=origine)

        except Exception as e:
            # Qui arrivano anche RispostaTroncata ("Risposta del modello ...
            # troncata: ...") e TestoTroppoLungo di un Excel/CSV ("Documento
            # troppo lungo per l'analisi (N caratteri): dividerlo"): il loro
            # messaggio e' gia' quello da mostrare.
            logger.error(f"Import async error (import_id={import_id}): {e}", exc_info=True)
            try:
                _fallisci_import(import_id, str(e)[:1000])
            except Exception:
                pass


def analizza_import(import_id, filepath, ext, orig_name, safe_name, divisione_id,
                    cfg_ia, timestamp, user_id, remote_addr, uploads_path,
                    struttura_id, uso, tipo_noto=None):
    """Estrazione del testo, classificazione e analisi del documento.

    `tipo_noto` (uno di TIPI_IMPORT) salta la sola chiamata di classificazione:
    il controllo sui PDF scansionati resta.
    """
    from ai_service import extract_text_from_file, capacita_pdf, SOLO_TESTO
    errore_pdf = None
    try:
        text = extract_text_from_file(filepath, ext)
    except Exception as e:
        if ext != 'pdf':
            raise
        # Un PDF che pdfplumber non apre puo' ancora leggerlo un modello
        # cloud, che lo riceve intero; un provider locale o un modello
        # "solo testo" no.
        if capacita_pdf(cfg_ia, cfg_ia['model_email'], cfg_ia['model_import'])[0] == SOLO_TESTO:
            _fallisci_import(import_id, f'PDF illeggibile: {e}'[:1000])
            return
        logger.warning('Import %s: PDF illeggibile per l\'estrazione del testo (%s): '
                       'si prova la lettura diretta del modello', import_id, e)
        errore_pdf, text = e, ''
    if errore_pdf is None:
        _analizza_estratto(import_id, filepath, ext, text, orig_name, safe_name,
                           divisione_id, cfg_ia, timestamp, user_id, remote_addr,
                           uploads_path, struttura_id, uso, tipo_noto=tipo_noto)
        return
    # Via nativa su un PDF illeggibile: se fallisce anche questa, il motivo
    # dice tutte e due le cose.
    prefisso = f'PDF illeggibile: {errore_pdf}; lettura diretta non riuscita: '
    try:
        _analizza_estratto(import_id, filepath, ext, text, orig_name, safe_name,
                           divisione_id, cfg_ia, timestamp, user_id, remote_addr,
                           uploads_path, struttura_id, uso, prefisso_errore=prefisso,
                           tipo_noto=tipo_noto)
    except Exception as e:
        raise ValueError(f'{prefisso}{e}') from e


_classifica_e_analizza = analizza_import


def _analizza_estratto(import_id, filepath, ext, text, orig_name, safe_name,
                       divisione_id, cfg_ia, timestamp, user_id, remote_addr,
                       uploads_path, struttura_id, uso, prefisso_errore='',
                       tipo_noto=None):
    from ai_service import (
        classify_document_type, classify_document_type_from_pdf,
        capacita_pdf, messaggio_pdf_scansionato, avviso_pdf_non_verificato,
        SOLO_TESTO, NON_VERIFICATO,
    )
    is_scanned = not text or len(text.strip()) < 10
    if tipo_noto not in ('inventario', 'verbale_manutenzione', 'verifica_elettrica'):
        tipo_noto = None

    classify_model = cfg_ia['model_email']
    if is_scanned and ext == 'pdf':
        # Il PDF scansionato lo leggono classificazione e analisi: un modello
        # "solo testo" non ne caverebbe nulla, uno non verificato forse.
        capacita, modello = capacita_pdf(cfg_ia, classify_model, cfg_ia['model_import'])
        if capacita == SOLO_TESTO:
            _fallisci_import(import_id, messaggio_pdf_scansionato(modello))
            return
        if capacita == NON_VERIFICATO:
            avviso = avviso_pdf_non_verificato(modello)
            logger.warning('Import %s: %s', import_id, avviso)
            # Non blocca: resta nel record e si vede nell'anteprima. Un
            # fallimento successivo lo sovrascrive col suo motivo.
            execute("UPDATE import_history SET errori_dettaglio=? WHERE id=?",
                    (avviso, import_id))
        doc_type = tipo_noto or classify_document_type_from_pdf(
            filepath, cfg_ia, classify_model, uso=uso)
    else:
        doc_type = tipo_noto or classify_document_type(text, cfg_ia, classify_model, uso=uso)

    if doc_type not in ('inventario', 'verbale_manutenzione', 'verifica_elettrica'):
        _fallisci_import(import_id,
                         f"{prefisso_errore}Tipo documento non riconosciuto dall'AI.")
        return

    execute("UPDATE import_history SET tipo_import=? WHERE id=?",
            (doc_type, import_id))

    if doc_type == 'inventario':
        _run_inventario(import_id, filepath, ext, text, is_scanned,
                        orig_name, safe_name, divisione_id, cfg_ia,
                        user_id, remote_addr, uploads_path,
                        struttura_id=struttura_id, uso=uso)
    elif doc_type == 'verbale_manutenzione':
        _run_verbali(import_id, filepath, ext, text, is_scanned,
                     orig_name, safe_name, divisione_id, cfg_ia,
                     timestamp, user_id, remote_addr, uploads_path,
                     struttura_id=struttura_id, uso=uso)
    else:
        _run_verifiche(import_id, filepath, ext, text, is_scanned,
                       orig_name, safe_name, divisione_id, cfg_ia,
                       timestamp, user_id, remote_addr, uploads_path,
                       struttura_id=struttura_id, uso=uso)


def _registra_uso_import(cfg_ia, uso, import_id, filepath, ext,
                         struttura_id, divisione_id, user_id, origine='import'):
    """Una riga di uso_ia_principale per l'analisi, se l'ha pagata il
    deployment e se almeno una chiamata e' arrivata al provider (un'analisi
    mai partita non costa nulla). Non solleva mai."""
    try:
        if not cfg_ia.get('usa_principale') or uso is None or not uso.chiamate:
            return
        from ai_service import modello_effettivo, pagine_documento
        from models import registra_uso_principale
        registra_uso_principale(
            struttura_id, divisione_id, user_id, import_id, origine,
            cfg_ia.get('provider'), modello_effettivo(cfg_ia, cfg_ia.get('model_import')),
            pagine_documento(filepath, ext), uso)
    except Exception:
        logger.exception('registro uso IA non scritto (import %s)', import_id)


def _analizza_documento(analizza_testo, analizza_pdf, riga_errore, campo_messaggio,
                        import_id, filepath, ext, text, is_scanned, cfg_ia, timestamp,
                        uploads_path, uso):
    """Elementi estratti da verbali o verifiche, pagina per pagina se il PDF
    ne ha piu' d'una.

    Una pagina che fallisce (anche per risposta troncata) diventa una riga
    `_errore` con il motivo leggibile in `campo_messaggio`; un documento intero
    che fallisce solleva, e l'import diventa 'failed'.
    """
    from ai_service import (
        get_pdf_page_count, extract_text_from_pdf_page, split_pdf_pages,
        analizza_testo_o_pdf,
    )
    model = cfg_ia['model_import']

    if ext != 'pdf':
        items, _ = analizza_testo(text, cfg_ia, model, uso=uso)
        for item in items:
            item['_pagina'] = 0
        return items

    try:
        pagine = get_pdf_page_count(filepath)
    except Exception:
        # PDF che pdfplumber non apre (vedi _classifica_e_analizza): non si
        # divide, il modello cloud lo riceve intero.
        pagine = 1
    if pagine <= 1:
        items, _ = analizza_testo_o_pdf(analizza_testo, analizza_pdf, text, filepath,
                                        is_scanned, cfg_ia, model, uso=uso)
        for item in items:
            item['_pagina'] = 1
            item['_page_file'] = os.path.relpath(filepath, uploads_path)
        return items

    all_items = []
    pages_dir = os.path.join(uploads_path, 'import', f'pages_{timestamp}')
    page_paths = split_pdf_pages(filepath, pages_dir)
    for i, page_path in enumerate(page_paths):
        page_file = os.path.relpath(page_path, uploads_path)
        try:
            page_text = extract_text_from_pdf_page(filepath, i)
            page_is_scanned = not page_text or len(page_text.strip()) < 10
            items, _ = analizza_testo_o_pdf(analizza_testo, analizza_pdf, page_text,
                                            page_path, page_is_scanned, cfg_ia, model,
                                            uso=uso)
            for item in items:
                item['_pagina'] = i + 1
                item['_page_file'] = page_file
            all_items.extend(items)
        except Exception as e:
            logger.warning('Import %s, pagina %d non analizzata: %s', import_id, i + 1, e)
            all_items.append({
                **riga_errore, campo_messaggio: f'Errore analisi pagina {i+1}: {e}',
                '_pagina': i + 1, '_page_file': page_file, '_errore': True,
            })
    return all_items


def _run_inventario(import_id, filepath, ext, text, is_scanned,
                    orig_name, safe_name, divisione_id, cfg_ia,
                    user_id, remote_addr, uploads_path, struttura_id=None, uso=None):
    """Analyze inventory document and populate import_preview. Runs in background thread."""
    from ai_service import (
        analyze_inventory_with_ai, analyze_inventory_from_pdf_document,
        find_duplicates, TestoTroppoLungo,
    )
    model = cfg_ia['model_import']

    items = None
    if not (is_scanned and ext == 'pdf'):
        try:
            items, ai_response = analyze_inventory_with_ai(text, cfg_ia, model, uso=uso)
            text_summary = f"[System prompt + extracted text ({len(text)} chars)]"
        except TestoTroppoLungo:
            # Un Excel o un CSV non hanno altra via: l'errore arriva al
            # chiamante. Un PDF si manda intero al modello.
            if ext != 'pdf':
                raise
    if items is None:
        items, ai_response = analyze_inventory_from_pdf_document(
            filepath, cfg_ia, model, uso=uso)
        text_summary = f"[PDF — analisi diretta AI ({len(ai_response)} chars)]"

    if not items:
        _fallisci_import(import_id, 'Nessun apparecchio trovato nel documento.')
        return

    enriched_items = find_duplicates(items, divisione_id, struttura_id=struttura_id)

    execute(
        """UPDATE import_history SET
           tipo_import='inventario', totale_righe=?, ai_prompt=?, ai_response=?
           WHERE id=?""",
        (len(items), text_summary, ai_response, import_id))

    for i, item in enumerate(enriched_items):
        execute(
            """INSERT INTO import_preview
               (import_id, riga_numero, dati_estratti, apparecchio_match_id,
                match_confidence, stato)
               VALUES (?, ?, ?, ?, ?, 'pending')""",
            (import_id, i + 1, json.dumps(item['data']),
             item['match_id'], item['match_confidence'])
        )

    execute("UPDATE import_history SET stato='completed' WHERE id=?", (import_id,))
    # Thread di background: fuori da una richiesta il default automatico non
    # trova nessuna struttura, va passata quella dell'import.
    log_attivita(user_id, 'import_analisi', 'import_history', import_id,
                 f"Inventario: {orig_name} ({len(items)} apparecchi trovati)", remote_addr,
                 struttura_id=struttura_id)


def _salva_anteprima(import_id, tipo_import, prompt_etichetta, all_items):
    execute(
        """UPDATE import_history SET
           tipo_import=?, totale_righe=?, ai_prompt=?, ai_response=?
           WHERE id=?""",
        (tipo_import, len(all_items), prompt_etichetta,
         json.dumps(all_items, ensure_ascii=False), import_id))

    for i, item in enumerate(all_items):
        match_id = item.pop('_match_id', None)
        confidenza = item.pop('_match_confidenza', 1.0 if match_id else 0.0)
        execute(
            """INSERT INTO import_preview
               (import_id, riga_numero, dati_estratti, apparecchio_match_id,
                match_confidence, stato)
               VALUES (?, ?, ?, ?, ?, 'pending')""",
            (import_id, i + 1, json.dumps(item, ensure_ascii=False),
             match_id, confidenza)
        )

    execute("UPDATE import_history SET stato='completed' WHERE id=?", (import_id,))


def _run_verbali(import_id, filepath, ext, text, is_scanned,
                 orig_name, safe_name, divisione_id, cfg_ia,
                 timestamp, user_id, remote_addr, uploads_path, struttura_id=None,
                 uso=None):
    """Analyze maintenance report(s). Runs in background thread."""
    from ai_service import parse_verbale_with_ai, parse_verbale_from_pdf_document

    all_items = _analizza_documento(
        parse_verbale_with_ai, parse_verbale_from_pdf_document,
        {'matricola': '', 'tipo': '', 'data_intervento': ''}, 'descrizione',
        import_id, filepath, ext, text, is_scanned, cfg_ia, timestamp,
        uploads_path, uso)

    if not all_items:
        _fallisci_import(import_id, 'Nessun intervento di manutenzione trovato nel documento.')
        return

    _match_apparecchi(all_items, struttura_id=struttura_id)
    _salva_anteprima(import_id, 'verbale_manutenzione',
                     f"[VERBALE_SYSTEM_PROMPT — {len(all_items)} interventi]", all_items)
    log_attivita(user_id, 'import_analisi', 'import_history', import_id,
                 f"Verbali: {orig_name} ({len(all_items)} interventi trovati)", remote_addr,
                 struttura_id=struttura_id)


def _run_verifiche(import_id, filepath, ext, text, is_scanned,
                   orig_name, safe_name, divisione_id, cfg_ia,
                   timestamp, user_id, remote_addr, uploads_path, struttura_id=None,
                   uso=None):
    """Analyze electrical safety verification(s). Runs in background thread."""
    from ai_service import analyze_verifiche_with_ai, analyze_verifiche_from_pdf_document

    all_items = _analizza_documento(
        analyze_verifiche_with_ai, analyze_verifiche_from_pdf_document,
        {'matricola': '', 'data_verifica': '', 'esito': ''}, 'note',
        import_id, filepath, ext, text, is_scanned, cfg_ia, timestamp,
        uploads_path, uso)

    if not all_items:
        _fallisci_import(import_id, 'Nessuna verifica di sicurezza trovata nel documento.')
        return

    _match_apparecchi(all_items, struttura_id=struttura_id)
    _salva_anteprima(import_id, 'verifica_elettrica',
                     f"[VERIFICA_BATCH_SYSTEM_PROMPT — {len(all_items)} verifiche]", all_items)
    log_attivita(user_id, 'import_analisi', 'import_history', import_id,
                 f"Verifiche: {orig_name} ({len(all_items)} verifiche trovate)", remote_addr,
                 struttura_id=struttura_id)


def _match_apparecchi(items, struttura_id=None):
    """Aggancia gli item agli apparecchi esistenti, o li lascia in scelta manuale.

    Scrive su ogni item `_match_id`, `_match_confidenza` e, quando la matricola
    e' condivisa da piu' apparecchi senza che il documento dica quale,
    `_match_ambiguo` con l'elenco dei candidati.

    Lo schema impone UNIQUE(struttura_id, modello, matricola): la matricola da
    sola non e' una chiave. Fino alla 2.8.0 qui si prendeva una riga qualsiasi
    fra quelle omonime, quindi il verbale poteva finire sull'apparecchio
    sbagliato in modo dipendente dall'ordine di inserimento.

    Senza struttura_id non si cerca: la matricola non è unica fra strutture
    diverse, e fino alla 2.7.1 il fallback senza filtro poteva agganciare le
    righe importate all'apparecchio di un altro tenant. Nessuno scope, nessun
    match: le righe restano da abbinare a mano.
    """
    matricole = list({(item.get('matricola') or '').strip() for item in items} - {''})
    per_matricola = {}
    if matricole and struttura_id:
        placeholders = ','.join('?' * len(matricole))
        rows = query_all(
            f"SELECT id, matricola, marca, modello FROM apparecchi "
            f"WHERE LOWER(matricola) IN ({placeholders}) AND stato != 'dismesso' AND struttura_id = ?",
            [m.lower() for m in matricole] + [struttura_id])
        for r in rows:
            per_matricola.setdefault((r['matricola'] or '').lower(), []).append(r)
    for item in items:
        matricola = (item.get('matricola') or '').strip().lower()
        candidati = per_matricola.get(matricola, [])
        riga, motivo = scegli_apparecchio(candidati,
                                          modello=item.get('modello'),
                                          marca=item.get('marca'))
        item['_match_id'] = riga['id'] if riga else None
        item['_match_confidenza'] = 1.0 if motivo == 'matricola' else (0.8 if riga else 0.0)
        item.pop('_match_ambiguo', None)
        if motivo == 'ambiguo':
            item['_match_ambiguo'] = [
                {'id': c['id'], 'marca': c['marca'], 'modello': c['modello']}
                for c in candidati
            ]


def riabbina_anteprima(import_id, struttura_id):
    """Rifa l'abbinamento delle righe `pending` di un'anteprima.

    Serve quando gli apparecchi sono arrivati dopo l'analisi (un inventario
    importato nel frattempo). Aggiorna `apparecchio_match_id`, `match_confidence`
    e `dati_estratti` (`_match_ambiguo`). Restituisce le righe senza `_errore`
    ancora non abbinate.
    """
    righe = query_all(
        "SELECT id, dati_estratti FROM import_preview "
        "WHERE import_id=? AND stato='pending' ORDER BY riga_numero", (import_id,))
    dati = [json.loads(r['dati_estratti'] or '{}') for r in righe]
    da_abbinare = [d for d in dati if not d.get('_errore')]
    _match_apparecchi(da_abbinare, struttura_id=struttura_id)
    non_abbinate = 0
    for r, d in zip(righe, dati):
        if d.get('_errore'):
            continue
        match_id = d.pop('_match_id', None)
        confidenza = d.pop('_match_confidenza', 1.0 if match_id else 0.0)
        execute("UPDATE import_preview SET apparecchio_match_id=?, match_confidence=?, "
                "dati_estratti=? WHERE id=?",
                (match_id, confidenza, json.dumps(d, ensure_ascii=False), r['id']))
        if not match_id:
            non_abbinate += 1
    return non_abbinate


# ---------------------------------------------------------------------------
# Preview & Execute (unified for all types)
# ---------------------------------------------------------------------------

@import_bp.route('/import/<int:id>/preview')
@login_required
def preview(id):
    """Preview page: show extracted items with match info. Adapts to tipo_import."""
    import_rec = get_import_in_scope(id)
    if not import_rec:
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))

    rows = query_all(
        """SELECT ip.*, a.marca as match_marca, a.modello as match_modello,
                  a.matricola as match_matricola
           FROM import_preview ip
           LEFT JOIN apparecchi a ON ip.apparecchio_match_id = a.id
           WHERE ip.import_id = ?
           ORDER BY ip.riga_numero""",
        (id,)
    )

    for row in rows:
        try:
            row['parsed_data'] = json.loads(row['dati_estratti'])
        except (json.JSONDecodeError, TypeError):
            row['parsed_data'] = {}

    nuovi = sum(1 for r in rows if not r['apparecchio_match_id'])
    trovati = sum(1 for r in rows if r['apparecchio_match_id'])

    # For verbali/verifiche: provide apparecchi list for manual selection
    apparecchi_list = []
    divisioni_list = []
    tipo = import_rec['tipo_import']
    if tipo in ('verbale_manutenzione', 'verifica_elettrica'):
        div = getattr(g, 'divisione_attiva', None)
        if div and div.get('id') != 'tutte':
            apparecchi_list = query_all(
                """SELECT a.id, a.matricola, a.marca, a.modello, d.nome as divisione_nome
                   FROM apparecchi a
                   LEFT JOIN divisioni d ON a.divisione_id = d.id
                   WHERE a.stato != 'dismesso' AND a.divisione_id = ?
                   ORDER BY a.matricola""",
                [div['id']]
            )
        elif getattr(g, 'user', {}).get('ruolo') in ('admin', 'tecnico', 'superadmin')                 and getattr(g, 'struttura_id', None):
            apparecchi_list = query_all(
                """SELECT a.id, a.matricola, a.marca, a.modello, d.nome as divisione_nome
                   FROM apparecchi a
                   LEFT JOIN divisioni d ON a.divisione_id = d.id
                   WHERE a.stato != 'dismesso' AND a.struttura_id = ?
                   ORDER BY a.matricola""",
                (g.struttura_id,)
            )
        else:
            ids = [d['id'] for d in getattr(g, 'divisioni', [])]
            if ids:
                ph = ','.join('?' * len(ids))
                apparecchi_list = query_all(
                    f"""SELECT a.id, a.matricola, a.marca, a.modello, d.nome as divisione_nome
                       FROM apparecchi a
                       LEFT JOIN divisioni d ON a.divisione_id = d.id
                       WHERE a.stato != 'dismesso' AND a.divisione_id IN ({ph})
                       ORDER BY a.matricola""",
                    ids
                )

        # Divisioni accessibili per il form "crea nuovo apparecchio"
        if tipo == 'verifica_elettrica':
            struttura_id = getattr(g, 'struttura_id', None) or g.user.get('struttura_id')
            if not struttura_id and import_rec.get('divisione_id'):
                div_row = query_one(
                    "SELECT struttura_id FROM divisioni WHERE id=?",
                    (import_rec['divisione_id'],)
                )
                if div_row:
                    struttura_id = div_row['struttura_id']
            if struttura_id:
                divisioni_list = query_all(
                    "SELECT id, nome, colore FROM divisioni WHERE attiva=1 AND struttura_id=? ORDER BY nome",
                    (struttura_id,)
                )

    tipo_label = DOC_TYPE_LABELS.get(tipo, tipo)

    # Divisione attiva corrente (per preselezionare nel form "crea nuovo")
    divisione_attiva_id = None
    div_attiva = getattr(g, 'divisione_attiva', None)
    if div_attiva and div_attiva.get('id') != 'tutte':
        divisione_attiva_id = div_attiva.get('id')

    riconoscimento_motivo = None
    ric = None
    if import_rec.get('email_from') and import_rec.get('riconoscimento'):
        ric = Riconoscimento.da_json(import_rec['riconoscimento'])
        riconoscimento_motivo = ric.motivo

    return render_template('import/preview.html',
                           assenti=_assenti(import_rec),
                           riconoscimento_motivo=riconoscimento_motivo,
                           **_riquadri_email(import_rec, ric),
                           import_rec=import_rec, rows=rows,
                           nuovi=nuovi, trovati=trovati,
                           tipo_label=tipo_label,
                           apparecchi_list=apparecchi_list,
                           divisioni_list=divisioni_list,
                           divisione_attiva_id=divisione_attiva_id)


def _assenti(import_rec):
    """Apparecchi della divisione non presenti in un inventario analizzato (3.0.3).

    None per gli altri tipi, per un import senza divisione o non ancora
    analizzato (senza righe risulterebbe assente l'intera divisione) e per un
    import annullato. Si calcola sulla situazione attuale della divisione: per
    un import confermato da tempo il template lo dice.
    """
    if (import_rec['tipo_import'] != 'inventario' or not import_rec.get('divisione_id')
            or import_rec['stato'] != 'completed' or import_rec.get('annullato_il')):
        return None
    return inventario_assenti.calcola(get_db(), import_rec['divisione_id'],
                                      [import_rec['id']])


def _riquadri_email(import_rec, ric):
    """I dati dei riquadri dell'anteprima per gli import arrivati dalla posta.

    - da assegnare: import senza struttura, solo per il superadmin;
    - divisione da scegliere: inventario con struttura e senza divisione;
    - fermo prima dell'analisi: vedi import_email.fermo_prima_dell_analisi.
    """
    import import_email

    ruolo = g.user['ruolo']
    gestisce = ruolo in ('admin', 'tecnico', 'superadmin')
    email = bool(import_rec.get('email_from'))
    sid = import_rec['struttura_id']
    dati = {'da_assegnare': None, 'divisioni_da_scegliere': [], 'fermo': False}

    if email and sid is None and ruolo == 'superadmin':
        strutture = query_all("SELECT id, nome FROM strutture WHERE attiva = 1 ORDER BY nome")
        divisioni = query_all("SELECT id, nome, struttura_id FROM divisioni "
                              "WHERE attiva = 1 ORDER BY nome")
        for s in strutture:
            s['divisioni'] = [d for d in divisioni if d['struttura_id'] == s['id']]
        proposta = None
        if ric and ric.struttura_id:
            proposta = next((s for s in strutture if s['id'] == ric.struttura_id), None)
        dati['da_assegnare'] = {
            'strutture': strutture, 'proposta': proposta,
            'motivo': ric.motivo if ric else None,
            'dati_letti': ric.dati_letti if ric else {},
            'crea': proposta is None,
        }
        return dati

    if sid is None or not gestisce:
        return dati
    if _divisione_da_scegliere(import_rec):
        dati['divisioni_da_scegliere'] = query_all(
            "SELECT id, nome FROM divisioni WHERE attiva = 1 AND struttura_id = ? ORDER BY nome",
            (sid,))
    dati['fermo'] = import_email.fermo_prima_dell_analisi(import_rec)
    return dati


def _divisione_da_scegliere(rec):
    """Inventario email con struttura, senza divisione, non ancora confermato."""
    return (bool(rec.get('email_from')) and rec['tipo_import'] == 'inventario'
            and rec['struttura_id'] is not None and rec['divisione_id'] is None
            and not rec['completed_at'] and rec['stato'] in ('pending', 'completed')
            and not rec.get('annullato_il'))


def _form_int(nome):
    try:
        return int(request.form.get(nome, ''))
    except (TypeError, ValueError):
        return None


def _dopo_avvio(id, avviato):
    """Redirect dopo un tentativo di avvio: attesa, oppure anteprima con il motivo."""
    if avviato:
        return redirect(url_for('import.attendi', id=id))
    rec = query_one("SELECT errori_dettaglio FROM import_history WHERE id = ?", (id,))
    flash((rec or {}).get('errori_dettaglio') or 'Analisi non avviata.', 'warning')
    return redirect(url_for('import.preview', id=id))


@import_bp.route('/import/<int:id>/assegna-struttura', methods=['POST'])
@superadmin_required
def assegna_struttura(id):
    """Il superadmin assegna una struttura esistente a un import email senza struttura."""
    import import_email

    rec = query_one("SELECT id FROM import_history WHERE id = ? AND struttura_id IS NULL",
                    (id,))
    if not rec:
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))
    struttura_id = _form_int('struttura_id')
    divisione_id = _form_int('divisione_id')  # vuota: da scegliere dopo
    if struttura_id is None or (request.form.get('divisione_id') and divisione_id is None):
        flash('Struttura o divisione non valida.', 'danger')
        return redirect(url_for('import.preview', id=id))
    try:
        import_email.assegna_struttura(id, struttura_id, divisione_id, g.user['id'])
    except import_email.AssegnazioneRifiutata as e:
        flash(str(e), 'danger')
        return redirect(url_for('import.preview', id=id))
    return _dopo_avvio(id, import_email.avvia_analisi_email(
        current_app._get_current_object(), id))


@import_bp.route('/import/<int:id>/divisione', methods=['POST'])
@login_required
def scegli_divisione(id):
    """Divisione di un import email arrivato senza divisione."""
    from models import divisione_accessibile

    rec = get_import_in_scope(id)
    if not rec or not _ruolo_vede_ogni_divisione():
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))
    if not _divisione_da_scegliere(rec):
        flash('La divisione di questo import non si può scegliere.', 'warning')
        return redirect(url_for('import.preview', id=id))
    div = divisione_accessibile(_form_int('divisione_id'))
    if not div or div['struttura_id'] != rec['struttura_id'] or not div['attiva']:
        flash('Divisione non valida per la struttura di questo import.', 'danger')
        return redirect(url_for('import.preview', id=id))
    import import_email
    # Le note "divisione mancante" non valgono piu': la divisione c'e'.
    cur = execute("UPDATE import_history SET divisione_id = ?, errori_dettaglio = CASE "
                  "WHEN errori_dettaglio IN (?, ?) THEN ? ELSE errori_dettaglio END "
                  "WHERE id = ? AND divisione_id IS NULL",
                  (div['id'], import_email.NOTA_ATTESA_DIVISIONE,
                   import_email.MESSAGGIO_SCEGLI_DIVISIONE,
                   import_email.MESSAGGIO_DIVISIONE_SCELTA, id))
    if cur.rowcount:
        log_attivita(g.user['id'], 'import_assegnato', 'import_history', id,
                     f"{rec['filename']}: divisione {div['nome']}",
                     request.remote_addr, struttura_id=rec['struttura_id'])
        flash(f"Divisione impostata: {div['nome']}.", 'success')
    return redirect(url_for('import.preview', id=id))


@import_bp.route('/import/<int:id>/avvia-analisi', methods=['POST'])
@login_required
def avvia_analisi(id):
    """Riavvia l'analisi di un import email fermo prima dell'analisi."""
    import import_email

    rec = get_import_in_scope(id)
    if not rec or not _ruolo_vede_ogni_divisione():
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))
    return _dopo_avvio(id, import_email.avvia_analisi_email(
        current_app._get_current_object(), id))


def _esecutore_da_richiesta():
    """Chi esegue, ricavato dalla richiesta in corso."""
    return Esecutore(
        utente_id=g.user['id'],
        ruolo=g.user['ruolo'],
        struttura_id=getattr(g, 'struttura_id', None),
        divisioni_ids=tuple(d['id'] for d in getattr(g, 'divisioni', [])),
        ip=request.remote_addr,
    )


def _scelte_da_form(form, righe_ids):
    """Le scelte manuali dell'anteprima, lette dai campi di oggi del form.

    Un `apparecchio_id_<id>` presente ma non numerico diventa 0: la riga
    resta senza apparecchio invece di ricadere sul match automatico.
    """
    scelte = Scelte()
    for row_id in righe_ids:
        scelto = form.get(f'apparecchio_id_{row_id}')
        if scelto:
            try:
                scelte.apparecchio[row_id] = int(scelto)
            except (ValueError, TypeError):
                scelte.apparecchio[row_id] = 0
        if form.get(f'crea_nuovo_{row_id}') == '1':
            scelte.crea_nuovo[row_id] = {
                'marca': form.get(f'nuovo_marca_{row_id}', '').strip(),
                'modello': form.get(f'nuovo_modello_{row_id}', '').strip(),
                'matricola': form.get(f'nuovo_matricola_{row_id}', '').strip(),
                'descrizione': form.get(f'nuovo_descrizione_{row_id}', '').strip(),
                'divisione_id': form.get(f'nuovo_divisione_id_{row_id}', type=int),
            }
    return scelte


@import_bp.route('/import/<int:id>/esegui', methods=['POST'])
@login_required
def esegui(id):
    """Execute import for selected rows. Branches by tipo_import."""
    import_rec = get_import_in_scope(id)
    if not import_rec:
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))

    selected_ids = request.form.getlist('selected')
    if not selected_ids:
        flash('Nessuna riga selezionata.', 'warning')
        return redirect(url_for('import.preview', id=id))

    tipo = import_rec['tipo_import']
    righe_ids = [int(r) for r in selected_ids if str(r).strip().isdigit()]
    esecutore = _esecutore_da_richiesta()
    if esecutore.struttura_id is None and esecutore.ruolo == 'superadmin':
        # Il superadmin senza impersonazione vede ogni import
        # (get_import_in_scope): esegue nella struttura dell'import stesso.
        esecutore = dataclasses.replace(esecutore, struttura_id=import_rec['struttura_id'])
    try:
        esito = esegui_import(import_rec, righe_ids, esecutore,
                              _scelte_da_form(request.form, righe_ids),
                              uploads_path=current_app.config['UPLOADS_PATH'])
    except ImportNonEseguibile as e:
        flash(str(e), 'warning')
        return redirect(url_for('import.preview', id=id))
    except ValueError:
        flash(f'Tipo import non riconosciuto: {tipo}', 'danger')
        return redirect(url_for('import.preview', id=id))

    chiudi_import(import_rec, esito, esecutore)

    flash(f'Import completato: {esito.importate} importati, {esito.errori} errori.', 'success')

    if tipo == 'inventario':
        rec = query_one("SELECT * FROM import_history WHERE id = ?", (id,))
        assenti = _assenti(rec) if rec else None
        if assenti is not None and not assenti.vuota:
            flash("Alcuni apparecchi della divisione non risultano nell'inventario: "
                  "controlla l'elenco.", 'warning')
            return redirect(url_for('import.preview', id=id, _anchor='assenti'))
        return redirect(url_for('apparecchi.lista'))
    elif tipo == 'verbale_manutenzione':
        return redirect(url_for('manutenzioni.lista'))
    else:
        return redirect(url_for('verifiche.lista'))


@import_bp.route('/import/storico')
@login_required
def storico():
    """Import history. Filtrato per struttura dell'utente."""
    clausola, parametri = _scope_import()
    imports = query_all(
        f"""SELECT ih.*, d.nome as divisione_nome, u.nome || ' ' || u.cognome as utente_nome
            FROM import_history ih
            LEFT JOIN divisioni d ON ih.divisione_id = d.id
            LEFT JOIN utenti u ON ih.imported_by = u.id
            WHERE 1=1 {clausola}
            ORDER BY ih.created_at DESC
            LIMIT 50""",
        parametri
    )
    adesso = _adesso_utc()
    puo_annullare = g.user['ruolo'] in _RUOLI_ANNULLA
    annullabili = {
        imp['id'] for imp in imports
        if puo_annullare and imp.get('conferma_automatica') and not imp.get('annullato_il')
        and annulla_import.entro_finestra(imp.get('completed_at'), adesso)
    }
    return render_template('import/storico.html', imports=imports, annullabili=annullabili)


# ============================================================================
# ANNULLAMENTO di un import confermato automaticamente
# ============================================================================

_RUOLI_ANNULLA = ('superadmin', 'admin')


def _adesso_utc():
    """Ora UTC senza fuso, confrontabile con datetime('now') di SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _import_annullabile_in_scope(import_id):
    """Il record, se e' nel perimetro di chi chiede e il ruolo puo' annullare."""
    if g.user['ruolo'] not in _RUOLI_ANNULLA:
        return None
    return get_import_in_scope(import_id)



@import_bp.route('/import/<int:id>/annulla')
@login_required
def annulla_conferma(id):
    """Pagina di conferma: cosa verrebbe cancellato e cosa lo impedisce."""
    import_rec = _import_annullabile_in_scope(id)
    if not import_rec:
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))
    valutazione = annulla_import.valuta(get_db(), id, _adesso_utc())
    return render_template('import/annulla.html', import_rec=import_rec,
                           v=valutazione, tipo_label=DOC_TYPE_LABELS.get(
                               import_rec['tipo_import'], import_rec['tipo_import']),
                           finestra_giorni=annulla_import.FINESTRA_GIORNI)


@import_bp.route('/import/<int:id>/annulla', methods=['POST'])
@login_required
def annulla_esegui(id):
    """Cancella le righe inserite da un import automatico (eccezione al soft delete)."""
    import_rec = _import_annullabile_in_scope(id)
    if not import_rec:
        flash('Import non trovato.', 'danger')
        return redirect(url_for('import.upload'))
    try:
        with transazione():
            valutazione, file = annulla_import.annulla(get_db(), id, _adesso_utc())
            log_attivita(g.user['id'], 'import_annullato', 'import_history', id,
                         f"{len(valutazione.apparecchi)} apparecchi, "
                         f"{len(valutazione.verifiche)} verifiche cancellati",
                         request.remote_addr, struttura_id=import_rec['struttura_id'])
    except annulla_import.AnnullamentoRifiutato as e:
        for motivo in e.motivi:
            flash(motivo, 'warning')
        return redirect(url_for('import.annulla_conferma', id=id))
    rimuovi_allegati_orfani(file)
    flash(f"Import annullato: {len(valutazione.apparecchi)} apparecchi, "
          f"{len(valutazione.verifiche)} verifiche, "
          f"{len(valutazione.manutenzioni)} manutenzioni cancellati.", 'success')
    return redirect(url_for('import.storico'))


# ============================================================================
# EMAIL QUEUE (verbali received via IMAP)
# ============================================================================

@import_bp.route('/import/email')
@login_required
def email_queue():
    """Email verbale queue: pending items for manual review. Filtrato per struttura."""
    clausola, parametri = _scope_import()
    pending = query_all(
        f"""SELECT ih.*, d.nome as divisione_nome
            FROM import_history ih
            LEFT JOIN divisioni d ON ih.divisione_id = d.id
            WHERE ih.tipo_import = 'verbale_email' AND ih.stato = 'pending'
                  {clausola}
            ORDER BY ih.created_at DESC""",
        parametri
    )

    for item in pending:
        righe = _righe_email(item)
        pendenti = [r for r in righe if r['stato'] == 'pending']
        prima = (pendenti or righe)[0]['dati']
        item['matricola_estratta'] = prima.get('matricola', '')
        item['tipo_estratto'] = prima.get('tipo', '')
        item['righe_totali'] = len(righe)
        item['righe_pendenti'] = len(pendenti)

    counts = query_one(
        f"""SELECT COUNT(*) as total,
                   SUM(CASE WHEN ih.stato = 'completed' THEN 1 ELSE 0 END) as completed,
                   SUM(CASE WHEN ih.stato = 'failed' THEN 1 ELSE 0 END) as failed
            FROM import_history ih
            WHERE ih.tipo_import = 'verbale_email' {clausola}""",
        parametri
    )
    completed_count = counts['completed'] or 0
    failed_count = counts['failed'] or 0
    total_count = counts['total'] or 0

    recent_completed = query_all(
        f"""SELECT ih.*, d.nome as divisione_nome
            FROM import_history ih
            LEFT JOIN divisioni d ON ih.divisione_id = d.id
            WHERE ih.tipo_import = 'verbale_email' AND ih.stato = 'completed'
                  {clausola}
            ORDER BY ih.created_at DESC LIMIT 10""",
        parametri
    )

    return render_template('import/email_queue.html',
                           pending=pending,
                           completed_count=completed_count,
                           failed_count=failed_count,
                           total_count=total_count,
                           recent_completed=recent_completed)


@import_bp.route('/import/email/<int:id>')
@login_required
def email_dettaglio(id):
    """Detail view for a pending email verbale. Filtrato per struttura."""
    record = get_import_in_scope(id)
    if not record:
        flash('Record non trovato.', 'danger')
        return redirect(url_for('import.email_queue'))

    righe = _righe_email(record)

    struttura_id = getattr(g, 'struttura_id', None)

    # L'elenco proposto e il match sulla matricola passano dallo scope di chi
    # guarda: fino alla 2.8.0 mostravano tutti gli apparecchi della struttura,
    # reparti non assegnati compresi. Il superadmin che non impersona nessuno
    # resta l'unico caso senza filtro.
    if struttura_id:
        clausola_div, parametri_div = filtro_divisione('a')
    elif g.user['ruolo'] == 'superadmin':
        clausola_div, parametri_div = '', []
    else:
        clausola_div, parametri_div = 'AND 1=0', []

    # Una matricola puo' appartenere a piu' modelli (UNIQUE e' su
    # struttura+modello+matricola): si prendono tutti i candidati e si decide
    # solo se il verbale dice abbastanza. Altrimenti nessun preselezionato e
    # l'operatore sceglie dall'elenco.
    for riga in righe:
        riga['apparecchio'] = None
        riga['candidati_ambigui'] = []
        if riga['stato'] != 'pending':
            continue
        matricola = (riga['dati'].get('matricola') or '').strip()
        if not matricola:
            continue
        candidati = query_all(
            f"""SELECT a.*, d.nome as divisione_nome
                FROM apparecchi a
                LEFT JOIN divisioni d ON a.divisione_id = d.id
                WHERE a.matricola = ? AND a.stato != 'dismesso' {clausola_div}""",
            [matricola] + parametri_div
        )
        riga['apparecchio'], motivo = scegli_apparecchio(
            candidati,
            modello=riga['dati'].get('modello'),
            marca=riga['dati'].get('marca'))
        if motivo == 'ambiguo':
            riga['candidati_ambigui'] = candidati

    apparecchi_list = query_all(
        f"""SELECT a.id, a.matricola, a.marca, a.modello, d.nome as divisione_nome
            FROM apparecchi a
            LEFT JOIN divisioni d ON a.divisione_id = d.id
            WHERE a.stato != 'dismesso' {clausola_div}
            ORDER BY a.matricola""",
        parametri_div
    )

    return render_template('import/email_dettaglio.html',
                           record=record,
                           righe_pendenti=[r for r in righe if r['stato'] == 'pending'],
                           righe_chiuse=[r for r in righe if r['stato'] != 'pending'],
                           apparecchi_list=apparecchi_list)


@import_bp.route('/import/email/<int:id>/conferma', methods=['POST'])
@login_required
def email_conferma(id):
    """Confirm and import a pending email verbale."""
    record = get_import_in_scope(id)
    if not record:
        flash('Record non trovato.', 'danger')
        return redirect(url_for('import.email_queue'))

    # La riga da confermare: un verbale puo' contenere piu' interventi e ognuno
    # si conferma per conto suo. I record storici non hanno righe e arrivano qui
    # senza preview_id.
    riga = None
    preview_id = request.form.get('preview_id')
    if preview_id:
        try:
            preview_id = int(preview_id)
        except (ValueError, TypeError):
            flash('Riga non valida.', 'danger')
            return redirect(url_for('import.email_dettaglio', id=id))
        riga = query_one(
            "SELECT * FROM import_preview WHERE id = ? AND import_id = ?",
            (preview_id, id)
        )
        if not riga:
            flash('Riga non trovata.', 'danger')
            return redirect(url_for('import.email_dettaglio', id=id))
        if riga['stato'] != 'pending':
            flash('Riga gia\' lavorata.', 'warning')
            return redirect(url_for('import.email_dettaglio', id=id))

    apparecchio_id = request.form.get('apparecchio_id')
    if not apparecchio_id:
        flash('Seleziona un apparecchio.', 'warning')
        return redirect(url_for('import.email_dettaglio', id=id))

    # L'apparecchio arriva dal form: struttura *e* divisione. Il controllo
    # precedente si fermava alla struttura, e senza struttura attiva non
    # controllava nulla.
    try:
        apparecchio_id = int(apparecchio_id)
    except (ValueError, TypeError):
        flash('Apparecchio non valido.', 'danger')
        return redirect(url_for('import.email_dettaglio', id=id))
    if not apparecchio_accessibile(apparecchio_id):
        flash('Apparecchio non trovato o non accessibile.', 'danger')
        return redirect(url_for('import.email_queue'))

    # FIX 7: validazione tipo manutenzione
    TIPI_VALIDI = ('preventiva', 'correttiva', 'verifica', 'calibrazione')
    tipo = request.form.get('tipo', 'preventiva')
    if tipo not in TIPI_VALIDI:
        tipo = 'preventiva'

    # FIX 8: gestione sicura periodicita_giorni e costo
    periodicita_raw = request.form.get('periodicita_giorni')
    try:
        periodicita = int(float(periodicita_raw)) if periodicita_raw else None
    except (ValueError, TypeError):
        periodicita = None

    costo_raw = request.form.get('costo')
    try:
        costo = float(costo_raw) if costo_raw else None
    except (ValueError, TypeError):
        costo = None

    try:
        execute(
            """INSERT INTO manutenzioni
               (apparecchio_id, tipo, data_intervento, prossima_scadenza,
                periodicita_giorni, tecnico_ditta, descrizione, esito, costo, created_by,
                import_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                apparecchio_id,
                tipo,
                request.form.get('data_intervento'),
                request.form.get('prossima_scadenza') or None,
                periodicita,
                request.form.get('tecnico_ditta') or None,
                request.form.get('descrizione') or None,
                request.form.get('esito') or None,
                costo,
                g.user['id'],
                id
            )
        )

        if riga:
            execute(
                """UPDATE import_preview
                   SET stato = 'imported', apparecchio_match_id = ?,
                       note_revisione = 'Confermata manualmente'
                   WHERE id = ?""",
                (apparecchio_id, preview_id)
            )
        pendenti = _aggiorna_stato_import(id)

        dettaglio = f"Confermato verbale email: {record.get('filename', '')}"
        if riga:
            dettaglio += f" (riga {riga['riga_numero']})"
        log_attivita(g.user['id'], 'import_email_conferma', 'import_history', id,
                     dettaglio, request.remote_addr,
                     struttura_id=record.get('struttura_id'))

        if pendenti:
            flash(f'Manutenzione importata. Restano {pendenti} righe da rivedere.', 'success')
            return redirect(url_for('import.email_dettaglio', id=id))
        flash('Manutenzione importata con successo dal verbale email.', 'success')
        return redirect(url_for('import.email_queue'))

    except Exception as e:
        flash(f'Errore durante l\'importazione: {str(e)}', 'danger')
        return redirect(url_for('import.email_dettaglio', id=id))


@import_bp.route('/import/email/<int:id>/scarta', methods=['POST'])
@login_required
def email_scarta(id):
    """Discard a pending email verbale."""
    record = get_import_in_scope(id)
    if not record:
        flash('Record non trovato.', 'danger')
        return redirect(url_for('import.email_queue'))

    preview_id = request.form.get('preview_id')
    if preview_id:
        # Si scarta la singola riga: le altre restano in coda.
        try:
            preview_id = int(preview_id)
        except (ValueError, TypeError):
            flash('Riga non valida.', 'danger')
            return redirect(url_for('import.email_dettaglio', id=id))
        riga = query_one(
            "SELECT * FROM import_preview WHERE id = ? AND import_id = ?",
            (preview_id, id)
        )
        if not riga or riga['stato'] != 'pending':
            flash('Riga non trovata o gia\' lavorata.', 'warning')
            return redirect(url_for('import.email_dettaglio', id=id))
        execute(
            """UPDATE import_preview SET stato = 'rejected',
                      note_revisione = 'Scartata manualmente' WHERE id = ?""",
            (preview_id,)
        )
        pendenti = _aggiorna_stato_import(id)
        log_attivita(g.user['id'], 'import_email_scarta', 'import_history', id,
                     f"Scartata riga {riga['riga_numero']} del verbale email: "
                     f"{record.get('filename', '')}", request.remote_addr,
                     struttura_id=record.get('struttura_id'))
        flash('Riga scartata.', 'info')
        if pendenti:
            return redirect(url_for('import.email_dettaglio', id=id))
        return redirect(url_for('import.email_queue'))

    execute(
        "UPDATE import_preview SET stato = 'rejected', "
        "note_revisione = 'Scartata manualmente' WHERE import_id = ? AND stato = 'pending'",
        (id,)
    )
    execute(
        "UPDATE import_history SET stato = 'failed', errori_dettaglio = 'Scartato manualmente' WHERE id = ?",
        (id,)
    )

    log_attivita(g.user['id'], 'import_email_scarta', 'import_history', id,
                 f"Scartato verbale email: {record.get('filename', '')}", request.remote_addr,
                 struttura_id=record.get('struttura_id'))

    flash('Verbale email scartato.', 'info')
    return redirect(url_for('import.email_queue'))
