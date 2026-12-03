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

import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

from flask import current_app
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

import ai_service
import allegati
import coda_import
import email_monitor
import inventario_assenti
from conferma_automatica import anomalie_bloccanti, conferma, solo_matricole_mancanti
from import_esecuzione import Esecutore, ImportNonEseguibile
from models import (execute, log_attivita, nome_file_unico, query_all, query_one,
                    registra_uso_principale, upload_subdir)
from riconoscimento_struttura import (Mittente, Riconoscimento, StrutturaCandidata,
                                      indirizzo_mittente, interpreta_risposta, perimetro,
                                      riconosci, trova_mittente)
from riepilogo_import_email import RiepilogoMessaggio, VoceFile, invia_riepiloghi

logger = logging.getLogger('medinventory.import_email')

# Esiti di elabora_messaggio: chi chiama segna letto solo FATTO, e con
# VECCHIO_FLUSSO passa il messaggio a email_monitor._process_email.
VECCHIO_FLUSSO, FATTO, RIPROVA = 'vecchio_flusso', 'fatto', 'riprova'

# Prima gli inventari, in fondo le verifiche: cosi' le matricole nuove
# esistono gia' quando arrivano le verifiche dello stesso messaggio.
_ORDINE_TIPI = {'inventario': 0, 'verifica_elettrica': 2}

MAX_ALLEGATI = 10
MAX_BYTE_ALLEGATO = 32 * 1024 * 1024
ATTESA_INVENTARIO = timedelta(hours=24)
CARTELLA_SENZA_STRUTTURA = 'email_senza_struttura'

# Sotto questa soglia di caratteri la prima pagina di un PDF e' un'immagine:
# stessa soglia di email_monitor per i PDF scansionati.
_MIN_TESTO_PDF = 20

_NOTA_DA_ASSEGNARE = 'struttura da assegnare'
_NOTA_VERBALE_IN_CODA = 'In attesa di revisione manuale'
# Inventario con la struttura certa e la divisione no, quando il canale puo'
# chiedere la divisione al mittente (Telegram): fermo prima dell'analisi.
NOTA_ATTESA_DIVISIONE = "In attesa della divisione scelta dal mittente"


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
    # Configurazione IA del riconoscimento: quella di sistema, o quella della
    # struttura fissa nell'installazione a struttura unica (come il cancello
    # della casella in email_monitor).
    cfg_sistema: dict
    struttura_fissa: int | None
    uploads_path: str
    db_path: str
    # 3.1.0. Canale dell'invio in import_history.canale: None = mail, 'telegram'.
    canale: str | None = None
    # Vero se il canale sa chiedere al mittente la divisione di un inventario.
    chiedi_divisione: bool = False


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


def _intestazione(percorso, filename, ext):
    """L'inizio del testo del documento, '' se non si legge."""
    try:
        return ai_service.intestazione_documento(percorso, ext)
    except Exception as e:
        logger.warning("Intestazione di %s non leggibile: %s", filename, type(e).__name__)
        return ''


def _testo_scarso(ext, intestazione):
    """Un PDF la cui prima pagina e' un'immagine."""
    return ext == 'pdf' and len(intestazione.strip()) < _MIN_TESTO_PDF


def _scansionato(percorso, ext) -> bool:
    """Lo stesso giudizio di `riconosci_file`, per un file gia' sotto uploads."""
    return ext == 'pdf' and _testo_scarso(
        ext, _intestazione(percorso, os.path.basename(percorso), ext))


def riconosci_file(allegato: AllegatoEmail, ctx: ContestoMessaggio) -> FileRiconosciuto:
    """Salva l'allegato in una cartella temporanea e ne riconosce la destinazione.

    Una sola chiamata con `ctx.cfg_sistema`. La cartella temporanea
    la cancella `importa_file`.
    """
    cartella = tempfile.mkdtemp(prefix='custode_email_')
    try:
        percorso = os.path.join(cartella, nome_file_unico(allegato.filename))
        with open(percorso, 'wb') as f:
            f.write(allegato.dati)
        uso = ai_service.UsoIA()

        intestazione = _intestazione(percorso, allegato.filename, allegato.ext)
        scansionato = _testo_scarso(allegato.ext, intestazione)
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
    """Il record import_history di un allegato email (o Telegram, con il canale).

    `tipo_import` provvisorio: il tipo riconosciuto, o 'inventario' come
    l'import manuale; l'analisi lo riscrive.
    """
    a, ric = fr.allegato, fr.riconoscimento
    return execute(
        """INSERT INTO import_history
           (tipo_import, filename, filepath, tipo_documento, divisione_id, struttura_id,
            email_from, email_subject, stato, errori_dettaglio, imported_by,
            hash_sha256, riconoscimento, canale)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (ric.tipo or 'inventario', a.filename, filepath, a.ext, divisione_id,
         struttura_id, ctx.indirizzo, ctx.oggetto, stato, errori, ctx.mittente.id,
         a.hash_sha256, ric.in_json(), ctx.canale)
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
                        motivo=ric.motivo, nota=_NOTA_DA_ASSEGNARE, scelta='struttura')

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

    # 2b. Inventario con la divisione incerta, su un canale che puo' chiederla
    # (Telegram): un inventario e' una divisione, quindi niente analisi con
    # divisione_id NULL. Il file aspetta la scelta del mittente; nessuno slot.
    if ctx.chiedi_divisione and ric.tipo == 'inventario' and not ric.tutto_alto():
        _, relativo, _ = _copia_in(fr, ctx, 'import', sid)
        import_id = _nuovo_record(fr, ctx, relativo, sid, None, 'pending',
                                  errori=NOTA_ATTESA_DIVISIONE)
        _registra_riconoscimento(fr, ctx, import_id)
        nome_s, _ = _nomi(sid, None)
        return VoceFile(a.filename, 'da_confermare', import_id=import_id, tipo=ric.tipo,
                        struttura_nome=nome_s, motivo=ric.motivo,
                        nota=NOTA_ATTESA_DIVISIONE, scelta='divisione')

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


def _voce_importato(filename, import_id, tipo, sid, did, motivo, esito):
    """La voce del riepilogo per un import confermato da solo."""
    nome_s, nome_d = _nomi(sid, did)
    voce = VoceFile(
        filename, 'importato', import_id=import_id, tipo=tipo,
        struttura_nome=nome_s, divisione_nome=nome_d, motivo=motivo,
        conteggi={'inseriti': len(esito.apparecchi_inseriti),
                  'aggiornati': len(esito.apparecchi_aggiornati),
                  'gia_presenti': len(esito.apparecchi_invariati),
                  'verifiche': len(esito.verifiche_inserite),
                  'manutenzioni': len(esito.manutenzioni_inserite)},
        aggiornati=_matricole(esito.apparecchi_aggiornati))
    if esito.errori:
        voce.anomalie.append(f"{esito.errori} righe non importate.")
    return voce


def _analizza_e_decidi(fr, ctx, cfg, usa_principale, uso_analisi, inventari_confermati):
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
        _esegui_analisi(import_id, filepath, nome, a.ext, a.filename, sid, did, ctx, cfg,
                        uso_analisi, ric.tipo)
    finally:
        coda_import.rilascia(sid)

    registrata = usa_principale and query_one(
        "SELECT 1 FROM uso_ia_principale WHERE import_id = ?", (import_id,)) is not None
    if not registrata:
        # Provider della struttura, oppure analisi fermata prima di partire.
        _registra_riconoscimento(fr, ctx, import_id)

    return _decidi(import_id, a.filename, a.ext, ric, ctx, cfg, fr.scansionato,
                   inventari_confermati)


def _esegui_analisi(import_id, filepath, nome, ext, filename, sid, did, ctx, cfg,
                    uso_analisi, tipo) -> None:
    """L'analisi di un record gia' 'processing', con lo slot gia' prenotato.

    Sincrona: le eccezioni dell'analisi (risposta troncata, testo troppo
    lungo...) segnano il record 'failed', e l'interruttore del principale
    viene ricontrollato come per l'import manuale. Lo slot lo rilascia chi
    l'ha prenotato.
    """
    import import_bp

    timestamp = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
    import_bp._run_import_async(
        current_app._get_current_object(), import_id, filepath, ext, filename,
        nome, did, cfg, timestamp, ctx.mittente.id, None, ctx.uploads_path, sid,
        uso=uso_analisi, origine='email', tipo_noto=tipo)


def _decidi(import_id, filename, ext, ric, ctx, cfg, scansionato,
            inventari_confermati) -> VoceFile:
    """Dopo l'analisi: conferma automatica, attesa dell'inventario o anteprima."""
    rec = query_one("SELECT * FROM import_history WHERE id = ?", (import_id,))
    sid, did = rec['struttura_id'], rec['divisione_id']
    tipo = rec['tipo_import']
    if rec['stato'] == 'failed':
        return VoceFile(filename, 'fallito', import_id=import_id, tipo=tipo,
                        motivo=ric.motivo, nota=rec['errori_dettaglio'])

    pdf_non_verificato = (
        ext == 'pdf' and scansionato
        and ai_service.capacita_pdf(cfg, cfg['model_email'], cfg['model_import'])[0]
        == ai_service.NON_VERIFICATO)
    anomalie = anomalie_bloccanti(rec, ric, pdf_non_verificato=pdf_non_verificato)

    # 5. Nulla da guardare: conferma automatica, a nome del mittente.
    if not anomalie and ric.tutto_alto():
        esecutore = Esecutore(ctx.mittente.id, ctx.mittente.ruolo, sid)
        try:
            esito = conferma(rec, esecutore, uploads_path=ctx.uploads_path)
        except ImportNonEseguibile as e:
            return VoceFile(filename, 'da_confermare', import_id=import_id, tipo=tipo,
                            motivo=ric.motivo, anomalie=[str(e)])
        if tipo == 'inventario':
            inventari_confermati.add((sid, did))
        return _voce_importato(filename, import_id, tipo, sid, did, ric.motivo, esito)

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
        return VoceFile(filename, 'in_attesa', import_id=import_id, tipo=tipo,
                        motivo=ric.motivo, anomalie=testi, nota=nota)

    # 7. Resta in anteprima.
    return VoceFile(filename, 'da_confermare', import_id=import_id, tipo=tipo,
                    motivo=ric.motivo, anomalie=testi)


# ---------------------------------------------------------------------------
# Messaggio
# ---------------------------------------------------------------------------

def prepara_allegati(msg) -> tuple[list[AllegatoEmail], list[VoceFile]]:
    """Gli allegati da elaborare e le voci di quelli lasciati fuori.

    Le immagini (loghi delle firme) si saltano in silenzio e non contano nel
    limite di MAX_ALLEGATI.
    """
    from import_bp import ALLOWED_IMPORT_EXT

    ammessi, voci = [], []
    for parte in msg.walk():
        if parte.is_multipart():
            continue
        nome = parte.get_filename()
        if not nome:
            continue
        if parte.get_content_maintype() == 'image':
            continue
        nome = email_monitor._decode_header(nome) or nome
        ext = allegati.estensione(nome)
        if ext not in ALLOWED_IMPORT_EXT:
            voci.append(VoceFile(nome, 'ignorato', nota='formato non supportato'))
            continue
        dati = parte.get_payload(decode=True) or b''
        if len(dati) > MAX_BYTE_ALLEGATO:
            voci.append(VoceFile(nome, 'scartato', nota=(
                f'file oltre i {MAX_BYTE_ALLEGATO // (1024 * 1024)} MB')))
            continue
        errore = allegati.verifica(FileStorage(io.BytesIO(dati), filename=nome),
                                   ALLOWED_IMPORT_EXT)
        if errore is not None:
            voci.append(VoceFile(nome, 'scartato', nota=errore))
            continue
        if len(ammessi) >= MAX_ALLEGATI:
            voci.append(VoceFile(nome, 'ignorato',
                                 nota=f'oltre i {MAX_ALLEGATI} allegati per mail'))
            continue
        ammessi.append(AllegatoEmail(nome, dati, ext, hashlib.sha256(dati).hexdigest()))
    return ammessi, voci


def gia_ricevuto(hash_sha256: str, mittente: Mittente, struttura_ids: list[int]) -> bool:
    """Lo stesso file e' gia' stato importato (e non annullato ne' fallito)?

    Conta un import di una struttura del perimetro del mittente, oppure uno
    ancora senza struttura arrivato dallo stesso mittente.
    """
    return import_precedente(hash_sha256, mittente, struttura_ids) is not None


def import_precedente(hash_sha256: str, mittente: Mittente,
                      struttura_ids: list[int]) -> int | None:
    """L'id dell'import che rende `gia_ricevuto` lo stesso file, o None."""
    condizione, parametri = "(struttura_id IS NULL AND imported_by = ?)", [mittente.id]
    if struttura_ids:
        segnaposto = ','.join('?' * len(struttura_ids))
        condizione = f"(struttura_id IN ({segnaposto}) OR {condizione})"
        parametri = [*struttura_ids, mittente.id]
    riga = query_one(
        "SELECT id FROM import_history WHERE hash_sha256 = ? AND stato != 'failed' "
        f"AND annullato_il IS NULL AND {condizione} ORDER BY id DESC LIMIT 1",
        (hash_sha256, *parametri))
    return riga['id'] if riga else None


_AUTO_PRECEDENZE = {'bulk', 'junk', 'auto_reply'}
_AUTO_MITTENTI = {'mailer-daemon', 'postmaster'}


def messaggio_automatico(msg) -> bool:
    """Rimbalzo, risposta automatica o invio di massa (RFC 3834 e consuetudini).

    A un messaggio cosi' non si risponde con un riepilogo: se il destinatario
    del riepilogo rimbalza, il rimbalzo tornerebbe nella casella e
    produrrebbe un altro riepilogo, all'infinito.
    """
    auto = str(msg.get('Auto-Submitted') or '').split(';')[0].strip().lower()
    if auto and auto != 'no':
        return True
    return_path = msg.get('Return-Path')
    if return_path is not None and str(return_path).strip() in ('', '<>'):
        return True
    locale = parseaddr(str(msg.get('From') or ''))[1].split('@')[0].strip().lower()
    if locale in _AUTO_MITTENTI:
        return True
    if msg.get('X-Autoreply') is not None or msg.get('X-Autorespond') is not None:
        return True
    return str(msg.get('Precedence') or '').strip().lower() in _AUTO_PRECEDENZE


def _pulisci(riconosciuti):
    for fr in riconosciuti:
        shutil.rmtree(os.path.dirname(fr.percorso_tmp), ignore_errors=True)


def elabora_messaggio(mail, msg_id, app_config: dict,
                      struttura_fissa: int | None = None) -> str:
    """Un messaggio della casella, dal mittente al riepilogo.

    Restituisce VECCHIO_FLUSSO (struttura unica e mittente non ammesso: ci
    pensa email_monitor._process_email), FATTO (il messaggio si segna letto)
    o RIPROVA (resta non letto e torna al giro dopo). Solleva se il messaggio
    non si scarica.
    """
    msg = email_monitor._scarica_messaggio(mail, msg_id)
    oggetto = email_monitor._decode_header(msg['Subject']) or '(nessun oggetto)'
    # parseaddr sull'header grezzo: decodificato prima, un nome con la virgola
    # ("=?utf-8?q?Rossi=2C_Mario?=") diventerebbe due indirizzi e nessuno valido.
    indirizzo = indirizzo_mittente(str(msg['From'] or ''))
    ricevuto_il = msg['Date'] or datetime.now().strftime('%d/%m/%Y %H:%M')
    db_path = current_app.config['DATABASE_PATH']

    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        mittente = trova_mittente(conn, indirizzo)
        if mittente is None:
            if struttura_fissa is not None:
                return VECCHIO_FLUSSO
            mostrato = indirizzo or '(indirizzo illeggibile)'
            # Riepilogo ai superadmin solo se c'era qualcosa da importare e il
            # messaggio non e' automatico: niente cicli di rimbalzi, niente
            # mail per ogni messaggio senza allegati.
            if messaggio_automatico(msg):
                avvisa, nota = False, ' (messaggio automatico)'
            else:
                avvisa = bool(prepara_allegati(msg)[0])
                nota = '' if avvisa else ' (nessun allegato importabile)'
            log_attivita(None, 'email_mittente_rifiutato', 'email', None,
                         f"{mostrato}: {oggetto}{nota}", struttura_id=None)
            if avvisa:
                invia_riepiloghi(app_config, conn, RiepilogoMessaggio(
                    mostrato, None, oggetto, ricevuto_il, [], rifiutato=True), None)
            return FATTO

        # Struttura unica: la configurazione della struttura, la stessa che
        # email_monitor ha controllato per aprire la casella. Con quella di
        # sistema una chiave messa solo in strutture_config lascerebbe ogni
        # messaggio non letto per sempre.
        cfg_sistema = ai_service.get_ai_config(struttura_id=struttura_fissa,
                                               config=app_config)
        ok, errore = ai_service.check_ai_configured(cfg_ia=cfg_sistema, uso='email')
        if not ok:
            logger.warning("Messaggio %s rimandato, IA del riconoscimento non pronta: %s",
                           msg_id, errore)
            return RIPROVA

        ctx = ContestoMessaggio(
            mittente=mittente, perimetro=perimetro(conn, mittente, struttura_fissa),
            oggetto=oggetto, indirizzo=indirizzo, app_config=app_config,
            cfg_sistema=cfg_sistema, struttura_fissa=struttura_fissa,
            uploads_path=current_app.config['UPLOADS_PATH'], db_path=db_path)
        voci, esito = elabora_allegati(*prepara_allegati(msg), ctx)

        if voci:
            invia_riepiloghi(app_config, conn, RiepilogoMessaggio(
                mittente.email, mittente.nome or None, oggetto, ricevuto_il, voci),
                mittente.email)
        return esito
    finally:
        conn.close()


def elabora_allegati(ammessi: list[AllegatoEmail], voci: list[VoceFile],
                     ctx: ContestoMessaggio) -> tuple[list[VoceFile], str]:
    """(voci, esito): doppioni, riconoscimenti, poi import in ordine di tipo.

    Il cuore condiviso da mail e Telegram (3.1.0): `ammessi` sono gli allegati
    gia' controllati, `voci` quelle dei file lasciati fuori, a cui si
    aggiungono le altre. Esito FATTO o RIPROVA (coda delle analisi piena).
    Ogni voce nata da un allegato porta il suo `hash_sha256`.
    """
    voci = list(voci)
    struttura_ids = [s.id for s in ctx.perimetro]

    da_riconoscere, visti, precedenti = [], set(), []
    for a in ammessi:
        precedente = (None if a.hash_sha256 in visti else
                      import_precedente(a.hash_sha256, ctx.mittente, struttura_ids))
        if a.hash_sha256 in visti or precedente is not None:
            voci.append(VoceFile(a.filename, 'gia_ricevuto', nota='già ricevuto',
                                 hash_sha256=a.hash_sha256))
            if precedente is not None:
                # Un messaggio ripreso dopo la coda piena: l'inventario gia'
                # importato al primo giro conta nell'unione della sua divisione.
                precedenti.append(precedente)
            continue
        visti.add(a.hash_sha256)
        da_riconoscere.append(a)

    riconosciuti = []
    esito = FATTO
    try:
        for a in da_riconoscere:
            try:
                riconosciuti.append(riconosci_file(a, ctx))
            except Exception as e:
                logger.error("Riconoscimento di %s non riuscito: %s",
                             a.filename, type(e).__name__)
                voci.append(VoceFile(a.filename, 'fallito',
                                     nota='errore durante il riconoscimento',
                                     hash_sha256=a.hash_sha256))

        riconosciuti.sort(key=lambda fr: _ORDINE_TIPI.get(fr.riconoscimento.tipo, 1))
        inventari_confermati = set()
        for n, fr in enumerate(riconosciuti):
            try:
                voce = importa_file(fr, ctx, inventari_confermati)
                voce.hash_sha256 = fr.allegato.hash_sha256
                voci.append(voce)
            except CodaPiena:
                voci += [VoceFile(r.allegato.filename, 'rimandato', tipo=r.riconoscimento.tipo,
                                  nota='coda delle analisi piena: ripreso al prossimo giro',
                                  hash_sha256=r.allegato.hash_sha256)
                         for r in riconosciuti[n:]]
                esito = RIPROVA
                break
            except Exception as e:
                logger.error("Import di %s non riuscito: %s",
                             fr.allegato.filename, type(e).__name__)
                voci.append(VoceFile(fr.allegato.filename, 'fallito',
                                     tipo=fr.riconoscimento.tipo,
                                     nota="errore imprevisto durante l'import",
                                     hash_sha256=fr.allegato.hash_sha256))
        segnala_assenti(voci, ctx.db_path, precedenti,
                        scelte_del_mittente=ctx.chiedi_divisione)
    finally:
        # importa_file cancella la propria cartella; qui quelle dei file
        # non arrivati all'import (coda piena, eccezione).
        _pulisci(riconosciuti)
    return voci, esito


_ESITI_CON_ASSENTI = ('importato', 'da_confermare')


def _divisione_inventario(import_id):
    """La divisione di un inventario analizzato, o None.

    Solo inventari analizzati: un import fermo prima dell'analisi (IA della
    struttura non utilizzabile) non ha righe, e farebbe risultare assente
    l'intera divisione.
    """
    rec = query_one("SELECT divisione_id FROM import_history WHERE id = ? "
                    "AND tipo_import = 'inventario' AND stato = 'completed'",
                    (import_id,))
    return rec['divisione_id'] if rec else None


def segnala_assenti(voci, db_path, precedenti=(), *, scelte_del_mittente=False):
    """Apparecchi non presenti negli inventari del messaggio (3.0.3).

    Una segnalazione per divisione, calcolata sull'unione dei suoi inventari
    (un inventario spezzato in due file non da' falsi "non trovati") e messa
    sulla prima voce importata o in anteprima del gruppo. `precedenti`: import
    dello stesso messaggio fatti a un giro precedente (file ora "già
    ricevuti"), che contano nell'unione senza portare la segnalazione.

    Se un inventario del messaggio e' rimandato (coda piena) o fallito,
    l'unione e' incompleta: nessuna segnalazione, arrivera' al giro che
    completa il messaggio. Lo stesso, con `scelte_del_mittente` (Telegram),
    per un inventario che aspetta la scelta della struttura o della divisione
    (`scelta`): la segnalazione arriva dopo la scelta, da `rianalizza`. Per la
    mail `scelta` non conta: quel file aspetta il superadmin, e nessuno
    rifarebbe il conto. Solo una segnalazione: nessuna scheda cambia. Un
    errore qui non deve fermare il riepilogo.
    """
    try:
        if any(v.tipo == 'inventario'
               and (v.esito in ('rimandato', 'fallito')
                    or (scelte_del_mittente and v.scelta is not None))
               for v in voci):
            return
        gruppi, altri = {}, {}
        for v in voci:
            if (v.tipo != 'inventario' or v.import_id is None
                    or v.esito not in _ESITI_CON_ASSENTI):
                continue
            divisione_id = _divisione_inventario(v.import_id)
            if divisione_id is not None:
                gruppi.setdefault(divisione_id, []).append(v)
        if not gruppi:
            return
        for import_id in precedenti:
            divisione_id = _divisione_inventario(import_id)
            if divisione_id in gruppi:
                altri.setdefault(divisione_id, []).append(import_id)
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            for divisione_id, gruppo in gruppi.items():
                assenti = inventario_assenti.calcola(
                    conn, divisione_id,
                    [v.import_id for v in gruppo] + altri.get(divisione_id, []))
                if assenti is not None and not assenti.vuota:
                    gruppo[0].assenti = assenti
        finally:
            conn.close()
    except Exception as e:
        logger.error("Segnalazione degli apparecchi assenti non riuscita: %s",
                     type(e).__name__)


# ---------------------------------------------------------------------------
# Intervento umano: struttura assegnata, analisi avviata a mano
# ---------------------------------------------------------------------------

MESSAGGIO_CODA_PIENA = "Analisi non avviata: troppe analisi in corso. Riprova."
MESSAGGIO_ASSEGNATO = "Struttura assegnata: analisi da avviare."
MESSAGGIO_AVVIO_FALLITO = "Analisi non avviata: errore all'avvio. Riprova."
MESSAGGIO_SCEGLI_DIVISIONE = "Scegli la divisione dell'inventario prima di avviare l'analisi."
MESSAGGIO_DIVISIONE_SCELTA = "Divisione scelta: analisi da avviare."


def fermo_prima_dell_analisi(rec) -> bool:
    """Vero per un import email fermato prima dell'analisi, che si puo' avviare.

    Serve un motivo dell'arresto in `errori_dettaglio` (IA non utilizzabile,
    coda piena, struttura appena assegnata) e nessuna riga. I verbali email
    sono esclusi: un verbale `pending` senza righe e' gia' stato analizzato
    (l'IA non ha trovato interventi) e rianalizzarlo lo riclassificherebbe,
    togliendolo dalla coda email e pagando una seconda analisi.
    """
    if (rec is None or not rec['email_from'] or not rec['riconoscimento']
            or rec['tipo_import'] == 'verbale_email' or rec['stato'] != 'pending'
            or rec['struttura_id'] is None or not rec['errori_dettaglio']
            or rec['annullato_il'] or rec['attesa_inventario_fino']):
        return False
    return query_one("SELECT 1 FROM import_preview WHERE import_id = ? LIMIT 1",
                     (rec['id'],)) is None


class AssegnazioneRifiutata(ValueError):
    """L'import non si puo' assegnare: il messaggio e' quello da mostrare."""


def assegna_struttura(import_id: int, struttura_id: int, divisione_id: int | None,
                      attore_id: int) -> None:
    """Porta un import senza struttura nella struttura scelta dal superadmin.

    Il file passa da `email_senza_struttura/` alla cartella import della
    struttura; il record si aggiorna in una sola transazione. Il riconoscimento
    salvato resta quello dell'IA: dopo un intervento umano l'import finisce
    comunque in anteprima, mai in conferma automatica.
    """
    from models import transazione

    rec = query_one("SELECT * FROM import_history WHERE id = ? AND struttura_id IS NULL",
                    (import_id,))
    if rec is None:
        raise AssegnazioneRifiutata('Import non trovato o già assegnato.')
    struttura = query_one("SELECT id, nome FROM strutture WHERE id = ? AND attiva = 1",
                          (struttura_id,))
    if struttura is None:
        raise AssegnazioneRifiutata('Struttura non valida.')
    divisione = None
    if divisione_id is not None:
        divisione = query_one(
            "SELECT id, nome FROM divisioni WHERE id = ? AND struttura_id = ? AND attiva = 1",
            (divisione_id, struttura_id))
        if divisione is None:
            raise AssegnazioneRifiutata('Divisione non valida per la struttura scelta.')

    uploads = os.path.realpath(current_app.config['UPLOADS_PATH'])
    origine_dir = os.path.join(uploads, CARTELLA_SENZA_STRUTTURA)
    origine = os.path.realpath(os.path.join(uploads, rec['filepath'] or ''))
    if os.path.dirname(origine) != origine_dir or not os.path.isfile(origine):
        raise AssegnazioneRifiutata("File dell'import non trovato.")

    cartella, prefisso = upload_subdir('import', struttura_id)
    # Nome nuovo: due assegnazioni concorrenti dello stesso import non devono
    # scrivere (e la perdente cancellare) lo stesso file.
    nome = nome_file_unico(rec['filename'])
    destinazione = os.path.join(cartella, nome)
    shutil.copyfile(origine, destinazione)
    try:
        with transazione():
            cur = execute(
                "UPDATE import_history SET struttura_id = ?, divisione_id = ?, filepath = ?, "
                "errori_dettaglio = ? WHERE id = ? AND struttura_id IS NULL",
                (struttura_id, divisione_id, f'{prefisso}/{nome}', MESSAGGIO_ASSEGNATO,
                 import_id))
            if cur.rowcount != 1:
                raise AssegnazioneRifiutata('Import non trovato o già assegnato.')
            destino = struttura['nome'] + (f"/{divisione['nome']}" if divisione else '')
            log_attivita(attore_id, 'import_assegnato', 'import_history', import_id,
                         f"{rec['filename']} assegnato a {destino}",
                         struttura_id=struttura_id)
    except Exception:
        if os.path.exists(destinazione):
            os.remove(destinazione)
        raise
    try:
        os.remove(origine)
    except OSError:
        logger.warning("File di origine dell'import %s non rimosso", import_id)


def _riserva_analisi(rec, config) -> tuple[dict | None, str | None]:
    """Le regole comuni per far partire l'analisi di un import fermo.

    Usata dal pulsante dell'anteprima (`avvia_analisi_email`) e dalla nuova
    analisi chiesta da Telegram (`rianalizza`). Su (cfg, None) lo slot e'
    prenotato e il record e' 'processing': lo slot lo rilascia il chiamante.
    Su (None, motivo) il record non e' stato toccato; `motivo` e' None se
    l'import non e' avviabile (non fermo, o avviato da altri nel frattempo),
    altrimenti il testo da mostrare: divisione mancante, errore dell'IA della
    struttura (interruttore del principale compreso) o MESSAGGIO_CODA_PIENA.
    """
    if not fermo_prima_dell_analisi(rec):
        return None, None
    # Un inventario e' una divisione: mai un'analisi con divisione_id NULL.
    if rec['tipo_import'] == 'inventario' and rec['divisione_id'] is None:
        return None, MESSAGGIO_SCEGLI_DIVISIONE

    sid = rec['struttura_id']
    cfg = ai_service.get_ai_config(struttura_id=sid, config=config)
    ok, errore = ai_service.check_ai_configured(cfg_ia=cfg, uso='import')
    if not ok:
        return None, errore
    if not coda_import.prenota(sid, config):
        return None, MESSAGGIO_CODA_PIENA
    try:
        cur = execute("UPDATE import_history SET stato = 'processing', errori_dettaglio = NULL "
                      "WHERE id = ? AND stato = 'pending'", (rec['id'],))
    except Exception:
        logger.exception("Analisi dell'import %s non avviata", rec['id'])
        coda_import.rilascia(sid)
        return None, MESSAGGIO_AVVIO_FALLITO
    if cur.rowcount != 1:
        coda_import.rilascia(sid)
        return None, None
    return cfg, None


def avvia_analisi_email(app, import_id: int) -> bool:
    """Fa partire l'analisi di un import email fermo prima dell'analisi.

    Solo gli import di `fermo_prima_dell_analisi`, e mai un inventario senza
    divisione (va scelta prima, dal riquadro dell'anteprima o dal mittente su
    Telegram). Le stesse regole dell'import manuale: IA della struttura
    configurata (interruttore del principale compreso) e slot prenotato prima
    di partire. Su False il motivo e' in `errori_dettaglio`, salvo la nota di
    un inventario in attesa della divisione dal mittente, che resta. L'esito
    resta sempre in anteprima.
    """
    import import_bp

    rec = query_one("SELECT * FROM import_history WHERE id = ?", (import_id,))
    cfg, motivo = _riserva_analisi(rec, app.config['APP_CONFIG'])
    if cfg is None:
        # La nota di un inventario che aspetta la divisione dal mittente
        # resta: e' quella che `applica_scelta` riconosce.
        if motivo and not (motivo == MESSAGGIO_SCEGLI_DIVISIONE
                           and rec['errori_dettaglio'] == NOTA_ATTESA_DIVISIONE):
            execute("UPDATE import_history SET errori_dettaglio = ? WHERE id = ?",
                    (motivo, import_id))
        return False

    sid = rec['struttura_id']
    try:
        uploads_path = app.config['UPLOADS_PATH']
        filepath = os.path.join(uploads_path, rec['filepath'])
        ext = rec['tipo_documento'] or allegati.estensione(rec['filename'])
        tipo = Riconoscimento.da_json(rec['riconoscimento']).tipo
        timestamp = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
        coda_import.avvia(
            sid, import_bp._run_import_async,
            args=(app, import_id, filepath, ext, rec['filename'],
                  os.path.basename(filepath), rec['divisione_id'], cfg, timestamp,
                  rec['imported_by'], None, uploads_path, sid, None, 'email', tipo),
            nome=f'import-{import_id}')
    except Exception:
        # Nessun thread partito: il record torna fermo, con il motivo, invece
        # di restare 'processing' per sempre.
        logger.exception("Analisi dell'import %s non avviata", import_id)
        coda_import.rilascia(sid)
        execute("UPDATE import_history SET stato = 'pending', errori_dettaglio = ? "
                "WHERE id = ? AND stato = 'processing'", (MESSAGGIO_AVVIO_FALLITO, import_id))
        return False
    return True


# ---------------------------------------------------------------------------
# Scelta del mittente (Telegram, 3.1.0): struttura e divisione dai bottoni
# ---------------------------------------------------------------------------

SCADENZA_SCELTA = timedelta(hours=24)
_SCELTA_NON_VALIDA = 'Scelta non più valida.'
# Inventario la cui divisione e' arrivata dal mittente: fermo, da analizzare.
_NOTA_DIVISIONE_SCELTA = "Divisione scelta dal mittente: analisi da avviare."


class SceltaNonValida(ValueError):
    """Il bottone non vale piu': import di altri, scaduto, gia' deciso, fuori perimetro."""


def _non_valida():
    return SceltaNonValida(_SCELTA_NON_VALIDA)


def _adesso_utc(adesso):
    """`adesso` come lo scrive il DB: UTC senza fuso."""
    if adesso is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    if adesso.tzinfo is not None:
        return adesso.astimezone(timezone.utc).replace(tzinfo=None)
    return adesso


def _controlla_scelta(import_id, utente_id, struttura_id, adesso):
    """Controlli 1-2: (record, divisioni attive della struttura scelta).

    Il record e' un import Telegram dello stesso utente, non annullato, nato
    da non piu' di SCADENZA_SCELTA; l'utente e' ancora un mittente ammesso e
    la struttura e' nel suo perimetro di adesso. Solleva SceltaNonValida.
    """
    limite = (_adesso_utc(adesso) - SCADENZA_SCELTA).strftime(_FORMATO_DATA)
    rec = query_one(
        "SELECT * FROM import_history WHERE id = ? AND canale = 'telegram' "
        "AND imported_by = ? AND annullato_il IS NULL AND created_at >= ?",
        (import_id, utente_id, limite))
    if rec is None:
        raise _non_valida()

    db_path = current_app.config['DATABASE_PATH']
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        utente = conn.execute("SELECT email FROM utenti WHERE id = ?", (utente_id,)).fetchone()
        mittente = trova_mittente(conn, utente['email']) if utente else None
        if mittente is None or mittente.id != utente_id:
            raise _non_valida()
        strutture = perimetro(conn, mittente, email_monitor._struttura_unica(db_path))
    finally:
        conn.close()
    candidata = next((s for s in strutture if s.id == struttura_id), None)
    if candidata is None:
        raise _non_valida()
    return rec, list(candidata.divisioni)


def _divisione_scelta(rec, divisioni, divisione_id):
    """Controllo 4: la divisione da usare. Solleva SceltaNonValida.

    Senza divisione si usa l'unica attiva della struttura; un inventario
    senza divisione, se ce n'e' piu' d'una (o nessuna), non si accetta.
    """
    if divisione_id is None:
        if len(divisioni) == 1:
            return divisioni[0][0]
        if rec['tipo_import'] == 'inventario':
            raise _non_valida()
        return None
    if divisione_id not in {d for d, _ in divisioni}:
        raise _non_valida()
    return divisione_id


def _in_attesa_divisione(rec):
    """Inventario fermo da `elabora_allegati` (ramo 2b) in attesa della divisione."""
    return (rec['struttura_id'] is not None and rec['divisione_id'] is None
            and rec['stato'] == 'pending' and rec['errori_dettaglio'] == NOTA_ATTESA_DIVISIONE
            and query_one("SELECT 1 FROM import_preview WHERE import_id = ? LIMIT 1",
                          (rec['id'],)) is None)


def _stato_scelta(rec, struttura_id, divisione_id):
    """Controllo 3: 'assegna' (a), 'divisione' (b) o 'fatta' (c); se no SceltaNonValida."""
    if rec['struttura_id'] is None:
        return 'assegna'
    if rec['struttura_id'] != struttura_id:
        raise _non_valida()
    if _in_attesa_divisione(rec):
        return 'divisione'
    ric = Riconoscimento.da_json(rec['riconoscimento'])
    if (ric.scelta_mittente and ric.struttura_id == struttura_id
            and ric.divisione_id == divisione_id and rec['divisione_id'] == divisione_id
            and fermo_prima_dell_analisi(rec)):
        # Callback riconsegnata (riavvio del bot): la scelta c'e' gia'.
        return 'fatta'
    raise _non_valida()


def _riconoscimento_scelto(rec, struttura_id, divisione_id):
    """Controllo 5: il riconoscimento salvato dopo la scelta del mittente."""
    ric = Riconoscimento.da_json(rec['riconoscimento'])
    ric.struttura_id, ric.divisione_id = struttura_id, divisione_id
    ric.sicurezza_struttura = 'alta'
    ric.sicurezza_divisione = 'alta' if divisione_id is not None else 'bassa'
    ric.scelta_mittente = True
    return ric.in_json()


def divisioni_da_chiedere(import_id: int, utente_id: int, struttura_id: int, *,
                          adesso: datetime | None = None) -> list[tuple[int, str]]:
    """Le divisioni da offrire al mittente dopo la scelta della struttura.

    Stessi controlli di `applica_scelta` (solleva SceltaNonValida). Lista
    vuota se l'import non e' un inventario o la struttura ha al piu' una
    divisione attiva: allora la divisione non si chiede.
    """
    rec, divisioni = _controlla_scelta(import_id, utente_id, struttura_id, adesso)
    # Callback della struttura riconsegnata a scelta gia' applicata: niente
    # da chiedere (con la divisione unica `applica_scelta` non fara' nulla).
    gia_scelta = rec['divisione_id'] if rec['struttura_id'] == struttura_id else None
    if _stato_scelta(rec, struttura_id, gia_scelta) == 'fatta':
        return []
    if rec['tipo_import'] != 'inventario' or len(divisioni) <= 1:
        return []
    return divisioni


def applica_scelta(import_id: int, utente_id: int, struttura_id: int,
                   divisione_id: int | None, *, adesso: datetime | None = None) -> None:
    """Porta un import Telegram nella struttura e divisione scelte dal mittente.

    Import da assegnare: come l'assegnazione del superadmin (file spostato,
    log). Inventario in attesa della divisione: la divisione nel record. La
    stessa scelta ripetuta su un import ancora fermo non fa nulla. Il
    riconoscimento salvato diventa quello scelto, `scelta_mittente` vero: la
    `rianalizza` che segue puo' confermare da sola. Solleva SceltaNonValida.
    """
    from models import transazione

    rec, divisioni = _controlla_scelta(import_id, utente_id, struttura_id, adesso)
    divisione_id = _divisione_scelta(rec, divisioni, divisione_id)
    stato = _stato_scelta(rec, struttura_id, divisione_id)
    if stato == 'fatta':
        return

    if stato == 'assegna':
        try:
            assegna_struttura(import_id, struttura_id, divisione_id, attore_id=utente_id)
        except AssegnazioneRifiutata:
            raise _non_valida() from None
        # Seconda scrittura: un arresto qui lascia l'import assegnato e senza
        # `scelta_mittente`, cioe' al superadmin, come uno assegnato da lui.
        execute("UPDATE import_history SET riconoscimento = ? "
                "WHERE id = ? AND struttura_id = ?",
                (_riconoscimento_scelto(rec, struttura_id, divisione_id), import_id,
                 struttura_id))
        return

    # 'divisione': record, riconoscimento e log insieme.
    nome_d = next(n for d, n in divisioni if d == divisione_id)
    with transazione():
        cur = execute(
            "UPDATE import_history SET divisione_id = ?, errori_dettaglio = ?, "
            "riconoscimento = ? WHERE id = ? AND struttura_id = ? AND divisione_id IS NULL "
            "AND stato = 'pending' AND errori_dettaglio = ?",
            (divisione_id, _NOTA_DIVISIONE_SCELTA,
             _riconoscimento_scelto(rec, struttura_id, divisione_id), import_id,
             struttura_id, NOTA_ATTESA_DIVISIONE))
        if cur.rowcount != 1:
            raise _non_valida()
        log_attivita(utente_id, 'import_assegnato', 'import_history', import_id,
                     f"{rec['filename']}: divisione {nome_d} scelta dal mittente",
                     struttura_id=struttura_id)


def rianalizza(import_id: int, ctx: ContestoMessaggio) -> VoceFile:
    """L'analisi di un import fermo dopo la scelta del mittente, poi l'esito.

    Le regole di avvio sono quelle del pulsante dell'anteprima
    (`_riserva_analisi`); la decisione dopo l'analisi e' quella di un file
    appena arrivato (`_decidi`): con struttura e divisione scelte e nessuna
    anomalia l'import si conferma da solo. IA della struttura non pronta =>
    voce 'da_confermare' con il motivo, record invariato. Solleva CodaPiena
    (record ancora fermo) e SceltaNonValida: import non piu' fermo o non
    scelto da `ctx.mittente`, oppure gli stessi controlli di `applica_scelta`
    (mittente ammesso, perimetro, 24 ore, divisione attiva) non passano piu'.
    """
    rec = query_one("SELECT * FROM import_history WHERE id = ?", (import_id,))
    if rec is None or rec['imported_by'] != ctx.mittente.id or rec['struttura_id'] is None:
        raise _non_valida()
    # Gli stessi controlli della scelta, riletti dal DB e non dal contesto: fra
    # la scelta e questa analisi (coda piena, riavvio) il mittente puo' essere
    # stato disattivato o tolto dalla struttura, o la divisione disattivata.
    _, divisioni = _controlla_scelta(import_id, ctx.mittente.id, rec['struttura_id'], None)
    ric = Riconoscimento.da_json(rec['riconoscimento'])
    if (not ric.scelta_mittente or not fermo_prima_dell_analisi(rec)
            or (rec['divisione_id'] is not None
                and rec['divisione_id'] not in {d for d, _ in divisioni})):
        raise _non_valida()

    filename, sid, did = rec['filename'], rec['struttura_id'], rec['divisione_id']

    def ferma(nota):
        nome_s, nome_d = _nomi(sid, did)
        return VoceFile(filename, 'da_confermare', import_id=import_id,
                        tipo=rec['tipo_import'], struttura_nome=nome_s, divisione_nome=nome_d,
                        motivo=ric.motivo, nota=nota, hash_sha256=rec['hash_sha256'],
                        scelta_mittente=True)

    cfg, motivo = _riserva_analisi(rec, ctx.app_config)
    if cfg is None:
        if motivo == MESSAGGIO_CODA_PIENA:
            raise CodaPiena(f"Nessuno slot di analisi libero per {filename}")
        if motivo is None:
            raise _non_valida()
        return ferma(motivo)

    try:
        # Tutto dopo la prenotazione sta qui: un record senza filepath non
        # deve lasciare lo slot occupato e il record 'processing'.
        filepath = os.path.join(ctx.uploads_path, rec['filepath'])
        ext = rec['tipo_documento'] or allegati.estensione(filename)
        # Con il principale l'analisi ha la sua riga d'uso: il riconoscimento
        # e' gia' stato registrato quando il file e' arrivato.
        _esegui_analisi(import_id, filepath, os.path.basename(filepath), ext, filename,
                        sid, did, ctx, cfg, ai_service.UsoIA(), ric.tipo)
    except Exception:
        # L'analisi non e' partita (le sue eccezioni le gestisce
        # _run_import_async): il record torna fermo, con il motivo, invece di
        # restare 'processing' per sempre. Come avvia_analisi_email.
        logger.exception("Nuova analisi dell'import %s non avviata", import_id)
        execute("UPDATE import_history SET stato = 'pending', errori_dettaglio = ? "
                "WHERE id = ? AND stato = 'processing'", (MESSAGGIO_AVVIO_FALLITO, import_id))
        return ferma(MESSAGGIO_AVVIO_FALLITO)
    finally:
        coda_import.rilascia(sid)

    voce = _decidi(import_id, filename, ext, ric, ctx, cfg, _scansionato(filepath, ext),
                   set())
    voce.hash_sha256 = rec['hash_sha256']
    voce.scelta_mittente = True
    altri, incompleto = _inventari_vicini(rec)
    if not incompleto:
        segnala_assenti([voce], ctx.db_path, altri)
    return voce


# Inventari non ancora analizzati: l'unione della divisione e' incompleta.
_STATI_NON_ANALIZZATI = ('pending', 'processing', 'failed')


def _inventari_vicini(rec):
    """(altri inventari, incompleto) per gli assenti di un inventario scelto.

    Il record non sa da quale invio Telegram e' nato (nessuna colonna lo
    registra, e un riavvio svuota la memoria del bot): l'invio si approssima
    con gli inventari Telegram dello stesso mittente nati da SCADENZA_SCELTA
    prima di questo in poi (i file di un invio nascono in qualunque ordine).
    Scelta prudente: l'unione puo' includere un inventario di un invio vicino,
    e allora la segnalazione dice meno, mai un "non trovato" in piu'.

    - altri: quelli della stessa struttura e divisione, analizzati e non
      annullati, che contano nell'unione;
    - incompleto: c'e' un inventario non ancora analizzato (da assegnare, in
      attesa della divisione o di un'analisi, fallito) che potrebbe essere
      della stessa divisione: niente segnalazione, come in `segnala_assenti`.
    """
    if rec['tipo_import'] != 'inventario' or rec['divisione_id'] is None:
        return [], False
    try:
        nato = datetime.strptime(rec['created_at'], _FORMATO_DATA)
    except (TypeError, ValueError):
        return [], True
    dal = (nato - SCADENZA_SCELTA).strftime(_FORMATO_DATA)
    sid, did = rec['struttura_id'], rec['divisione_id']
    righe = query_all(
        "SELECT id, struttura_id, divisione_id, stato FROM import_history "
        "WHERE canale = 'telegram' AND imported_by = ? AND tipo_import = 'inventario' "
        "AND annullato_il IS NULL AND id != ? AND created_at >= ?",
        (rec['imported_by'], rec['id'], dal))
    altri, incompleto = [], False
    for r in righe:
        if r['struttura_id'] is None:
            incompleto = incompleto or r['stato'] in _STATI_NON_ANALIZZATI
        elif r['struttura_id'] != sid or r['divisione_id'] not in (None, did):
            continue
        elif r['stato'] == 'completed' and r['divisione_id'] == did:
            altri.append(r['id'])
        elif r['stato'] in _STATI_NON_ANALIZZATI:
            incompleto = True
    return altri, incompleto


# ---------------------------------------------------------------------------
# Verifiche in attesa dell'inventario
# ---------------------------------------------------------------------------

_FORMATO_DATA = '%Y-%m-%d %H:%M:%S'
_NOTA_ATTESA_SCADUTA = "Inventario non arrivato entro 24 ore: da confermare"


def _inventario_arrivato(rec):
    """Un inventario confermato, non annullato, della stessa struttura e divisione."""
    return query_one(
        "SELECT 1 FROM import_history WHERE tipo_import = 'inventario' "
        "AND struttura_id = ? AND divisione_id = ? AND completed_at IS NOT NULL "
        "AND completed_at >= ? AND annullato_il IS NULL AND righe_importate > 0",
        (rec['struttura_id'], rec['divisione_id'], rec['created_at'])) is not None


def _in_anteprima(rec, nota, ric):
    """Chiude l'attesa: l'import resta da confermare a mano, senza scadenza.

    Solo se l'import e' ancora in attesa: dopo una conferma riuscita seguita
    da un errore (la scadenza passa da _scadenza_dopo_errore) non si riscrive
    un import gia' confermato e non parte un riepilogo "da confermare".
    Restituisce None in quel caso.
    """
    chiusa = execute(
        "UPDATE import_history SET stato = 'completed', attesa_inventario_fino = NULL, "
        "errori_dettaglio = ? WHERE id = ? AND stato = 'pending' AND completed_at IS NULL",
        (nota, rec['id'])).rowcount == 1
    if not chiusa:
        return None
    log_attivita(None, 'import_attesa_chiusa', 'import_history', rec['id'], nota,
                 struttura_id=rec['struttura_id'])
    try:
        fresco = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
        anomalie = [x.testo for x in anomalie_bloccanti(fresco, ric)]
    except Exception as e:
        # L'attesa e' gia' chiusa: il riepilogo parte comunque, senza anomalie.
        logger.error("Anomalie dell'import %s non calcolate: %s", rec['id'],
                     type(e).__name__)
        anomalie = []
    return VoceFile(rec['filename'], 'da_confermare', import_id=rec['id'],
                    tipo=rec['tipo_import'], motivo=ric.motivo, nota=nota,
                    anomalie=anomalie)


def _risolvi_attesa(rec, conn, app_config, limite):
    """La voce di riepilogo se l'attesa si chiude, None se continua."""
    import import_bp

    ric = Riconoscimento.da_json(rec['riconoscimento'])
    sid, did = rec['struttura_id'], rec['divisione_id']
    motivo_stop = None

    if _inventario_arrivato(rec):
        riga = query_one("SELECT email FROM utenti WHERE id = ?", (rec['imported_by'],))
        mittente = trova_mittente(conn, riga['email'] if riga else None)
        if mittente is None:
            motivo_stop = "Mittente non più ammesso a importare: da confermare"
        elif sid not in [s.id for s in perimetro(
                conn, mittente, sid if app_config.get('single_struttura') else None)]:
            motivo_stop = "Struttura non più nel perimetro del mittente: da confermare"
        else:
            import_bp.riabbina_anteprima(rec['id'], sid)
            rec = query_one("SELECT * FROM import_history WHERE id = ?", (rec['id'],))
            if not anomalie_bloccanti(rec, ric):
                esecutore = Esecutore(mittente.id, mittente.ruolo, sid)
                try:
                    esito = conferma(rec, esecutore,
                                     uploads_path=current_app.config['UPLOADS_PATH'])
                except ImportNonEseguibile as e:
                    motivo_stop = str(e)
                else:
                    return _voce_importato(rec['filename'], rec['id'], rec['tipo_import'],
                                           sid, did, ric.motivo, esito)

    if motivo_stop:
        return _in_anteprima(rec, motivo_stop, ric)
    if rec['attesa_inventario_fino'] <= limite:
        return _in_anteprima(rec, _NOTA_ATTESA_SCADUTA, ric)
    return None


def _scadenza_dopo_errore(rec, limite):
    """Un errore che si ripete a ogni giro non deve saltare anche la scadenza.

    Passate le 24 ore l'import va comunque in anteprima, una volta sola (poi
    non e' piu' in attesa), e parte il riepilogo "da confermare".
    """
    if rec['attesa_inventario_fino'] > limite:
        return None
    try:
        return _in_anteprima(rec, _NOTA_ATTESA_SCADUTA,
                             Riconoscimento.da_json(rec['riconoscimento']))
    except Exception as e:
        logger.error("Attesa scaduta dell'import %s non chiusa: %s",
                     rec['id'], type(e).__name__)
        return None


def controlla_attese(app_config: dict, adesso: datetime | None = None) -> list[RiepilogoMessaggio]:
    """Riprende le verifiche in attesa dell'inventario (richiede il contesto app).

    `adesso` e' UTC senza fuso, come le date del database. Per ogni attesa che
    si chiude, confermata o passata in anteprima, parte un riepilogo ai
    superadmin (senza conferma al mittente); le altre non producono nulla.
    """
    adesso = adesso or datetime.now(timezone.utc).replace(tzinfo=None)
    limite = adesso.strftime(_FORMATO_DATA)
    attese = query_all(
        "SELECT * FROM import_history WHERE stato = 'pending' "
        "AND attesa_inventario_fino IS NOT NULL AND completed_at IS NULL ORDER BY id")
    riepiloghi = []
    if not attese:
        return riepiloghi
    conn = sqlite3.connect(current_app.config['DATABASE_PATH'], timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        for rec in attese:
            try:
                voce = _risolvi_attesa(rec, conn, app_config, limite)
            except Exception as e:
                logger.error("Attesa dell'import %s non controllata: %s",
                             rec['id'], type(e).__name__)
                voce = _scadenza_dopo_errore(rec, limite)
            if voce is None:
                continue
            mittente = trova_mittente(conn, rec['email_from'])
            r = RiepilogoMessaggio(
                rec['email_from'] or '', (mittente.nome or None) if mittente else None,
                rec['email_subject'] or '(nessun oggetto)', rec['created_at'] or '', [voce],
                canale=rec['canale'])
            invia_riepiloghi(app_config, conn, r, None)
            riepiloghi.append(r)
    finally:
        conn.close()
    return riepiloghi
