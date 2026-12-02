"""
MedInventory - Anomalie bloccanti e conferma automatica di un import.

Un import che arriva dalla posta si conferma da solo solo se nulla in esso
richiede un occhio umano. `anomalie_bloccanti` elenca cio' che lo impedisce,
senza scrivere nulla; `conferma` esegue tutte le righe `pending` e chiude
l'import come automatico.

Richiede un contesto applicativo (database), mai `g` ne' `request`.
"""

import json
from dataclasses import dataclass

from models import query_all, query_one
from import_esecuzione import chiudi_import, esegui_import
from validazione_dominio import (valida_apparecchio, valida_manutenzione,
                                 valida_verifica, messaggio_errori)

# Righe di verbale o verifica senza apparecchio abbinato tollerate prima di
# parlare di anomalia: zero, ogni matricola sconosciuta va guardata.
SOGLIA_NON_ABBINATE = 0

_MAX_MATRICOLE_ELENCATE = 20


@dataclass(frozen=True)
class Anomalia:
    codice: str
    testo: str


def _righe_pending(import_id):
    return query_all(
        "SELECT * FROM import_preview WHERE import_id = ? AND stato = 'pending' ORDER BY id",
        (import_id,))


def _errori_riga(tipo, dati, con_match):
    if tipo == 'inventario':
        _, errori = valida_apparecchio(dati, richiedi_identificativi=not con_match)
    elif tipo == 'verbale_manutenzione':
        _, errori = valida_manutenzione(dati)
    elif tipo == 'verifica_elettrica':
        _, errori = valida_verifica(dati)
    else:
        errori = [f"Tipo import non riconosciuto: {tipo}"]
    return errori


def anomalie_bloccanti(import_rec, riconoscimento, *, pdf_non_verificato=False):
    """Le anomalie che impediscono la conferma automatica (lista vuota: via libera).

    "Abbinamento incerto": riga CON apparecchio abbinato e confidenza < 1.0,
    oppure riga con `_match_ambiguo`. Una riga senza abbinamento non e' incerta:
    in un inventario e' una scheda nuova, in un verbale o una verifica e' una
    matricola non abbinata (anomalia a se').
    """
    anomalie = []
    if import_rec.get('stato') == 'failed':
        anomalie.append(Anomalia('analisi_fallita',
                                 "L'analisi dell'import e' fallita o e' incompleta."))
    if not riconoscimento.struttura_alta():
        anomalie.append(Anomalia('sicurezza_struttura',
                                 "Struttura non riconosciuta con sicurezza alta."))
    struttura_import = import_rec.get('struttura_id')
    divisione_import = import_rec.get('divisione_id')
    if divisione_import is None or riconoscimento.sicurezza_divisione != 'alta':
        anomalie.append(Anomalia('sicurezza_divisione',
                                 "Divisione non riconosciuta con sicurezza alta."))
    if (struttura_import != riconoscimento.struttura_id
            or (divisione_import is not None
                and divisione_import != riconoscimento.divisione_id)):
        anomalie.append(Anomalia('riconoscimento_incoerente',
                                 "Struttura o divisione dell'import diverse da quelle riconosciute."))

    righe = _righe_pending(import_rec['id'])
    if not righe:
        anomalie.append(Anomalia('nessuna_riga', "Nessuna riga da importare."))
        return anomalie

    tipo = import_rec['tipo_import']
    errori_analisi = 0
    non_valide = []
    non_abbinate = []
    altra_divisione = 0
    incerte = 0

    for riga in righe:
        try:
            dati = json.loads(riga['dati_estratti'] or '{}')
        except ValueError:
            dati = None
        if not isinstance(dati, dict) or dati.get('_errore'):
            errori_analisi += 1
            continue

        match_id = riga['apparecchio_match_id']
        errori = _errori_riga(tipo, dati, bool(match_id))
        if errori:
            non_valide.append(f"riga {riga['riga_numero']}: {messaggio_errori(errori)}")

        if match_id:
            scheda = query_one(
                "SELECT divisione_id, struttura_id FROM apparecchi WHERE id = ?", (match_id,))
            if (not scheda or scheda['struttura_id'] != struttura_import
                    or (divisione_import is not None
                        and scheda['divisione_id'] != divisione_import)):
                altra_divisione += 1
            if (riga['match_confidence'] or 0) < 1.0:
                incerte += 1
        elif dati.get('_match_ambiguo'):
            incerte += 1
        elif tipo != 'inventario':
            non_abbinate.append((dati.get('matricola') or '').strip() or '(senza matricola)')

    if errori_analisi:
        anomalie.append(Anomalia('errori_analisi',
                                 f"{errori_analisi} righe con errore di analisi."))
    if non_valide:
        anomalie.append(Anomalia('righe_non_valide', "Righe non valide: " + "; ".join(non_valide)))
    if pdf_non_verificato:
        anomalie.append(Anomalia('pdf_non_verificato',
                                 "Il PDF non e' stato verificato contro il testo estratto."))
    if len(non_abbinate) > SOGLIA_NON_ABBINATE:
        elenco = ", ".join(non_abbinate[:_MAX_MATRICOLE_ELENCATE])
        if len(non_abbinate) > _MAX_MATRICOLE_ELENCATE:
            elenco += f" e altre {len(non_abbinate) - _MAX_MATRICOLE_ELENCATE}"
        anomalie.append(Anomalia('matricole_non_abbinate',
                                 f"Matricole senza apparecchio: {elenco}."))
    if altra_divisione:
        anomalie.append(Anomalia('apparecchio_altra_divisione',
                                 f"{altra_divisione} righe abbinate a un apparecchio "
                                 "di un'altra divisione."))
    if incerte:
        anomalie.append(Anomalia('abbinamento_incerto',
                                 f"{incerte} righe con abbinamento incerto."))
    return anomalie


def solo_matricole_mancanti(anomalie):
    """True se l'unico ostacolo sono matricole senza apparecchio."""
    return bool(anomalie) and {a.codice for a in anomalie} == {'matricole_non_abbinate'}


def conferma(import_rec, esecutore, *, uploads_path):
    """Esegue tutte le righe `pending` e chiude l'import come automatico."""
    ids = [r['id'] for r in _righe_pending(import_rec['id'])]
    esito = esegui_import(import_rec, ids, esecutore, uploads_path=uploads_path)
    chiudi_import(import_rec, esito, esecutore, automatica=True)
    return esito
