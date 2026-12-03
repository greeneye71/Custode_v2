"""
MedInventory - Esecuzione di un import gia' analizzato.

Fino alla 2.9.x la conferma di un import viveva dentro la rotta
`/import/<id>/esegui` e leggeva chi esegue da `g`, le scelte manuali da
`request.form`. Dalla 3.0.0 lo stesso import puo' essere confermato anche dal
flusso della posta e dallo scheduler, dove una richiesta non esiste: chi
esegue arriva qui come `Esecutore`, le scelte fatte a mano come `Scelte`.

Richiede un contesto applicativo (database, configurazione), mai `g` ne'
`request`. Ogni riga inserita porta l'`import_id` da cui nasce: e' la base
per riconoscere, e annullare, cio' che un import ha scritto.
"""

import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from models import (query_one, execute, log_attivita, upload_subdir, transazione,
                    apparecchio_nel_perimetro, divisione_nel_perimetro)
from validazione_dominio import (valida_apparecchio, valida_manutenzione,
                                 valida_verifica, messaggio_errori)

logger = logging.getLogger('medinventory.import')

DOC_TYPE_LABELS = {
    'inventario': 'Inventario',
    'verbale_manutenzione': 'Verbale di Manutenzione',
    'verifica_elettrica': 'Verifica di Sicurezza Elettrica',
}


@dataclass(frozen=True)
class Esecutore:
    """Chi esegue l'import, e quindi il perimetro in cui puo' scrivere."""
    utente_id: int
    ruolo: str
    struttura_id: int | None
    divisioni_ids: tuple[int, ...] = ()
    ip: str | None = None


@dataclass
class Scelte:
    """Le scelte fatte a mano nell'anteprima.

    `apparecchio`: riga -> apparecchio scelto. Un valore falsy (0) vuol dire
    "scelta presente ma non valida": la riga resta senza apparecchio, non
    ricade sul match automatico (come con il form fino alla 2.9.x).
    `crea_nuovo`: riga -> {'marca','modello','matricola','descrizione','divisione_id'}.
    """
    apparecchio: dict[int, int] = field(default_factory=dict)
    crea_nuovo: dict[int, dict] = field(default_factory=dict)


@dataclass
class EsitoEsecuzione:
    importate: int = 0
    errori: int = 0
    apparecchi_inseriti: list[int] = field(default_factory=list)
    apparecchi_aggiornati: list[int] = field(default_factory=list)
    apparecchi_invariati: list[int] = field(default_factory=list)
    verifiche_inserite: list[int] = field(default_factory=list)
    manutenzioni_inserite: list[int] = field(default_factory=list)


class ImportNonEseguibile(ValueError):
    """L'import non si puo' eseguire: fuori perimetro, gia' confermato o annullato."""


def _verifica_eseguibile(import_rec, esecutore):
    """Rifiuta, prima di qualunque scrittura, un import che non va eseguito.

    Lo stato si rilegge dal database e non dal dizionario del chiamante: un
    secondo POST, o una conferma automatica arrivata nel frattempo, non
    devono duplicare le righe ne' azzerare conferma_automatica e la finestra
    di annullamento.
    """
    attuale = query_one(
        "SELECT struttura_id, completed_at, annullato_il FROM import_history WHERE id = ?",
        (import_rec['id'],)
    )
    if not attuale:
        raise ImportNonEseguibile("Import non trovato.")
    if attuale['struttura_id'] is None:
        raise ImportNonEseguibile("Import senza struttura: va prima assegnato a una struttura.")
    if esecutore.struttura_id != attuale['struttura_id']:
        raise ImportNonEseguibile("Import di un'altra struttura: esecuzione non consentita.")
    if attuale['annullato_il']:
        raise ImportNonEseguibile("Import annullato: non si puo' eseguire.")
    if attuale['completed_at']:
        raise ImportNonEseguibile("Import gia' confermato.")


def esegui_import(import_rec, righe_ids, esecutore, scelte=None, *, uploads_path):
    """Scrive le righe scelte di un import nel perimetro dell'esecutore.

    Solleva ImportNonEseguibile (sottoclasse di ValueError) per un import
    senza struttura, di una struttura diversa da quella dell'esecutore, gia'
    confermato o annullato; ValueError per un `tipo_import` sconosciuto.
    In entrambi i casi non scrive nulla.
    """
    _verifica_eseguibile(import_rec, esecutore)
    scelte = scelte or Scelte()
    tipo = import_rec['tipo_import']
    if tipo == 'inventario':
        funzione = _esegui_inventario
    elif tipo == 'verbale_manutenzione':
        funzione = _esegui_verbali
    elif tipo == 'verifica_elettrica':
        funzione = _esegui_verifiche
    else:
        raise ValueError(f'Tipo import non riconosciuto: {tipo}')
    esito = EsitoEsecuzione()
    funzione(import_rec, righe_ids, esecutore, scelte, uploads_path, esito)
    return esito


def chiudi_import(import_rec, esito, esecutore, *, automatica=False):
    """Segna l'import come confermato e ne lascia traccia nel registro.

    M03: chiusura dell'import e riga di registro insieme. Un import segnato
    'completed' di cui il registro non sa nulla e' l'unica traccia che resta
    all'operatore quando qualcosa va storto.

    Chiude solo un import ancora aperto: la seconda di due conferme
    simultanee non riscrive conteggi, ora e conferma_automatica della prima.
    Restituisce False se l'import era gia' chiuso.
    """
    tipo = import_rec['tipo_import']
    with transazione():
        chiuso = execute(
            """UPDATE import_history SET
           stato = 'completed', righe_importate = ?, righe_errori = ?,
           completed_at = datetime('now'), attesa_inventario_fino = NULL,
           conferma_automatica = ?
           WHERE id = ? AND completed_at IS NULL""",
            (esito.importate, esito.errori, 1 if automatica else 0, import_rec['id'])
        ).rowcount == 1
        if not chiuso:
            return False
        log_attivita(esecutore.utente_id,
                     'import_automatico' if automatica else 'import_esecuzione',
                     'import_history', import_rec['id'],
                     f"{DOC_TYPE_LABELS.get(tipo, tipo)}: {esito.importate} importati, "
                     f"{esito.errori} errori",
                     esecutore.ip, struttura_id=import_rec['struttura_id'])
    return True


def _rimuovi_file_copiati(percorsi):
    """M03: il rollback annulla le righe, non i file gia' copiati su disco.

    Ripulisce gli allegati della riga fallita: senza questo la cartella dei
    verbali si riempirebbe di documenti che nessun record cita piu'.
    """
    for percorso in percorsi:
        try:
            os.remove(percorso)
        except OSError:
            logger.warning(
                "Allegato di import non rimosso dopo il rollback: %s", percorso)


def _apparecchio_nel_perimetro(apparecchio_id, esecutore):
    return apparecchio_nel_perimetro(apparecchio_id, esecutore.struttura_id,
                                     esecutore.ruolo, esecutore.divisioni_ids)


def _divisione_nel_perimetro(divisione_id, esecutore):
    return divisione_nel_perimetro(divisione_id, esecutore.struttura_id,
                                   esecutore.ruolo, esecutore.divisioni_ids)


def _apparecchio_della_riga(row, row_id, esecutore, scelte):
    """Apparecchio scelto a mano, o in mancanza il match automatico.

    Entrambi vanno riverificati nel perimetro di chi esegue: la scelta arriva
    da un form, il match dall'analisi in background. Senza questo controllo un
    apparecchio_match_id di un'altra struttura (es. perche' il thread di
    analisi aveva perso il filtro di struttura) passerebbe senza che nessuno
    lo controlli.
    """
    if row_id in scelte.apparecchio:
        apparecchio_id = scelte.apparecchio[row_id] or None
    else:
        apparecchio_id = row['apparecchio_match_id']
    if apparecchio_id and not _apparecchio_nel_perimetro(apparecchio_id, esecutore):
        apparecchio_id = None
    return apparecchio_id


def _copia_pagina(data, uploads_path, sottocartella, struttura_id, batch_ts, idx, copiati):
    """Copia il PDF della pagina tra gli allegati; restituisce il percorso relativo."""
    page_file = data.get('_page_file')
    if not page_file:
        return None
    src = os.path.join(uploads_path, page_file)
    if not os.path.exists(src):
        return None
    cartella, prefisso = upload_subdir(sottocartella, struttura_id, uploads_base=uploads_path)
    dest_name = f"{batch_ts}_{idx}_{os.path.basename(page_file)}"
    dest = os.path.join(cartella, dest_name)
    shutil.copy2(src, dest)
    copiati.append(dest)
    return f"{prefisso}/{dest_name}"


def _prendi_riga(row_id):
    """Prende in carico una riga `pending`, dentro la transazione della riga.

    E' la prima scrittura della transazione: due conferme dello stesso import
    che hanno superato entrambe _verifica_eseguibile si serializzano qui, e
    la seconda trova la riga gia' presa e la salta invece di riscriverla.
    Se la transazione fallisce, il rollback la rimette `pending` e il ramo
    d'errore la segna `rejected`.
    """
    return execute(
        "UPDATE import_preview SET stato = 'imported' WHERE id = ? AND stato = 'pending'",
        (row_id,)
    ).rowcount == 1


def _rifiuta(row_id, nota):
    execute("UPDATE import_preview SET stato = 'rejected', note_revisione = ? WHERE id = ?",
            (nota, row_id))


# Colonne che l'inventario completa su una scheda esistente. True: il valore
# del documento vince (COALESCE(?, colonna)); False: resta quello della scheda
# se presente (COALESCE(colonna, ?)).
_COLONNE_AGGIORNABILI = (
    ('descrizione', False),
    ('anno_fabbricazione', False),
    ('classificazione', False),
    ('ubicazione', True),
    ('fornitore', True),
    ('codice_fornitore', False),
    ('garanzia_scadenza', False),
    ('contratto_manutenzione', False),
    ('note', True),
)


def _scheda_cambierebbe(scheda, data):
    """True se l'UPDATE dell'inventario cambierebbe almeno una colonna."""
    for colonna, vince_il_documento in _COLONNE_AGGIORNABILI:
        attuale = scheda.get(colonna)
        nuovo = data.get(colonna)
        if vince_il_documento:
            dopo = nuovo if nuovo is not None else attuale
        else:
            dopo = attuale if attuale is not None else nuovo
        if dopo != attuale:
            return True
    return False


def _esegui_inventario(import_rec, righe_ids, esecutore, scelte, uploads_path, esito):
    """Insert/update apparecchi from inventory import."""
    import_id = import_rec['id']
    for row_id in righe_ids:
        row = query_one("SELECT * FROM import_preview WHERE id = ? AND import_id = ?",
                        (row_id, import_id))
        if not row:
            continue
        inserito = aggiornato = invariato = None
        try:
            # M03: la scheda e lo stato della riga di anteprima si scrivono
            # insieme. Fuori transazione un errore lascerebbe l'apparecchio
            # inserito e la riga ancora "da importare", pronta a duplicarlo
            # al tentativo successivo.
            with transazione():
                if not _prendi_riga(row_id):
                    continue
                data = json.loads(row['dati_estratti'])
                if row['apparecchio_match_id']:
                    # Il match nasce nel thread di analisi: prima di riscrivere la
                    # scheda va riverificato nel perimetro di chi esegue l'import,
                    # struttura e divisione comprese.
                    scheda = _apparecchio_nel_perimetro(row['apparecchio_match_id'], esecutore)
                    if not scheda:
                        raise ValueError("Apparecchio abbinato non accessibile")
                    # M14: stessi controlli del form anche qui. Marca, modello e
                    # matricola non vengono riscritti su una scheda esistente,
                    # quindi in questo ramo non sono obbligatori.
                    data, errori = valida_apparecchio(data, richiedi_identificativi=False)
                    if errori:
                        raise ValueError(messaggio_errori(errori))
                    if not _scheda_cambierebbe(scheda, data):
                        # Nessuna colonna cambia: niente UPDATE, cosi' la scheda
                        # non risulta modificata (updated_by resta com'era).
                        invariato = scheda['id']
                    else:
                        execute(
                            """UPDATE apparecchi SET
                               descrizione = COALESCE(descrizione, ?),
                               anno_fabbricazione = COALESCE(anno_fabbricazione, ?),
                               classificazione = COALESCE(classificazione, ?),
                               ubicazione = COALESCE(?, ubicazione),
                               fornitore = COALESCE(?, fornitore),
                               codice_fornitore = COALESCE(codice_fornitore, ?),
                               garanzia_scadenza = COALESCE(garanzia_scadenza, ?),
                               contratto_manutenzione = COALESCE(contratto_manutenzione, ?),
                               note = COALESCE(?, note),
                               updated_by = ?, updated_at = datetime('now')
                               WHERE id = ?""",
                            (data.get('descrizione'), data.get('anno_fabbricazione'),
                             data.get('classificazione'),
                             data.get('ubicazione'), data.get('fornitore'),
                             data.get('codice_fornitore'), data.get('garanzia_scadenza'),
                             data.get('contratto_manutenzione'),
                             data.get('note'), esecutore.utente_id, scheda['id'])
                        )
                        aggiornato = scheda['id']
                else:
                    # La divisione di destinazione e' quella dichiarata nell'import:
                    # va convalidata contro il perimetro di chi esegue, non contro
                    # la sola struttura, altrimenti si crea una scheda in un
                    # reparto non assegnato.
                    div_row = _divisione_nel_perimetro(import_rec['divisione_id'], esecutore)
                    if not div_row:
                        raise ValueError("Divisione di destinazione non accessibile")
                    # M14: marca, modello e matricola obbligatori come nel form;
                    # date e anno passano dalla stessa normalizzazione.
                    data, errori = valida_apparecchio(data)
                    if errori:
                        raise ValueError(messaggio_errori(errori))
                    # struttura_id dell'esecutore (authoritative); fallback alla
                    # divisione solo per il superadmin che non impersona nessuno.
                    imp_struttura_id = esecutore.struttura_id or div_row['struttura_id']
                    cur = execute(
                        """INSERT INTO apparecchi
                           (divisione_id, struttura_id, matricola, descrizione, numero_inventario,
                            marca, modello, anno_fabbricazione, classificazione,
                            ubicazione, fornitore, codice_fornitore, garanzia_scadenza,
                            contratto_manutenzione, ip_address, note, created_by, import_id)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (import_rec['divisione_id'],
                         imp_struttura_id,
                         data.get('matricola'),
                         data.get('descrizione'),
                         data.get('numero_inventario'),
                         data.get('marca'),
                         data.get('modello'),
                         data.get('anno_fabbricazione'),
                         data.get('classificazione'),
                         data.get('ubicazione'),
                         data.get('fornitore'),
                         data.get('codice_fornitore'),
                         data.get('garanzia_scadenza'),
                         data.get('contratto_manutenzione'),
                         data.get('ip_address'),
                         data.get('note'),
                         esecutore.utente_id,
                         import_id)
                    )
                    inserito = cur.lastrowid
                execute("UPDATE import_preview SET stato = 'imported' WHERE id = ?", (row_id,))
            esito.importate += 1
            if inserito:
                esito.apparecchi_inseriti.append(inserito)
            if aggiornato:
                esito.apparecchi_aggiornati.append(aggiornato)
            if invariato:
                esito.apparecchi_invariati.append(invariato)
        except Exception as e:
            _rifiuta(row_id, str(e))
            esito.errori += 1


def _esegui_verbali(import_rec, righe_ids, esecutore, scelte, uploads_path, esito):
    """Insert manutenzioni from verbale import. Copies page PDF as verbale."""
    import_id = import_rec['id']
    batch_ts = int(time.time())

    for idx, row_id in enumerate(righe_ids):
        row = query_one("SELECT * FROM import_preview WHERE id = ? AND import_id = ?",
                        (row_id, import_id))
        if not row:
            continue
        copiati = []
        try:
            # M03: manutenzione e stato della riga in una sola transazione;
            # gli allegati gia' copiati vengono rimossi a mano nel except,
            # perche' il rollback non tocca il disco.
            with transazione():
                if not _prendi_riga(row_id):
                    continue
                data = json.loads(row['dati_estratti'])

                # Bug K: skip error items produced during page analysis
                if data.get('_errore'):
                    _rifiuta(row_id, 'Errore analisi pagina')
                    esito.errori += 1
                    continue

                # M14: validazione di dominio condivisa con il form, prima di
                # copiare allegati o di toccare il database.
                data, errori = valida_manutenzione(data)
                if errori:
                    raise ValueError(messaggio_errori(errori))

                # Apparecchio: scelta manuale o match AI, entrambi riverificati.
                apparecchio_id = _apparecchio_della_riga(row, row_id, esecutore, scelte)
                if not apparecchio_id:
                    _rifiuta(row_id, 'Nessun apparecchio associato')
                    esito.errori += 1
                    continue

                verbale_path = _copia_pagina(data, uploads_path, 'verbali',
                                             import_rec.get('struttura_id'),
                                             batch_ts, idx, copiati)

                cur = execute(
                    """INSERT INTO manutenzioni
                       (apparecchio_id, tipo, data_intervento, prossima_scadenza,
                        periodicita_giorni, tecnico_ditta, descrizione, esito,
                        costo, verbale_path, created_by, import_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        apparecchio_id,
                        data['tipo'],
                        data['data_intervento'],
                        data['prossima_scadenza'],
                        data['periodicita_giorni'],
                        data.get('tecnico_ditta'),
                        data.get('descrizione'),
                        data.get('esito'),
                        data['costo'],
                        verbale_path,
                        esecutore.utente_id,
                        import_id,
                    )
                )
                inserita = cur.lastrowid
                execute("UPDATE import_preview SET stato = 'imported' WHERE id = ?", (row_id,))
            esito.importate += 1
            esito.manutenzioni_inserite.append(inserita)
        except Exception as e:
            _rimuovi_file_copiati(copiati)
            _rifiuta(row_id, str(e))
            esito.errori += 1


def _esegui_verifiche(import_rec, righe_ids, esecutore, scelte, uploads_path, esito):
    """Insert verifiche from verification import. Copies page PDF as documento."""
    import_id = import_rec['id']
    batch_ts = int(time.time())

    for idx, row_id in enumerate(righe_ids):
        row = query_one("SELECT * FROM import_preview WHERE id = ? AND import_id = ?",
                        (row_id, import_id))
        if not row:
            continue
        copiati = []
        creato = None
        try:
            # M03: verifica, eventuale apparecchio creato al volo e stato
            # della riga sono un'unica scrittura. Prima un errore a meta'
            # poteva lasciare la scheda nuova senza la sua verifica.
            with transazione():
                if not _prendi_riga(row_id):
                    continue
                data = json.loads(row['dati_estratti'])

                # Bug K: skip error items produced during page analysis
                if data.get('_errore'):
                    _rifiuta(row_id, 'Errore analisi pagina')
                    esito.errori += 1
                    continue

                # M14: validazione di dominio condivisa con il form, prima di
                # creare apparecchi o copiare allegati per una riga da scartare.
                # Un esito assente o incomprensibile non diventa piu' 'positivo'.
                data, errori = valida_verifica(data)
                if errori:
                    raise ValueError(messaggio_errori(errori))

                # Risoluzione apparecchio: crea nuovo, scelta manuale, o match AI
                nuovo = scelte.crea_nuovo.get(row_id)
                if nuovo is not None:
                    n_marca = (nuovo.get('marca') or '').strip()
                    n_modello = (nuovo.get('modello') or '').strip()
                    n_matricola = (nuovo.get('matricola') or '').strip()
                    n_descrizione = (nuovo.get('descrizione') or '').strip()
                    n_divisione_id = nuovo.get('divisione_id')

                    if not (n_marca and n_modello and n_matricola and n_divisione_id):
                        raise ValueError(
                            "Marca, modello, matricola e divisione sono obbligatori "
                            "per creare un nuovo apparecchio"
                        )

                    # La divisione arriva dal form: struttura *e* assegnazione.
                    # Il controllo precedente si fermava alla struttura, cosi' un
                    # ruolo 'utente' creava schede in qualunque reparto del tenant.
                    div_check = _divisione_nel_perimetro(n_divisione_id, esecutore)
                    if not div_check or not div_check['attiva']:
                        raise ValueError("Divisione non accessibile")

                    cur = execute(
                        """INSERT INTO apparecchi
                           (divisione_id, struttura_id, matricola, marca, modello, descrizione,
                            created_by, import_id)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (n_divisione_id, div_check['struttura_id'],
                         n_matricola, n_marca, n_modello, n_descrizione or None,
                         esecutore.utente_id, import_id)
                    )
                    apparecchio_id = creato = cur.lastrowid
                    log_attivita(esecutore.utente_id, 'creazione', 'apparecchi', apparecchio_id,
                                 f"Creato da import verifica: {n_marca} {n_modello} ({n_matricola})",
                                 esecutore.ip,
                                 struttura_id=div_check['struttura_id'])
                else:
                    apparecchio_id = _apparecchio_della_riga(row, row_id, esecutore, scelte)

                if not apparecchio_id:
                    _rifiuta(row_id, 'Nessun apparecchio associato')
                    esito.errori += 1
                    continue

                data_verifica = data['data_verifica']
                documento_path = _copia_pagina(data, uploads_path, 'verifiche',
                                               import_rec.get('struttura_id'),
                                               batch_ts, idx, copiati)

                periodicita = data['periodicita_giorni']
                prossima = data['prossima_scadenza']
                if not prossima:
                    try:
                        d = datetime.strptime(data_verifica, '%Y-%m-%d')
                        d += timedelta(days=periodicita)
                        prossima = d.strftime('%Y-%m-%d')
                    except ValueError:
                        pass

                cur = execute(
                    """INSERT INTO verifiche
                       (apparecchio_id, data_verifica, prossima_scadenza,
                        periodicita_giorni, esito, tecnico_ditta, note,
                        documento_path, created_by, import_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        apparecchio_id,
                        data_verifica,
                        prossima,
                        periodicita,
                        data['esito'],
                        data.get('tecnico_ditta'),
                        data.get('note'),
                        documento_path,
                        esecutore.utente_id,
                        import_id,
                    )
                )
                inserita = cur.lastrowid
                execute("UPDATE import_preview SET stato = 'imported' WHERE id = ?", (row_id,))
            esito.importate += 1
            esito.verifiche_inserite.append(inserita)
            if creato:
                esito.apparecchi_inseriti.append(creato)
        except Exception as e:
            _rimuovi_file_copiati(copiati)
            _rifiuta(row_id, str(e))
            esito.errori += 1
