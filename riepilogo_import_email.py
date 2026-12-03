"""Riepilogo degli import da email: al superadmin e, in breve, al mittente.

Senza Flask. Le mail sono solo testo: `motivo`, `dati_letti` e le anomalie
vengono dall'AI e possono contenere testo del documento, quindi non c'e' HTML
da neutralizzare; i valori su una sola riga (nomi di file, indirizzi) vengono
ripuliti dagli a capo perche' non finiscano mai in un header.

La conferma al mittente e' volutamente povera: nome del file, esito e, solo per
i file importati, la struttura. Mai motivo, anomalie, conteggi o nomi di altre
strutture. Unica eccezione (3.0.3): gli apparecchi della divisione non presenti
nell'inventario, che stanno nel perimetro di chi ha spedito il file.
"""
import logging
from dataclasses import dataclass, field
from email.mime.text import MIMEText

import posta
import stato_sistema
from inventario_assenti import righe_testo

logger = logging.getLogger(__name__)

ESITI = ('importato', 'da_confermare', 'in_attesa', 'gia_ricevuto',
         'scartato', 'ignorato', 'fallito', 'rimandato')


@dataclass
class VoceFile:
    filename: str
    esito: str
    import_id: int | None = None
    tipo: str | None = None
    struttura_nome: str | None = None
    divisione_nome: str | None = None
    motivo: str = ''
    conteggi: dict = field(default_factory=dict)
    aggiornati: list[str] = field(default_factory=list)
    anomalie: list[str] = field(default_factory=list)
    nota: str | None = None
    # inventario_assenti.Assenti, solo sulla prima voce di un gruppo di
    # inventari della stessa divisione (3.0.3).
    assenti: object = None
    # 3.1.0. SHA-256 del file, su ogni voce nata da un allegato (anche fallita
    # o rimandata): Telegram la usa per ritentare il file.
    hash_sha256: str | None = None
    # Cosa aspetta il mittente: 'struttura' o 'divisione' (la mail la ignora).
    scelta: str | None = None
    # Destinazione scelta dal mittente invece che dall'IA.
    scelta_mittente: bool = False


@dataclass
class RiepilogoMessaggio:
    mittente: str
    mittente_nome: str | None
    oggetto: str
    ricevuto_il: str
    voci: list[VoceFile]
    rifiutato: bool = False
    canale: str | None = None


def _riga(valore):
    """Un valore su una sola riga."""
    return ' '.join(str(valore or '').split())


_ETICHETTE_CONTEGGI = (('inseriti', 'inseriti'), ('aggiornati', 'aggiornati'),
                       ('gia_presenti', 'già presenti'),
                       ('verifiche', 'verifiche'), ('manutenzioni', 'manutenzioni'))


def conteggi_testo(conteggi):
    """I conteggi non nulli, es. '2 inseriti, 1 aggiornati' (mail e chat)."""
    return ', '.join(f"{conteggi[k]} {testo}" for k, testo in _ETICHETTE_CONTEGGI
                     if conteggi.get(k))


def componi_riepilogo(r):
    """(oggetto, corpo) per il superadmin."""
    mittente = _riga(r.mittente)
    if r.rifiutato:
        oggetto = f"[Custode] Mail rifiutata da {mittente}"
    else:
        importati = sum(1 for v in r.voci if v.esito == 'importato')
        da_confermare = sum(1 for v in r.voci if v.esito == 'da_confermare')
        origine = 'Telegram' if r.canale == 'telegram' else 'email'
        oggetto = (f"[Custode] Import da {origine}: {importati} importati, "
                   f"{da_confermare} da confermare")

    righe = [f"Mittente: {_riga(r.mittente_nome) + ' ' if r.mittente_nome else ''}<{mittente}>",
             'Canale: Telegram' if r.canale == 'telegram' else f"Oggetto: {_riga(r.oggetto)}",
             f"Ricevuta il: {_riga(r.ricevuto_il)}"]
    if r.rifiutato:
        righe += ['', "Il mittente non è autorizzato: nessun file è stato elaborato "
                      "e nessuna risposta gli è stata inviata."]
    for v in r.voci:
        righe += ['', f"File: {_riga(v.filename)}", f"  Esito: {v.esito.replace('_', ' ')}"]
        if v.tipo:
            righe.append(f"  Tipo: {_riga(v.tipo)}")
        if v.struttura_nome:
            dest = _riga(v.struttura_nome)
            if v.divisione_nome:
                dest += f" / {_riga(v.divisione_nome)}"
            righe.append(f"  Destinazione: {dest}")
            if v.scelta_mittente:
                righe.append("  Destinazione scelta dal tecnico")
        if v.motivo:
            righe.append(f"  Motivo: {v.motivo}")
        elenco = conteggi_testo(v.conteggi)
        if elenco:
            righe.append(f"  Conteggi: {elenco}")
        if v.aggiornati:
            righe.append("  Apparecchi aggiornati (non annullabili): "
                         + ', '.join(_riga(m) for m in v.aggiornati))
        for anomalia in v.anomalie:
            righe.append(f"  Anomalia: {anomalia}")
        if v.esito == 'in_attesa' and v.nota:
            righe.append(f"  Scadenza: {_riga(v.nota)}")
        elif v.nota:
            righe.append(f"  Nota: {v.nota}")
        righe += _sezione_assenti(v)
        if v.import_id is not None:
            righe.append(f"  Apri: /import/{int(v.import_id)}/preview")
    return oggetto, '\n'.join(righe) + '\n'


TITOLO_ASSENTI = ("  Apparecchi della divisione non presenti nell'inventario "
                  "(da verificare, nessuno è stato dismesso):")


def _sezione_assenti(v):
    if v.assenti is None or v.assenti.vuota:
        return []
    return [TITOLO_ASSENTI] + righe_testo(v.assenti)


def _stato_per_mittente(v):
    if v.esito == 'importato':
        return f"importato in {_riga(v.struttura_nome)}" if v.struttura_nome else "importato"
    if v.esito in ('da_confermare', 'in_attesa'):
        return "in attesa di revisione"
    if v.esito == 'gia_ricevuto':
        return "già ricevuto"
    return "non elaborato"


def componi_conferma_mittente(r):
    """(oggetto, corpo) per chi ha spedito la mail."""
    oggetto = f"Custode: ricevuti {len(r.voci)} file"
    righe = ["Abbiamo ricevuto la tua mail. Esito per ciascun file:", '']
    for v in r.voci:
        righe.append(f"- {_riga(v.filename)}: {_stato_per_mittente(v)}")
        righe += _sezione_assenti(v)
    return oggetto, '\n'.join(righe) + '\n'


def destinatari_riepilogo(conn, config):
    """Superadmin (o admin in installazione singola) piu' l'indirizzo di sistema."""
    elenco = list(stato_sistema.destinatari(conn, bool(config.get('single_struttura'))))
    extra = config.get('email_import_notifiche')
    if extra:
        elenco.append(extra)
    visti = []
    for indirizzo in elenco:
        indirizzo = str(indirizzo).strip().lower()
        if indirizzo and indirizzo not in visti:
            visti.append(indirizzo)
    return visti


def _spedisci(config, indirizzo, oggetto, testo):
    # Messaggio nuovo per indirizzo: posta.invia() scrive gli header e riusare
    # lo stesso oggetto li duplicherebbe.
    try:
        msg = MIMEText(testo, 'plain', 'utf-8')
        msg['Subject'] = oggetto
        if not posta.invia(config, indirizzo, msg):
            logger.error("Riepilogo import non partito per %s", indirizzo)
    except Exception as e:
        logger.error("Riepilogo import a %s: %s", indirizzo, e)


def invia_riepiloghi(config, conn, r, indirizzo_mittente):
    """Spedisce il riepilogo ai destinatari e la conferma al mittente. Non solleva."""
    try:
        oggetto, testo = componi_riepilogo(r)
        for indirizzo in destinatari_riepilogo(conn, config):
            _spedisci(config, indirizzo, oggetto, testo)
        if not r.rifiutato and indirizzo_mittente:
            oggetto, testo = componi_conferma_mittente(r)
            _spedisci(config, indirizzo_mittente, oggetto, testo)
    except Exception as e:
        logger.error("Riepiloghi import non inviati: %s", e)
