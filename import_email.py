"""
MedInventory - Import automatico di un allegato arrivato per email (3.0.0).

Un allegato fa un percorso solo: riconoscimento (struttura, divisione, tipo)
con l'IA di sistema, poi, se la struttura e' certa, analisi con l'IA della
struttura e, a seconda delle anomalie, conferma automatica, attesa
dell'inventario o anteprima. Una struttura incerta non arriva mai all'analisi:
il file resta "da assegnare" al superadmin.

Qui non parte nessuna mail: chi chiama raccoglie le `VoceFile` e compone i
riepiloghi. Richiede un contesto applicativo (database, configurazione).
"""

import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import current_app
from werkzeug.utils import secure_filename

import ai_service
import coda_import
import email_monitor
from conferma_automatica import anomalie_bloccanti, conferma, solo_matricole_mancanti
from import_esecuzione import Esecutore, ImportNonEseguibile
from models import (execute, nome_file_unico, query_all, query_one,
                    registra_uso_principale, upload_subdir)
from riconoscimento_struttura import (Mittente, Riconoscimento, StrutturaCandidata,
                                      interpreta_risposta, riconosci)
from riepilogo_import_email import VoceFile

logger = logging.getLogger('medinventory.import_email')

MAX_ALLEGATI = 10
MAX_BYTE_ALLEGATO = 32 * 1024 * 1024
ATTESA_INVENTARIO = timedelta(hours=24)
CARTELLA_SENZA_STRUTTURA = 'email_senza_struttura'

# Sotto questa soglia di caratteri la prima pagina di un PDF e' un'immagine:
# stessa soglia di email_monitor per i PDF scansionati.
_MIN_TESTO_PDF = 20

_NOTA_DA_ASSEGNARE = 'struttura da assegnare'
_NOTA_VERBALE_IN_CODA = 'In attesa di revisione manuale'


@dataclass
class AllegatoEmail:
    filename: str
    dati: bytes
    ext: str
    hash_sha256: str


@dataclass
class ContestoMessaggio:
    mittente: Mittente
    perimetro: list[StrutturaCandidata]
    oggetto: str
    indirizzo: str
    app_config: dict
    cfg_sistema: dict
    struttura_fissa: int | None
    uploads_path: str
    db_path: str


@dataclass
class FileRiconosciuto:
    allegato: AllegatoEmail
    percorso_tmp: str
    riconoscimento: Riconoscimento
    uso: ai_service.UsoIA
    scansionato: bool


class CodaPiena(Exception):
    """Nessuno slot di analisi libero: il file va ripreso al giro successivo."""


# ---------------------------------------------------------------------------
# Riconoscimento
# ---------------------------------------------------------------------------

def _senza_chiamata(ctx, motivo):
    """Riconoscimento senza interpellare il modello.

    Con la struttura fissa (installazione a struttura unica) la struttura resta
    certa e la divisione si decide con la sola regola della divisione unica.
    """
    if ctx.struttura_fissa is None:
        return Riconoscimento.basso(motivo)
    ric = interpreta_risposta('{}', ctx.perimetro, ctx.struttura_fissa)
    ric.motivo = motivo
    return ric


def riconosci_file(allegato: AllegatoEmail, ctx: ContestoMessaggio) -> FileRiconosciuto:
    """Salva l'allegato in una cartella temporanea e ne riconosce la destinazione.

    Una sola chiamata con la configurazione di sistema. La cartella temporanea
    la cancella `importa_file`.
    """
    cartella = tempfile.mkdtemp(prefix='custode_email_')
    try:
        percorso = os.path.join(cartella, nome_file_unico(allegato.filename))
        with open(percorso, 'wb') as f:
            f.write(allegato.dati)
        uso = ai_service.UsoIA()

        try:
            intestazione = ai_service.intestazione_documento(percorso, allegato.ext)
        except Exception as e:
            logger.warning("Intestazione di %s non leggibile: %s",
                           allegato.filename, type(e).__name__)
            intestazione = ''

        scansionato = (allegato.ext == 'pdf'
                       and len(intestazione.strip()) < _MIN_TESTO_PDF)
        pdf_path = None
        if scansionato:
            capacita, _ = ai_service.capacita_pdf(ctx.cfg_sistema,
                                                  ctx.cfg_sistema['model_email'])
            if capacita == ai_service.SOLO_TESTO:
                ric = _senza_chiamata(
                    ctx, 'PDF scansionato: il modello di sistema non legge i PDF')
                return FileRiconosciuto(allegato, percorso, ric, uso, True)
            try:
                pdf_path = ai_service.prima_pagina_pdf(
                    percorso, os.path.join(cartella, 'prima_pagina'))
            except Exception:
                # PDF che pypdf non apre: il modello lo riceve intero.
                pdf_path = percorso

        def chiama(sistema, testo):
            return ai_service.riconosci_documento(ctx.cfg_sistema, sistema, testo,
                                                  uso=uso, pdf_path=pdf_path)

        ric = riconosci(allegato.filename, ctx.oggetto, intestazione, ctx.perimetro,
                        chiama, struttura_fissa=ctx.struttura_fissa)
        return FileRiconosciuto(allegato, percorso, ric, uso, scansionato)
    except Exception:
        shutil.rmtree(cartella, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------
# Supporto
# ---------------------------------------------------------------------------

def _nuovo_record(fr, ctx, filepath, struttura_id, divisione_id, stato, errori=None):
    """Il record import_history di un allegato email.

    `tipo_import` provvisorio: il tipo riconosciuto, o 'inventario' come
    l'import manuale; l'analisi lo riscrive.
    """
    a, ric = fr.allegato, fr.riconoscimento
    return execute(
        """INSERT INTO import_history
           (tipo_import, filename, filepath, tipo_documento, divisione_id, struttura_id,
            email_from, email_subject, stato, errori_dettaglio, imported_by,
            hash_sha256, riconoscimento)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (ric.tipo or 'inventario', a.filename, filepath, a.ext, divisione_id,
         struttura_id, ctx.indirizzo, ctx.oggetto, stato, errori, ctx.mittente.id,
         a.hash_sha256, ric.in_json())
    ).lastrowid


def _copia_in(fr, ctx, sottocartella, struttura_id):
    """Copia il file temporaneo sotto uploads; restituisce (assoluto, relativo, nome)."""
    cartella, prefisso = upload_subdir(
        sottocartella, struttura_id, uploads_base=ctx.uploads_path,
        single_struttura=bool(ctx.app_config.get('single_struttura', False)))
    nome = nome_file_unico(fr.allegato.filename)
    assoluto = os.path.join(cartella, nome)
    shutil.copyfile(fr.percorso_tmp, assoluto)
    return assoluto, f'{prefisso}/{nome}', nome


def _registra_riconoscimento(fr, ctx, import_id):
    """Il costo del solo riconoscimento, quando non finisce nella riga dell'analisi.

    Provider di sistema, sulla struttura indicata dall'IA se valida; senza
    struttura valida resta solo nel log applicativo.
    """
    uso, ric = fr.uso, fr.riconoscimento
    if not uso.chiamate:
        return
    if ric.struttura_id is None or not ctx.cfg_sistema.get('usa_principale'):
        logger.info("Costo del riconoscimento di %s non registrato su una struttura: "
                    "%d chiamate, token %s in ingresso, %s in uscita",
                    fr.allegato.filename, uso.chiamate, uso.token_input, uso.token_output)
        return
    cfg = ctx.cfg_sistema
    registra_uso_principale(
        ric.struttura_id, ric.divisione_id, ctx.mittente.id, import_id, 'email',
        cfg.get('provider'), ai_service.modello_effettivo(cfg, cfg.get('model_email')),
        ai_service.pagine_documento(fr.percorso_tmp, fr.allegato.ext), uso,
        db_path=ctx.db_path)


def _nomi(struttura_id, divisione_id):
    s = query_one("SELECT nome FROM strutture WHERE id = ?", (struttura_id,))
    d = query_one("SELECT nome FROM divisioni WHERE id = ?", (divisione_id,)) \
        if divisione_id else None
    return (s['nome'] if s else None), (d['nome'] if d else None)


def _matricole(ids):
    if not ids:
        return []
    segnaposto = ','.join('?' * len(ids))
    righe = query_all(f"SELECT matricola FROM apparecchi WHERE id IN ({segnaposto})",
                      tuple(ids))
    return [r['matricola'] or '' for r in righe]


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def importa_file(fr: FileRiconosciuto, ctx: ContestoMessaggio,
                 inventari_confermati: set) -> VoceFile:
    """Porta un allegato riconosciuto fino all'esito. Solleva CodaPiena."""
    try:
        return _importa(fr, ctx, inventari_confermati)
    finally:
        shutil.rmtree(os.path.dirname(fr.percorso_tmp), ignore_errors=True)


def _importa(fr, ctx, inventari_confermati):
    a, ric = fr.allegato, fr.riconoscimento

    # 1. Struttura incerta: il file aspetta il superadmin, nessuna analisi.
    if not ric.struttura_alta():
        cartella = os.path.join(ctx.uploads_path, CARTELLA_SENZA_STRUTTURA)
        os.makedirs(cartella, exist_ok=True)
        nome = nome_file_unico(a.filename)
        shutil.copyfile(fr.percorso_tmp, os.path.join(cartella, nome))
        import_id = _nuovo_record(fr, ctx, f'{CARTELLA_SENZA_STRUTTURA}/{nome}',
                                  None, None, 'pending')
        _registra_riconoscimento(fr, ctx, import_id)
        return VoceFile(a.filename, 'da_confermare', import_id=import_id, tipo=ric.tipo,
                        motivo=ric.motivo, nota=_NOTA_DA_ASSEGNARE)

    sid, did = ric.struttura_id, ric.divisione_id

    # 2. IA della struttura non utilizzabile: import fermo, motivo nel record.
    cfg = ai_service.get_ai_config(struttura_id=sid, config=ctx.app_config)
    ok, errore = ai_service.check_ai_configured(cfg_ia=cfg, uso='import')
    if not ok:
        _, relativo, _ = _copia_in(fr, ctx, 'import', sid)
        import_id = _nuovo_record(fr, ctx, relativo, sid, did, 'pending', errori=errore)
        _registra_riconoscimento(fr, ctx, import_id)
        return VoceFile(a.filename, 'da_confermare', import_id=import_id, tipo=ric.tipo,
                        motivo=ric.motivo, nota=errore)

    # Un UsoIA per file: sul principale riconoscimento e analisi vanno in una
    # riga sola; con il provider della struttura l'analisi non e' un costo
    # del sistema e il riconoscimento si registra da se'.
    usa_principale = bool(cfg.get('usa_principale'))
    uso_analisi = fr.uso if usa_principale else ai_service.UsoIA()

    # 3. Verbale PDF: la logica dei verbali email di oggi.
    if ric.tipo == 'verbale_manutenzione' and a.ext == 'pdf':
        return _importa_verbale(fr, ctx, cfg, usa_principale, uso_analisi)

    # 4-7. Analisi, poi conferma, attesa o anteprima.
    return _analizza_e_decidi(fr, ctx, cfg, usa_principale, uso_analisi,
                              inventari_confermati)


def _importa_verbale(fr, ctx, cfg, usa_principale, uso_analisi):
    a, ric = fr.allegato, fr.riconoscimento
    sid, did = ric.struttura_id, ric.divisione_id
    pdf_path, relativo, _ = _copia_in(fr, ctx, 'email', sid)
    comuni = dict(struttura_id=sid, imported_by=ctx.mittente.id,
                  hash_sha256=a.hash_sha256, riconoscimento=ric.in_json())
    modello = cfg['model_email']
    try:
        try:
            pdf_text = ai_service.extract_from_pdf(pdf_path)
        except Exception as e:
            # Un modello cloud riceve il PDF intero; uno "solo testo" fallira'
            # con un messaggio che lo nomina.
            logger.warning("Verbale %s illeggibile per l'estrazione del testo: %s",
                           a.filename, type(e).__name__)
            pdf_text = ''
        scansionato = len(pdf_text.strip()) < _MIN_TESTO_PDF
        avviso = None
        if scansionato:
            capacita, modello_pdf = ai_service.capacita_pdf(cfg, modello)
            if capacita == ai_service.NON_VERIFICATO:
                avviso = ai_service.avviso_pdf_non_verificato(modello_pdf)
        safe_base = secure_filename(a.filename) or 'allegato.pdf'
        parsed, risposta, righe, importati, ultimo = email_monitor._inserisci_verbale_pdf(
            pdf_path, safe_base, pdf_text, scansionato, cfg, modello, uso_analisi,
            did, sid, ctx.db_path, ctx.app_config)
    except Exception as e:
        logger.error("Verbale email %s non analizzato: %s", a.filename, e)
        messaggio = str(e)[:1000]
        import_id = email_monitor._save_email_import(
            ctx.db_path, did, a.filename, relativo, ctx.indirizzo, ctx.oggetto,
            stato='failed', errori=messaggio, **comuni)
        _registra_uso_verbale(fr, ctx, cfg, usa_principale, import_id, pdf_path)
        return VoceFile(a.filename, 'fallito', import_id=import_id, tipo=ric.tipo,
                        motivo=ric.motivo, nota=messaggio)

    totale = len(parsed)
    completato = totale > 0 and importati >= totale
    import_id = email_monitor._save_email_import(
        ctx.db_path, did, a.filename, relativo, ctx.indirizzo, ctx.oggetto,
        tipo_import_value='verbale_email',
        stato='completed' if completato else 'pending',
        ai_prompt=f"[System prompt + PDF text ({len(pdf_text)} chars)]",
        ai_response=risposta, parsed_data=json.dumps(parsed),
        apparecchio_id=ultimo,
        errori=email_monitor._errori_con_avviso(
            None if completato else _NOTA_VERBALE_IN_CODA, avviso),
        totale_righe=totale, righe_importate=importati, righe=righe, **comuni)
    _registra_uso_verbale(fr, ctx, cfg, usa_principale, import_id, pdf_path)

    if completato:
        nome_s, nome_d = _nomi(sid, did)
        return VoceFile(a.filename, 'importato', import_id=import_id, tipo=ric.tipo,
                        struttura_nome=nome_s, divisione_nome=nome_d, motivo=ric.motivo,
                        conteggi={'manutenzioni': importati})
    anomalie = [f"riga {n}: {r['nota']}" for n, r in enumerate(righe, start=1)
                if r['stato'] != 'imported']
    if not righe:
        anomalie.append('Nessun intervento trovato nel documento.')
    return VoceFile(a.filename, 'da_confermare', import_id=import_id, tipo=ric.tipo,
                    motivo=ric.motivo, anomalie=anomalie, nota=avviso)


def _registra_uso_verbale(fr, ctx, cfg, usa_principale, import_id, pdf_path):
    if not usa_principale:
        _registra_riconoscimento(fr, ctx, import_id)
        return
    if not fr.uso.chiamate:
        return
    ric = fr.riconoscimento
    registra_uso_principale(
        ric.struttura_id, ric.divisione_id, ctx.mittente.id, import_id, 'email',
        cfg.get('provider'), ai_service.modello_effettivo(cfg, cfg.get('model_email')),
        ai_service.pagine_documento(pdf_path, 'pdf'), fr.uso, db_path=ctx.db_path)


def _analizza_e_decidi(fr, ctx, cfg, usa_principale, uso_analisi, inventari_confermati):
    import import_bp

    a, ric = fr.allegato, fr.riconoscimento
    sid, did = ric.struttura_id, ric.divisione_id

    # 4. Analisi, con lo slot prenotato prima di scrivere file e record.
    if not coda_import.prenota(sid, ctx.app_config):
        # Il riconoscimento e' stato pagato comunque.
        _registra_riconoscimento(fr, ctx, None)
        raise CodaPiena(f"Nessuno slot di analisi libero per {a.filename}")
    try:
        filepath, relativo, nome = _copia_in(fr, ctx, 'import', sid)
        import_id = _nuovo_record(fr, ctx, relativo, sid, did, 'processing')
        timestamp = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
        # Sincrono: le eccezioni dell'analisi (risposta troncata, testo troppo
        # lungo...) segnano il record 'failed', e l'interruttore del
        # principale viene ricontrollato come per l'import manuale.
        import_bp._run_import_async(
            current_app._get_current_object(), import_id, filepath, a.ext, a.filename,
            nome, did, cfg, timestamp, ctx.mittente.id, None, ctx.uploads_path, sid,
            uso=uso_analisi, origine='email', tipo_noto=ric.tipo)
    finally:
        coda_import.rilascia(sid)

    registrata = usa_principale and query_one(
        "SELECT 1 FROM uso_ia_principale WHERE import_id = ?", (import_id,)) is not None
    if not registrata:
        # Provider della struttura, oppure analisi fermata prima di partire.
        _registra_riconoscimento(fr, ctx, import_id)

    rec = query_one("SELECT * FROM import_history WHERE id = ?", (import_id,))
    tipo = rec['tipo_import']
    if rec['stato'] == 'failed':
        return VoceFile(a.filename, 'fallito', import_id=import_id, tipo=tipo,
                        motivo=ric.motivo, nota=rec['errori_dettaglio'])

    pdf_non_verificato = (
        a.ext == 'pdf' and fr.scansionato
        and ai_service.capacita_pdf(cfg, cfg['model_email'], cfg['model_import'])[0]
        == ai_service.NON_VERIFICATO)
    anomalie = anomalie_bloccanti(rec, ric, pdf_non_verificato=pdf_non_verificato)

    # 5. Nulla da guardare: conferma automatica, a nome del mittente.
    if not anomalie and ric.tutto_alto():
        esecutore = Esecutore(ctx.mittente.id, ctx.mittente.ruolo, sid)
        try:
            esito = conferma(rec, esecutore, uploads_path=ctx.uploads_path)
        except ImportNonEseguibile as e:
            return VoceFile(a.filename, 'da_confermare', import_id=import_id, tipo=tipo,
                            motivo=ric.motivo, anomalie=[str(e)])
        if tipo == 'inventario':
            inventari_confermati.add((sid, did))
        nome_s, nome_d = _nomi(sid, did)
        voce = VoceFile(
            a.filename, 'importato', import_id=import_id, tipo=tipo,
            struttura_nome=nome_s, divisione_nome=nome_d, motivo=ric.motivo,
            conteggi={'inseriti': len(esito.apparecchi_inseriti),
                      'aggiornati': len(esito.apparecchi_aggiornati),
                      'gia_presenti': len(esito.apparecchi_invariati),
                      'verifiche': len(esito.verifiche_inserite),
                      'manutenzioni': len(esito.manutenzioni_inserite)},
            aggiornati=_matricole(esito.apparecchi_aggiornati))
        if esito.errori:
            voce.anomalie.append(f"{esito.errori} righe non importate.")
        return voce

    testi = [x.testo for x in anomalie]

    # 6. Verifiche ferme solo per matricole sconosciute: si aspetta l'inventario.
    if (tipo == 'verifica_elettrica' and solo_matricole_mancanti(anomalie)
            and (sid, did) not in inventari_confermati):
        fino = datetime.now(timezone.utc) + ATTESA_INVENTARIO
        nome_s, nome_d = _nomi(sid, did)
        nota = (f"In attesa dell'inventario di {nome_s}/{nome_d} "
                f"fino al {fino.strftime('%d/%m/%Y %H:%M')} UTC")
        execute("UPDATE import_history SET stato = 'pending', attesa_inventario_fino = ?, "
                "errori_dettaglio = ? WHERE id = ?",
                (fino.strftime('%Y-%m-%d %H:%M:%S'), nota, import_id))
        return VoceFile(a.filename, 'in_attesa', import_id=import_id, tipo=tipo,
                        motivo=ric.motivo, anomalie=testi, nota=nota)

    # 7. Resta in anteprima.
    return VoceFile(a.filename, 'da_confermare', import_id=import_id, tipo=tipo,
                    motivo=ric.motivo, anomalie=testi)
