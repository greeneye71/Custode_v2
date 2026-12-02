"""
MedInventory - AI Service
Integration with AI models for:
1. Inventory import - parse Excel/PDF/CSV into structured device data
2. Email verbale parsing - extract maintenance data from PDF reports
3. Verifiche parsing - extract electrical safety verification data

Supported providers:
- Anthropic Claude (cloud API)
- Ollama (local, OpenAI-compatible)
- LM Studio (local, OpenAI-compatible)
- Any OpenAI-compatible endpoint
"""

import base64
import json
import csv
import io
import os
import logging
import re
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from ai_chiavi import DEFAULT_AI, modello_compatibile, risolvi, usa_principale
from sicurezza_url import valida_url_ai_locale, leggi_allowlist
from validazione_dominio import TIPO_NON_CLASSIFICATO

logger = logging.getLogger('medinventory.ai')

INVENTORY_SYSTEM_PROMPT = """Sei un assistente specializzato nell'analisi di inventari di apparecchi elettromedicali.
Ti verrà fornito il testo estratto da un documento (Excel, PDF o CSV) contenente un elenco di dispositivi medici.

Devi estrarre i dati e restituire un array JSON con i seguenti campi per ogni apparecchio trovato:
- matricola (obbligatorio, identificativo unico del dispositivo - vedi regole mappatura colonne)
- marca (obbligatorio)
- modello (obbligatorio)
- descrizione (opzionale)
- numero_inventario (opzionale)
- anno_fabbricazione (opzionale, solo anno numerico)
- classificazione (opzionale, uno tra: I, IIa, IIb, III)
- ubicazione (opzionale)
- fornitore (opzionale)
- codice_fornitore (opzionale, codice articolo o ricambio del fornitore)
- garanzia_scadenza (opzionale, data scadenza garanzia formato YYYY-MM-DD)
- contratto_manutenzione (opzionale, riferimento a contratto di manutenzione)
- ip_address (opzionale)
- note (opzionale)

REGOLE MAPPATURA COLONNE — segui questa priorità per identificare la matricola:
1. Colonne che indicano SEMPRE la matricola (numero di serie del costruttore):
   "Seriale", "Nr. Seriale", "N. Seriale", "Numero Seriale", "Numero di Serie",
   "Serial", "Serial Number", "Serial No", "Serial No.", "S/N", "SN",
   "Matricola", "Nr. Matricola", "N. Matricola",
   "Numero Serie", "No. Serie", "N° Serie", "N°Serie"
2. Se nessuna delle precedenti è presente, usa come fallback:
   "Numero di Inventario", "Nr. Inventario", "N. Inventario", "Inv.", "Inventario" → numero_inventario (non matricola)
3. Colonne "Codice", "Cod.", "Codice Interno", "Cod. Interno", "Cod. Int." → descrizione (NON matricola)
4. NON usare mai una colonna "Codice" come matricola se è presente una colonna seriale/matricola

ALTRE REGOLE:
- Restituisci SOLO un array JSON valido, senza altro testo
- Se un campo non è presente nel documento, omettilo o usa null
- Se non riesci a identificare la matricola in nessun modo, usa il valore più univoco disponibile
- Normalizza i nomi delle marche mantenendoli come nel documento (es. "GE" rimane "GE")
- Per la classificazione, mappa i valori comuni: "classe 1" -> "I", "IIA" -> "IIa", etc.
"""

VERBALE_SYSTEM_PROMPT = """Sei un assistente specializzato nell'analisi di verbali di manutenzione di apparecchi elettromedicali.
Ti verrà fornito il testo (o il PDF) di uno o più verbali/rapporti di intervento. Il documento può contenere interventi su più apparecchi.

Devi estrarre i dati e restituire un ARRAY JSON. Ogni elemento dell'array rappresenta un intervento su un singolo apparecchio e contiene:
- matricola (il numero di serie/matricola dell'apparecchio su cui è stato fatto l'intervento)
- marca (produttore dell'apparecchio, null se non indicato)
- modello (modello dell'apparecchio, null se non indicato)
- tipo (uno tra: preventiva, correttiva, verifica, calibrazione)
- data_intervento (formato YYYY-MM-DD)
- tecnico_ditta (nome del tecnico e/o ditta che ha eseguito l'intervento)
- descrizione (descrizione sintetica dell'intervento)
- esito (esito: positivo, negativo, con riserva, etc.)
- costo (importo numerico, solo il numero senza simbolo euro, null se non presente)
- prossima_scadenza (data nel formato YYYY-MM-DD se indicata, null altrimenti)
- periodicita_giorni (periodicità in giorni se indicata, null altrimenti)

REGOLE:
- Restituisci SOLO un array JSON valido, senza altro testo
- Se il documento riguarda un solo apparecchio, restituisci un array con un solo elemento
- Se il documento riguarda più apparecchi (pagine diverse, sezioni diverse), restituisci un elemento per ciascuno
- La matricola è fondamentale per identificare l'apparecchio; riporta anche marca e modello quando compaiono, servono a distinguere apparecchi diversi con la stessa matricola
- Per il tipo, deduci dal contesto: "manutenzione programmata" -> "preventiva", "guasto" -> "correttiva", etc.
- Se la data non è in formato standard, convertila in YYYY-MM-DD
- Se non trovi un campo, usa null
"""

CLASSIFICATION_SYSTEM_PROMPT = """Classifica il tipo di documento medico.
Rispondi SOLO con una di queste parole esatte:
- inventario — se il documento è un elenco/inventario di apparecchi elettromedicali (tabella con lista dispositivi, censimento, dotazione)
- verbale_manutenzione — se il documento è un verbale/rapporto di intervento di manutenzione (rapporto tecnico, intervento su guasto, manutenzione preventiva/correttiva)
- verifica_elettrica — se riguarda verifiche di sicurezza elettrica (IEC 62353, corrente di dispersione, messa a terra, VSE, collaudo elettrico)

Rispondi con UNA SOLA PAROLA tra: inventario, verbale_manutenzione, verifica_elettrica"""

VERIFICA_BATCH_SYSTEM_PROMPT = """Sei un assistente specializzato nell'analisi di rapporti di verifica di sicurezza elettrica per apparecchi elettromedicali.
Ti verrà fornito il testo estratto da un documento (PDF, Excel o CSV) che può contenere una o più verifiche di sicurezza elettrica.

Devi estrarre i dati e restituire un array JSON. Ogni elemento dell'array rappresenta una verifica:
- matricola (il numero di serie/matricola dell'apparecchio verificato - fondamentale)
- data_verifica (formato YYYY-MM-DD - obbligatorio)
- prossima_scadenza (formato YYYY-MM-DD - opzionale, calcolata dalla periodicità se non esplicitata)
- periodicita_giorni (365 per annuale, 730 per biennale - default 730 se non specificato)
- esito (uno tra: positivo, negativo, con_riserva - obbligatorio)
- tecnico_ditta (nome del tecnico e/o ditta che ha eseguito la verifica - opzionale)
- note (osservazioni o note del rapporto - opzionale)
- marca (produttore dell'apparecchio verificato - opzionale, se presente nel documento)
- modello (modello dell'apparecchio verificato - opzionale, se presente nel documento)
- descrizione (tipo/descrizione apparecchio, es. "Elettrobisturi", "Monitor multiparametrico" - opzionale, se presente nel documento)

REGOLE:
- Restituisci SOLO un array JSON valido, senza altro testo
- Se il documento contiene più apparecchi/verifiche, restituisci un elemento per ognuno
- La matricola è il campo più importante per identificare l'apparecchio
- Per l'esito: "pass", "OK", "conforme", "idoneo" → positivo; "fail", "KO", "non conforme", "non idoneo" → negativo; "con riserva", "condizionale" → con_riserva
- Se la data non è in formato standard, convertila in YYYY-MM-DD
- Se il documento contiene informazioni sull'apparecchio (marca, modello, tipo/descrizione), includile nei campi opzionali marca/modello/descrizione
- Keywords che identificano verifiche elettriche: sicurezza elettrica, corrente di dispersione, IEC 62353, messa a terra, CEI, VSE
"""


# ---------------------------------------------------------------------------
# Provider abstraction
# ---------------------------------------------------------------------------

_GEMINI_GENERATE_URL = (
    'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
)
_OPENAI_API_URL = 'https://api.openai.com/v1/chat/completions'

# Model lists (used by struttura config UI and test-ai endpoint)
ANTHROPIC_MODELS = [
    ('claude-opus-5-5',   'Claude Opus 5.5 — Massima potenza'),
    ('claude-sonnet-5-5', 'Claude Sonnet 5.5 — Bilanciato (consigliato import)'),
    ('claude-haiku-5-5',  'Claude Haiku 5.5 — Veloce (consigliato email)'),
    ('claude-fable-5-2',  'Claude Fable 5.2 — Il piu\' capace, costo elevato'),
]

GEMINI_MODELS = [
    ('gemini-2.5-flash-preview-04-17', 'Gemini 2.5 Flash Preview — Più recente'),
    ('gemini-2.0-flash',               'Gemini 2.0 Flash — Veloce ($0.10/1M)'),
    ('gemini-1.5-flash',               'Gemini 1.5 Flash — Economico ($0.075/1M)'),
    ('gemini-1.5-flash-8b',            'Gemini 1.5 Flash-8B — Minimo ($0.037/1M)'),
    ('gemini-1.5-pro',                 'Gemini 1.5 Pro — Qualità superiore'),
]

OPENAI_MODELS = [
    ('gpt-4o-mini', 'GPT-4o mini — Bilanciato ($0.15/1M) — supporta PDF'),
    ('gpt-4o',      'GPT-4o — Massima qualità ($2.50/1M) — supporta PDF'),
]

AI_PROVIDERS = [
    ('anthropic',          'Anthropic Claude (Cloud)'),
    ('gemini',             'Google Gemini (Cloud) — da $0.037/1M token'),
    ('openai',             'OpenAI (Cloud) — da $0.15/1M token'),
    ('ollama',             'Ollama (Locale)'),
    ('lmstudio',           'LM Studio (Locale)'),
    ('openai_compatible',  'Altro endpoint OpenAI-compatibile'),
]

AI_PROVIDER_DEFAULTS = {
    'ollama':            'http://localhost:11434',
    'lmstudio':          'http://localhost:1234',
    'openai_compatible': 'http://localhost:8080',
}


def _get_ai_config(config=None, struttura_id=None):
    """Configurazione AI effettiva.

    Con `struttura_id`: override della struttura, altrimenti il default globale
    `default_*`, altrimenti la chiave legacy, altrimenti il default di
    programma. Senza `struttura_id`: la sola configurazione globale, con lo
    stesso ordine fra `default_*` e chiave legacy.

    La corrispondenza fra i due nomi sta in `ai_chiavi.py` e non va ripetuta
    qui: e' quella che prima divergeva fra interfaccia, seed e servizio AI.
    """
    if config is None:
        from flask import current_app
        config = current_app.config.get('APP_CONFIG', {})

    # Le righe di strutture_config si leggono una volta sola e si risolvono
    # tutte sulla stessa `config`: valori e "principale" non possono
    # divergere fra loro.
    if struttura_id:
        from models import get_struttura_config_all, ia_principale_consentita
        valori = get_struttura_config_all(struttura_id)
        consentita = ia_principale_consentita(struttura_id)
    else:
        valori = {}
        consentita = True

    def _sc(chiave):
        return risolvi(chiave, valori.get(chiave), config, DEFAULT_AI[chiave])

    return {
        'provider':       _sc('ai_provider'),
        'api_key':        _sc('anthropic_api_key'),
        'gemini_api_key': _sc('gemini_api_key'),
        'openai_api_key': _sc('openai_api_key'),
        'model_import':   _sc('ai_import_model'),
        'model_email':    _sc('ai_email_model'),
        'local_base_url': _sc('ai_local_base_url'),
        'local_model':    _sc('ai_local_model'),
        # L'allowlist degli URL locali e' politica di sistema: si legge sempre
        # dalla configurazione globale, mai da strutture_config, perche' e' il
        # limite che vincola l'admin di struttura e non deve poterlo allargare.
        # Per lo stesso motivo non compare in ai_chiavi.CHIAVI_AI.
        'local_url_allowlist': leggi_allowlist(config),
        # Provider principale = chiave (o server locale) del sistema; il suo
        # interruttore e' una colonna di strutture, scritta dal superadmin.
        'usa_principale': usa_principale(valori, config),
        'principale_consentita': consentita,
    }


def get_ai_config(struttura_id=None, config=None):
    """Alias pubblico di _get_ai_config: stesso ordine di risoluzione."""
    return _get_ai_config(config=config, struttura_id=struttura_id)


# ---------------------------------------------------------------------------
# Chiamata unica ai provider
# ---------------------------------------------------------------------------
#
# Tutti i provider passano da _chiama_ia(): una POST httpx con timeout
# esplicito, retry su 429/5xx/timeout, estrazione del testo che non presume
# la forma della risposta, troncamento riconosciuto invece di un JSON spezzato
# che fallisce piu' avanti. Niente SDK: Anthropic, OpenAI e Gemini sono REST.

_ANTHROPIC_API_URL = 'https://api.anthropic.com/v1/messages'
_ANTHROPIC_VERSION = '2023-06-01'

_RITARDI_RETRY = (2, 6, 15)   # secondi fra un tentativo e il successivo
# La risposta non in streaming non manda niente finche' la generazione non
# finisce: il timeout di lettura e' l'intero tempo concesso al modello. I
# server locali, spesso su CPU, ne hanno bisogno di piu'. Per il cloud 180 s
# e' il minimo: con un limite di uscita alto il timeout cresce con max_tokens
# (vedi _timeout_cloud), altrimenti un'analisi lunga scadrebbe a meta'.
_TIMEOUT_CLOUD = 180
_TIMEOUT_LOCALE = 300
# Un ReadTimeout vuol dire una generazione lunga, gia' pagata e magari ancora
# in corso sul server: si ritenta una sola volta, non tre.
_MAX_RETRY_READ_TIMEOUT = 1


def _timeout_cloud(max_tokens):
    """Timeout di lettura per il cloud: 180 s, o un secondo ogni 60 token di
    uscita piu' 60 s di margine se e' di piu' (16000 token -> 326 s)."""
    return max(_TIMEOUT_CLOUD, max_tokens // 60 + 60)


@dataclass
class RispostaIA:
    testo: str
    token_input: Optional[int]
    token_output: Optional[int]
    motivo_stop: Optional[str]
    troncata: bool


class RispostaTroncata(ValueError):
    """Il modello ha esaurito max_tokens: il testo e' incompleto.

    `risposta` porta comunque la RispostaIA, perche' i token sono stati spesi
    e il chiamante deve poterli contare.
    """

    def __init__(self, messaggio, risposta):
        super().__init__(messaggio)
        self.risposta = risposta


class UsoIA:
    """Somma dell'uso di piu' chiamate. I token restano None finche' nessuna
    risposta li riporta: "sconosciuto" non e' "zero"."""

    def __init__(self):
        self.token_input = None
        self.token_output = None
        self.chiamate = 0

    def aggiungi(self, risposta):
        self.chiamate += 1
        if risposta.token_input is not None:
            self.token_input = (self.token_input or 0) + risposta.token_input
        if risposta.token_output is not None:
            self.token_output = (self.token_output or 0) + risposta.token_output


def _attendi(secondi):
    time.sleep(secondi)


def _parametri_openai(modello, max_tokens):
    """I modelli di ragionamento OpenAI (o1/o3/o4..., gpt-5*) rifiutano
    `max_tokens` e una `temperature` diversa da quella di default."""
    if _openai_ragiona(modello):
        return {'max_completion_tokens': max_tokens}
    return {'max_tokens': max_tokens, 'temperature': 0.1}


def _thinking_gemini(modello):
    """thinkingConfig da inviare, o None. Il budget 0 (niente ragionamento)
    lo accettano solo i 2.5 Flash; il 2.5 Pro lo rifiuta, i 2.0 non hanno
    ragionamento, i successivi usano un altro parametro."""
    if 'gemini-2.5-flash' in (modello or '').lower():
        return {'thinkingBudget': 0}
    return None


def _intero(valore):
    return valore if isinstance(valore, int) else None


def _intestazioni_json(**altre):
    return {'Content-Type': 'application/json', **altre}


# --- costruzione delle richieste: (url, headers, corpo) --------------------

def _richiesta_anthropic(cfg_ia, sistema, testo_utente, modello, max_tokens, pdf_path):
    if pdf_path:
        contenuto = [
            {'type': 'document',
             'source': {'type': 'base64', 'media_type': 'application/pdf',
                        'data': _pdf_to_base64(pdf_path)}},
            {'type': 'text', 'text': testo_utente},
        ]
    else:
        contenuto = testo_utente
    corpo = {
        'model': modello,
        'max_tokens': max_tokens,
        'system': sistema,
        'messages': [{'role': 'user', 'content': contenuto}],
    }
    # Claude 5.x ragiona di default (Opus 5.5 e Haiku 5.5 a effort medium,
    # Sonnet 5.5 a high): per un'estrazione basta low, e il ragionamento non
    # si mangia il limite di uscita. Campo GA, nessun header beta; Haiku 4.5
    # lo rifiuterebbe, per questo solo sui modelli che ragionano di default.
    if _claude_ragiona_di_default(modello):
        corpo['output_config'] = {'effort': 'low'}
    headers = _intestazioni_json(**{'x-api-key': cfg_ia.get('api_key') or '',
                                    'anthropic-version': _ANTHROPIC_VERSION})
    return _ANTHROPIC_API_URL, headers, corpo


def _messaggi_openai(sistema, testo_utente, pdf_path):
    if pdf_path:
        utente = [
            {'type': 'file',
             'file': {'filename': os.path.basename(pdf_path),
                      'file_data': f'data:application/pdf;base64,{_pdf_to_base64(pdf_path)}'}},
            {'type': 'text', 'text': testo_utente},
        ]
    else:
        utente = testo_utente
    return [{'role': 'system', 'content': sistema},
            {'role': 'user', 'content': utente}]


def _richiesta_openai(cfg_ia, sistema, testo_utente, modello, max_tokens, pdf_path):
    corpo = {'model': modello,
             'messages': _messaggi_openai(sistema, testo_utente, pdf_path),
             **_parametri_openai(modello, max_tokens)}
    headers = _intestazioni_json(
        Authorization=f"Bearer {cfg_ia.get('openai_api_key') or ''}")
    return _OPENAI_API_URL, headers, corpo


def _richiesta_gemini(cfg_ia, sistema, testo_utente, modello, max_tokens, pdf_path):
    parti = [{'text': testo_utente}]
    if pdf_path:
        parti.insert(0, {'inline_data': {'mime_type': 'application/pdf',
                                         'data': _pdf_to_base64(pdf_path)}})
    generazione = {'maxOutputTokens': max_tokens, 'temperature': 0.1}
    thinking = _thinking_gemini(modello)
    if thinking is not None:
        generazione['thinkingConfig'] = thinking
    corpo = {
        'system_instruction': {'parts': [{'text': sistema}]},
        'contents': [{'parts': parti}],
        'generationConfig': generazione,
    }
    # La chiave sta nell'intestazione, mai in ?key=: un URL finisce nei
    # messaggi di errore di httpx e da li' nei log.
    headers = _intestazioni_json(**{'x-goog-api-key': cfg_ia.get('gemini_api_key') or ''})
    return _GEMINI_GENERATE_URL.format(model=modello), headers, corpo


def _richiesta_locale(cfg_ia, sistema, testo_utente, modello, max_tokens, pdf_path):
    """Ollama, LM Studio, altri endpoint OpenAI-compatibili.

    L'URL arriva dalla configurazione di una struttura, cioe' da un utente: va
    rivalidato qui e non solo al salvataggio, perche' fra i due momenti il nome
    puo' essere stato ripuntato altrove (vedi sicurezza_url).
    """
    if pdf_path:
        raise ValueError(
            "Il provider AI locale non supporta l'analisi diretta di PDF.")
    base_url = valida_url_ai_locale(cfg_ia.get('local_base_url'),
                                    cfg_ia.get('local_url_allowlist'))
    if not base_url.endswith('/v1'):
        base_url += '/v1'
    corpo = {
        'model': modello,
        'messages': _messaggi_openai(sistema, testo_utente, None),
        'max_tokens': max_tokens,
        'temperature': 0.1,
    }
    return f'{base_url}/chat/completions', _intestazioni_json(), corpo


# --- estrazione delle risposte ---------------------------------------------

def _estrai_anthropic(dati):
    blocchi = dati.get('content') or []
    testo = ''.join(b.get('text') or '' for b in blocchi
                    if isinstance(b, dict) and b.get('type') == 'text')
    uso = dati.get('usage') or {}
    motivo = dati.get('stop_reason')
    return RispostaIA(testo.strip(), _intero(uso.get('input_tokens')),
                      _intero(uso.get('output_tokens')), motivo,
                      motivo == 'max_tokens')


def _estrai_openai(dati):
    scelte = dati.get('choices') or [{}]
    scelta = scelte[0] or {}
    messaggio = scelta.get('message') or {}
    contenuto = messaggio.get('content')
    testo = contenuto if isinstance(contenuto, str) else ''
    uso = dati.get('usage') or {}
    motivo = scelta.get('finish_reason')
    return RispostaIA(testo.strip(), _intero(uso.get('prompt_tokens')),
                      _intero(uso.get('completion_tokens')), motivo,
                      motivo == 'length')


def _estrai_gemini(dati):
    candidati = dati.get('candidates') or [{}]
    candidato = candidati[0] or {}
    parti = (candidato.get('content') or {}).get('parts') or []
    testo = ''.join(p.get('text') or '' for p in parti
                    if isinstance(p, dict) and not p.get('thought'))
    uso = dati.get('usageMetadata') or {}
    uscita = _intero(uso.get('candidatesTokenCount'))
    pensiero = _intero(uso.get('thoughtsTokenCount'))
    if pensiero is not None:
        uscita = (uscita or 0) + pensiero   # i token di ragionamento si pagano come uscita
    motivo = candidato.get('finishReason') or (dati.get('promptFeedback') or {}).get('blockReason')
    return RispostaIA(testo.strip(), _intero(uso.get('promptTokenCount')), uscita,
                      motivo, motivo == 'MAX_TOKENS')


PROVIDER_CLOUD = {
    'anthropic': (_richiesta_anthropic, _estrai_anthropic),
    'openai':    (_richiesta_openai, _estrai_openai),
    'gemini':    (_richiesta_gemini, _estrai_gemini),
}


# --- capacita' dei modelli --------------------------------------------------
#
# Che cosa sa fare un modello con un PDF fatto di immagini, e quanto spazio di
# uscita gli serve. La mappa non toglie mai un modello dagli elenchi: decide
# solo come trattare un PDF senza testo e quanti token concedere all'analisi.

LEGGE_PDF = 'legge PDF'
SOLO_TESTO = 'solo testo'
NON_VERIFICATO = 'non verificato'

# Per provider, il primo prefisso che combacia vince; nessuno -> non verificato.
_CAPACITA = {
    'anthropic': [('claude-', LEGGE_PDF)],
    'gemini':    [('gemini-', LEGGE_PDF)],
    'openai':    [('gpt-4o', LEGGE_PDF), ('gpt-4.1', LEGGE_PDF), ('gpt-5', LEGGE_PDF),
                  ('gpt-3.5', SOLO_TESTO), ('gpt-4-', SOLO_TESTO)],
}


def capacita_modello(provider, modello):
    """LEGGE_PDF, SOLO_TESTO o NON_VERIFICATO. I provider locali ricevono
    sempre testo: _richiesta_locale non manda PDF."""
    if provider not in PROVIDER_CLOUD:
        return SOLO_TESTO
    nome = (modello or '').lower()
    if nome:
        for prefisso, capacita in _CAPACITA.get(provider, []):
            if nome.startswith(prefisso):
                return capacita
    return NON_VERIFICATO


def modello_effettivo(cfg_ia, modello):
    """Il modello che riceve davvero la chiamata: per i provider locali e'
    `local_model`, qualunque sia il modello di import o email."""
    if cfg_ia.get('provider') in PROVIDER_CLOUD:
        return modello
    return cfg_ia.get('local_model') or modello


def messaggio_pdf_scansionato(modello):
    return f"il modello {modello} non legge PDF scansionati: sceglierne uno 'legge PDF'"


def avviso_pdf_non_verificato(modello):
    return (f"modello {modello} non verificato per i PDF scansionati: "
            "controllare i dati estratti")


def capacita_pdf(cfg_ia, *modelli):
    """(capacita', modello) per un PDF senza testo analizzato con `modelli`,
    nell'ordine in cui verranno chiamati: il primo "solo testo" blocca, poi
    il primo "non verificato" avvisa, altrimenti (LEGGE_PDF, None)."""
    provider = cfg_ia.get('provider')
    effettivi = []
    for m in modelli:
        m = modello_effettivo(cfg_ia, m)
        if m not in effettivi:
            effettivi.append(m)
    for cercata in (SOLO_TESTO, NON_VERIFICATO):
        for m in effettivi:
            if capacita_modello(provider, m) == cercata:
                return cercata, m
    return LEGGE_PDF, None


# --- catalogo dei modelli ----------------------------------------------------
#
# L'elenco dei modelli che il provider ha restituito l'ultima volta, salvato
# nella configurazione di sistema (`catalogo_modelli_<provider>`, solo provider
# cloud) da "Aggiorna elenco" del superadmin. Serve a riempire i menu delle
# pagine di configurazione senza interrogare il provider a ogni apertura. E'
# politica di sistema come l'allowlist: si legge solo dalla config globale.

def chiave_catalogo(provider):
    return f'catalogo_modelli_{provider}'


def leggi_catalogo(config, provider):
    """{'modelli': [id, ...], 'aggiornato_il': 'YYYY-MM-DD' | None}. Vuoto per
    i provider locali e per un valore assente o malformato."""
    vuoto = {'modelli': [], 'aggiornato_il': None}
    if provider not in PROVIDER_CLOUD:
        return vuoto
    valore = (config or {}).get(chiave_catalogo(provider))
    if not isinstance(valore, dict) or not isinstance(valore.get('modelli'), list):
        return vuoto
    modelli = [m for m in valore['modelli'] if isinstance(m, str) and m]
    data = valore.get('aggiornato_il')
    return {'modelli': modelli, 'aggiornato_il': data if isinstance(data, str) and data else None}


def modelli_con_capacita(provider, modelli):
    return [{'id': m, 'capacita': capacita_modello(provider, m)} for m in modelli]


def cataloghi_per_pagina(config):
    """Per ogni provider cloud il catalogo salvato con le capacita', come lo
    usano i menu delle pagine di configurazione."""
    pagina = {}
    for provider in PROVIDER_CLOUD:
        catalogo = leggi_catalogo(config, provider)
        pagina[provider] = {'modelli': modelli_con_capacita(provider, catalogo['modelli']),
                            'aggiornato_il': catalogo['aggiornato_il']}
    return pagina


def _claude_ragiona_di_default(modello):
    """Claude 5.x (e Fable/Mythos) pensano anche senza `thinking` nella
    richiesta; i 4.x no, e Haiku 4.5 rifiuta `effort`."""
    nome = (modello or '').lower()
    if nome.startswith(('claude-fable', 'claude-mythos')):
        return True
    m = re.match(r'claude-(?:opus|sonnet|haiku)-(\d+)', nome)
    return bool(m) and int(m.group(1)) >= 5


def _openai_ragiona(modello):
    nome = (modello or '').lower()
    return nome.startswith('gpt-5') or (
        len(nome) > 1 and nome[0] == 'o' and nome[1].isdigit())


def _gemini_ragiona(modello):
    """Gemini 2.5 e successivi pensano di default; ai 2.5 Flash si manda
    thinkingBudget 0 (vedi _thinking_gemini), quindi non contano."""
    nome = (modello or '').lower()
    if _thinking_gemini(nome) is not None:
        return False
    m = re.match(r'gemini-(\d+)(?:\.(\d+))?', nome)
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2) or 0)) >= (2, 5)


def ragiona_di_default(provider, modello):
    """True se il modello spende token di ragionamento senza che la
    richiesta lo chieda: vanno lasciati nel limite di uscita."""
    if provider == 'anthropic':
        return _claude_ragiona_di_default(modello)
    if provider == 'openai':
        return _openai_ragiona(modello)
    if provider == 'gemini':
        return _gemini_ragiona(modello)
    return False


# Il limite di uscita conta anche il ragionamento: con 8192/4096 i modelli
# che pensano di default troncavano l'analisi. 16000 e' un tetto: un modello
# che finisce prima non lo spende. A ~90 token/s sono quasi 180 s di sola
# uscita, quindi il timeout cloud non e' fisso ma cresce con max_tokens
# (_timeout_cloud: 16000 -> 326 s).
_MAX_TOKENS_ANALISI_RAGIONAMENTO = 16000


def budget_analisi(provider, modello, base):
    """max_tokens di un'analisi: `base` (8192 inventario, 4096 verbali e
    verifiche), alzato per i modelli che ragionano di default."""
    if ragiona_di_default(provider, modello):
        return max(base, _MAX_TOKENS_ANALISI_RAGIONAMENTO)
    return base


def budget_classificazione(provider, modello):
    """max_tokens di una classificazione: la base, alzata come per le analisi
    se il modello ragiona di default (il ragionamento consuma lo stesso tetto)."""
    return budget_analisi(provider, modello, _MAX_TOKENS_CLASSIFICAZIONE)


def _budget(cfg_ia, modello, base):
    return budget_analisi(cfg_ia.get('provider'), modello, base)


# --- invio con retry -------------------------------------------------------

_MARCATORI_QUOTA = frozenset({'insufficient_quota', 'credit_balance_exhausted',
                              'billing_hard_limit_reached'})
_NOMI_PROVIDER = {'anthropic': 'Anthropic', 'gemini': 'Gemini', 'openai': 'OpenAI'}


def _corpo_errore(risposta):
    """Il campo `error` del corpo JSON di una risposta HTTP: dict, str o None."""
    try:
        corpo = risposta.json()
    except Exception:
        return None
    return corpo.get('error') if isinstance(corpo, dict) else None


def _quota_esaurita(risposta):
    """True se il corpo dice che quota o credito sono finiti (non e' un rate
    limit: riprovare non serve)."""
    errore = _corpo_errore(risposta)
    if not isinstance(errore, dict):
        return False
    return any(errore.get(k) in _MARCATORI_QUOTA for k in ('type', 'code'))


def _ritentabile(errore):
    if isinstance(errore, httpx.TransportError):   # TimeoutException compresa
        return True
    risposta = getattr(errore, 'response', None)
    status = getattr(risposta, 'status_code', None)
    if status is None:
        return False
    if status == 429:
        return not _quota_esaurita(risposta)
    return status >= 500


def _descrivi_errore(errore):
    """Descrizione per il log: tipo e status, mai l'URL o le intestazioni."""
    status = getattr(getattr(errore, 'response', None), 'status_code', None)
    return f'HTTP {status}' if status is not None else type(errore).__name__


class ErroreProviderIA(httpx.HTTPStatusError):
    """Errore HTTP di un provider con un messaggio in italiano per l'utente.

    Sottoclasse di HTTPStatusError: chi intercetta quella continua a
    funzionare. `str()` e' il messaggio, senza URL, intestazioni o chiavi.
    """

    def __init__(self, messaggio, *, request, response, status, provider):
        super().__init__(messaggio, request=request, response=response)
        self.status = status
        self.provider = provider


class ErroreReteIA(httpx.TransportError):
    """Errore di rete verso un provider, con un messaggio in italiano.

    Sottoclasse di TransportError: chi intercetta quella continua a
    funzionare. `provider` e' il nome visibile (None per il server locale),
    `timeout` dice se la causa e' una scadenza. `str()` non contiene URL.
    """

    def __init__(self, *, provider, timeout):
        nome = _NOMI_PROVIDER.get(provider)
        soggetto = f'Il provider {nome}' if nome else 'Il server IA locale'
        causa = 'timeout' if timeout else 'connessione non riuscita'
        super().__init__(f'{soggetto} non risponde ({causa})')
        self.provider = nome
        self.timeout = timeout


def _testo_provider(risposta):
    errore = _corpo_errore(risposta)
    if isinstance(errore, dict):
        errore = errore.get('message')
    return errore if isinstance(errore, str) else ''


def _ripulisci(testo, request, headers=None):
    """Toglie dal testo del provider i valori delle intestazioni della
    richiesta e tutto cio' che somiglia a una chiave."""
    valori = set()
    inviati = list(headers.values()) if headers else []
    if request is not None:
        inviati += list(request.headers.values())
    for v in map(str, inviati):
        valori.add(v)
        valori.update(p for p in v.split() if len(p) >= 8)
    for v in sorted(valori, key=len, reverse=True):
        if len(v) >= 4:
            testo = testo.replace(v, '[...]')
    testo = re.sub(r'sk-[A-Za-z0-9_\-]{8,}', '[...]', testo)
    testo = re.sub(r'AIza[A-Za-z0-9_\-]{10,}', '[...]', testo)
    return testo


def _messaggio_errore(errore, provider, modello, headers=None):
    risposta = errore.response
    status = risposta.status_code
    nome = _NOMI_PROVIDER.get(provider, 'server IA locale')
    testo = _testo_provider(risposta)
    credito = (status == 402
               or (status == 429 and _quota_esaurita(risposta))
               or (status == 400 and provider == 'anthropic'
                   and 'credit balance' in testo.lower()))
    if status in (401, 403):
        return f'Chiave API {nome} non valida o senza permessi.'
    if credito:
        return f"Credito {nome} esaurito: ricarica l'account del provider."
    if status == 429:
        return f'Troppe richieste a {nome}: riprova fra qualche minuto.'
    if status == 404:
        return f'Modello «{modello}» non disponibile su {nome}.'
    if status >= 500:
        return f'Servizio {nome} non disponibile (HTTP {status}): riprova più tardi.'
    messaggio = f'Richiesta rifiutata da {nome} (HTTP {status})'
    testo = _ripulisci(testo, getattr(errore, 'request', None), headers)[:300].strip()
    return f'{messaggio}: {testo}' if testo else messaggio


def _errore_rete(e, provider):
    # La causa vera (classe dell'eccezione) va nel log; `str(e)` puo' contenere
    # l'URL, quindi non si registra ne' si porta nel messaggio.
    logger.warning('Errore di rete verso %s: %s',
                   _NOMI_PROVIDER.get(provider, 'server IA locale'), type(e).__name__)
    return ErroreReteIA(provider=provider,
                        timeout=isinstance(e, httpx.TimeoutException))


def _post_con_retry(url, headers, corpo, timeout, etichetta, provider=None, modello=None):
    read_timeout = 0
    for tentativo, ritardo in enumerate((*_RITARDI_RETRY, None), start=1):
        try:
            risposta = httpx.post(url, headers=headers, json=corpo, timeout=timeout)
            risposta.raise_for_status()
            return risposta.json()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if isinstance(e, httpx.ReadTimeout):
                read_timeout += 1
                if read_timeout > _MAX_RETRY_READ_TIMEOUT:
                    raise _errore_rete(e, provider) from e
            if ritardo is None or not _ritentabile(e):
                if isinstance(e, httpx.HTTPStatusError):
                    raise ErroreProviderIA(
                        _messaggio_errore(e, provider, modello, headers),
                        request=e.request, response=e.response,
                        status=e.response.status_code,
                        provider=_NOMI_PROVIDER.get(provider, 'server IA locale')) from e
                raise _errore_rete(e, provider) from e
            logger.warning('Chiamata IA %s: tentativo %d fallito (%s), nuovo tentativo fra %d s',
                           etichetta, tentativo, _descrivi_errore(e), ritardo)
            _attendi(ritardo)


def _chiama_ia(cfg_ia, sistema, testo_utente, *, modello, max_tokens,
               pdf_path=None, timeout=None):
    """Una chiamata al provider di `cfg_ia` (dict di _get_ai_config).

    Restituisce una RispostaIA. Solleva RispostaTroncata se il modello ha
    esaurito max_tokens, ErroreReteIA se timeout o connessione falliscono
    anche dopo i tentativi, ErroreProviderIA per una risposta HTTP di errore,
    ValueError se l'URL locale non e' ammesso.
    """
    provider = cfg_ia.get('provider')
    if provider in PROVIDER_CLOUD:
        costruisci, estrai = PROVIDER_CLOUD[provider]
    else:
        # ollama, lmstudio, openai_compatible: il modello e' quello locale
        costruisci, estrai = _richiesta_locale, _estrai_openai
        modello = modello_effettivo(cfg_ia, modello)
    if timeout is None:
        timeout = (_timeout_cloud(max_tokens) if provider in PROVIDER_CLOUD
                   else _TIMEOUT_LOCALE)

    url, headers, corpo = costruisci(cfg_ia, sistema, testo_utente, modello,
                                     max_tokens, pdf_path)
    dati = _post_con_retry(url, headers, corpo, timeout, f'{provider}/{modello}',
                           provider, modello)
    risposta = estrai(dati)

    if risposta.troncata:
        logger.warning('Risposta IA troncata: %s/%s, max_tokens=%d, token in uscita=%s',
                       provider, modello, max_tokens, risposta.token_output)
        raise RispostaTroncata(
            f"Risposta del modello {modello} troncata: aumentare il limite o ridurre il documento",
            risposta)
    if not risposta.testo:
        logger.warning('Risposta IA vuota: %s/%s (motivo: %s)',
                       provider, modello, risposta.motivo_stop)
    return risposta


# --- uso dai flussi di analisi ---------------------------------------------
#
# La configurazione si risolve una volta per analisi (import_bp.analizza, un
# giro di casella in email_monitor) e arriva qui gia' fatta come `cfg_ia`. Il
# testo non si tronca piu' in silenzio: oltre il limite si solleva
# TestoTroppoLungo e il chiamante sceglie la via PDF o pagina per pagina.

_MAX_CARATTERI_TESTO = 15000
# Il limite di uscita conta anche il ragionamento: i modelli che pensano
# (gpt-5*/o*, Gemini 2.5 Pro, Claude 5.x che ragiona di default) esaurivano i
# 20-200 token di una classificazione prima di scrivere la parola. E' un
# tetto, non un costo: un modello che risponde subito ne usa pochi lo stesso.
# E' la base di budget_classificazione(), che lo alza per quei modelli.
_MAX_TOKENS_CLASSIFICAZIONE = 2048


class TestoTroppoLungo(ValueError):
    """Il testo supera _MAX_CARATTERI_TESTO: analizzarlo tagliato darebbe un
    risultato incompleto senza che nessuno se ne accorga."""

    def __init__(self, caratteri):
        super().__init__(
            f"Documento troppo lungo per l'analisi ({caratteri} caratteri): dividerlo")
        self.caratteri = caratteri


def _controlla_lunghezza(testo):
    if len(testo) > _MAX_CARATTERI_TESTO:
        logger.warning("Testo troppo lungo per l'analisi: %d caratteri (limite %d)",
                       len(testo), _MAX_CARATTERI_TESTO)
        raise TestoTroppoLungo(len(testo))
    return testo


def _chiama_contando(cfg_ia, sistema, testo_utente, modello, max_tokens, uso,
                     pdf_path=None):
    """_chiama_ia che somma l'uso in `uso`, anche quando la risposta e'
    troncata: quei token sono stati spesi comunque."""
    try:
        risposta = _chiama_ia(cfg_ia, sistema, testo_utente, modello=modello,
                              max_tokens=max_tokens, pdf_path=pdf_path)
    except RispostaTroncata as e:
        if uso is not None:
            uso.aggiungi(e.risposta)
        raise
    if uso is not None:
        uso.aggiungi(risposta)
    return risposta


def _chiama_con_pdf(cfg_ia, sistema, istruzione, pdf_path, modello, max_tokens, uso):
    """Chiamata su un PDF: se il modello lo legge (o non e' verificato) lo
    riceve intero, altrimenti riceve il testo estratto; senza testo, cioe' un
    PDF scansionato, solleva un errore che nomina il modello usato."""
    effettivo = modello_effettivo(cfg_ia, modello)
    if capacita_modello(cfg_ia.get('provider'), effettivo) != SOLO_TESTO:
        return _chiama_contando(cfg_ia, sistema, istruzione, modello, max_tokens,
                                uso, pdf_path=pdf_path)
    testo = extract_from_pdf(pdf_path)
    if len(testo.strip()) < 20:
        raise ValueError(messaggio_pdf_scansionato(effettivo))
    _controlla_lunghezza(testo)
    return _chiama_contando(cfg_ia, sistema, f"{istruzione}\n\n{testo}", modello,
                            max_tokens, uso)


# Stesso messaggio per import, thread e email: per la struttura spenta l'IA
# del sistema semplicemente non c'e'.
MESSAGGIO_PRINCIPALE_NON_CONSENTITO = 'IA non configurata per questa struttura'


def _errore_modello(ai_cfg, uso):
    """Messaggio se un modello usato da `uso` ('import' o 'email') non e'
    della famiglia del provider cloud. Succede soprattutto quando nessuno l'ha
    scelto: DEFAULT_AI propone claude-*, e Gemini o OpenAI lo rifiuterebbero
    a ogni chiamata. L'import usa entrambi i modelli: classifica con
    model_email e analizza con model_import."""
    if uso is None:
        return None
    provider = ai_cfg.get('provider')
    chiavi = ('model_import', 'model_email') if uso == 'import' else ('model_email',)
    for chiave in chiavi:
        modello = ai_cfg.get(chiave)
        if not modello_compatibile(provider, modello):
            return (f'Modello non configurato per {provider}: {modello} non è un '
                    f'modello {provider}. Sceglilo nella configurazione IA.')
    return None


def check_ai_configured(config=None, struttura_id=None, cfg_ia=None, uso=None):
    """Check if AI is properly configured. Returns (ok, error_message).

    Con `cfg_ia` gia' risolto non rilegge la configurazione. Con `uso`
    ('import' o 'email') controlla anche che il modello di quell'uso sia della
    famiglia del provider cloud."""
    ai_cfg = cfg_ia if cfg_ia is not None else _get_ai_config(config, struttura_id)

    # Prima di tutto l'interruttore: una struttura a cui il superadmin ha
    # negato il principale non deve arrivare a usarlo, qualunque cosa dicano
    # gli altri controlli. Un cfg_ia costruito a mano senza queste chiavi
    # vale come "non principale".
    if ai_cfg.get('usa_principale') and not ai_cfg.get('principale_consentita', True):
        return False, MESSAGGIO_PRINCIPALE_NON_CONSENTITO

    provider = ai_cfg['provider']

    errore_modello = _errore_modello(ai_cfg, uso)
    if errore_modello:
        return False, errore_modello

    if provider == 'anthropic':
        if not ai_cfg['api_key']:
            return False, 'Chiave API Anthropic non configurata. Configura l\'AI nella pagina della struttura.'
        return True, None
    elif provider == 'gemini':
        if not ai_cfg['gemini_api_key']:
            return False, 'Chiave API Google Gemini non configurata. Configura l\'AI nella pagina della struttura.'
        return True, None
    elif provider == 'openai':
        if not ai_cfg['openai_api_key']:
            return False, 'Chiave API OpenAI non configurata. Configura l\'AI nella pagina della struttura.'
        return True, None
    else:
        if not ai_cfg['local_base_url']:
            return False, 'URL del server AI locale non configurato. Configura l\'AI nella pagina della struttura.'
        if not ai_cfg['local_model']:
            return False, 'Modello AI locale non configurato. Configura l\'AI nella pagina della struttura.'
        try:
            valida_url_ai_locale(ai_cfg['local_base_url'], ai_cfg['local_url_allowlist'])
        except ValueError as e:
            return False, str(e)
        return True, None


# ---------------------------------------------------------------------------
# File text extraction
# ---------------------------------------------------------------------------

def extract_text_from_file(filepath, filetype):
    """Extract text content from Excel, PDF, or CSV files."""
    if filetype in ('xlsx', 'xls'):
        return _extract_from_excel(filepath)
    elif filetype == 'pdf':
        return extract_from_pdf(filepath)
    elif filetype == 'csv':
        return _extract_from_csv(filepath)
    else:
        raise ValueError(f"Tipo file non supportato: {filetype}")


def _extract_from_excel(filepath):
    """Extract text from Excel file using openpyxl."""
    from openpyxl import load_workbook
    wb = load_workbook(filepath, read_only=True, data_only=True)
    lines = []
    for sheet in wb.worksheets:
        lines.append(f"--- Foglio: {sheet.title} ---")
        for row in sheet.iter_rows(values_only=True):
            values = [str(cell) if cell is not None else '' for cell in row]
            if any(v.strip() for v in values):
                lines.append('\t'.join(values))
    wb.close()
    return '\n'.join(lines)


def extract_from_pdf(filepath):
    """Testo di un PDF (pdfplumber).

    Un PDF che non si apre o non si legge solleva: restituire '' lo faceva
    passare per scansionato, e l'errore vero spariva. Una stringa vuota vuol
    dire soltanto "nessun testo", cioe' un PDF fatto di immagini.
    """
    import pdfplumber
    text_parts = []
    try:
        with pdfplumber.open(filepath) as pdf:
            for numero, page in enumerate(pdf.pages, start=1):
                text = page.extract_text()
                if text:
                    text_parts.append(text)
                # Le tabelle sono un di piu' sul testo gia' estratto: una
                # tabella che pdfplumber non sa ricostruire non rende il PDF
                # illeggibile.
                try:
                    for table in page.extract_tables():
                        for row in table:
                            if row:
                                values = [str(cell) if cell else '' for cell in row]
                                text_parts.append('\t'.join(values))
                except Exception as e:
                    logger.warning('Tabelle non estratte da %s, pagina %d: %s',
                                   os.path.basename(filepath), numero, e)
    except Exception as e:
        logger.warning('PDF illeggibile %s: %s: %s',
                       os.path.basename(filepath), type(e).__name__, e)
        raise
    return '\n'.join(text_parts)


def _pdf_to_base64(filepath):
    with open(filepath, 'rb') as f:
        return base64.standard_b64encode(f.read()).decode('utf-8')


def _extract_from_csv(filepath):
    """Extract text from CSV file."""
    lines = []
    for encoding in ['utf-8', 'latin-1', 'cp1252']:
        try:
            with open(filepath, 'r', encoding=encoding) as f:
                reader = csv.reader(f)
                for row in reader:
                    lines.append('\t'.join(row))
            break
        except UnicodeDecodeError:
            continue
    return '\n'.join(lines)


def get_pdf_page_count(filepath):
    """Get number of pages in a PDF."""
    import pdfplumber
    with pdfplumber.open(filepath) as pdf:
        return len(pdf.pages)


def pagine_documento(filepath, ext):
    """Pagine da scrivere nel registro d'uso: quelle del PDF, 1 per
    Excel/CSV, None se il PDF non si lascia contare."""
    if ext != 'pdf':
        return 1
    try:
        return get_pdf_page_count(filepath)
    except Exception:
        return None


def extract_text_from_pdf_page(filepath, page_num):
    """Extract text from a specific PDF page (0-indexed)."""
    import pdfplumber
    with pdfplumber.open(filepath) as pdf:
        if page_num >= len(pdf.pages):
            return ''
        page = pdf.pages[page_num]
        parts = []
        text = page.extract_text()
        if text:
            parts.append(text)
        try:
            for table in (page.extract_tables() or []):
                for row in table:
                    if row:
                        parts.append('\t'.join(str(c) if c else '' for c in row))
        except Exception:
            pass
        return '\n'.join(parts)


def split_pdf_pages(filepath, output_dir):
    """Split a multi-page PDF into individual single-page PDF files.
    Returns list of output file paths.
    """
    from pypdf import PdfReader, PdfWriter

    os.makedirs(output_dir, exist_ok=True)
    reader = PdfReader(filepath)
    page_paths = []

    for i, page in enumerate(reader.pages):
        writer = PdfWriter()
        writer.add_page(page)
        page_path = os.path.join(output_dir, f"pagina_{i+1}.pdf")
        with open(page_path, 'wb') as f:
            writer.write(f)
        page_paths.append(page_path)

    return page_paths


def prima_pagina_pdf(filepath, destinazione):
    """Scrive la sola prima pagina del PDF in `destinazione` (una cartella,
    creata se manca) e restituisce il percorso del file."""
    from pypdf import PdfReader, PdfWriter

    os.makedirs(destinazione, exist_ok=True)
    writer = PdfWriter()
    writer.add_page(PdfReader(filepath).pages[0])
    percorso = os.path.join(destinazione, 'prima_pagina.pdf')
    with open(percorso, 'wb') as f:
        writer.write(f)
    return percorso


def intestazione_documento(filepath, ext, max_caratteri=3000):
    """Il campione di un documento che basta a riconoscerne la struttura.

    PDF: il testo della prima pagina ('' se illeggibile o scansionato).
    Excel/CSV: le prime 40 righe del testo estratto.
    """
    if ext == 'pdf':
        try:
            testo = extract_text_from_pdf_page(filepath, 0)
        except Exception:
            logger.warning('Intestazione: PDF illeggibile', exc_info=True)
            return ''
    else:
        testo = '\n'.join(extract_text_from_file(filepath, ext).split('\n')[:40])
    return testo[:max_caratteri]


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------

def _parse_json_response(response_text, array=True):
    """Parse JSON from AI response, handling markdown fences and partial JSON."""
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        clean = response_text
        if '```' in clean:
            import re
            m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', clean)
            if m:
                clean = m.group(1)
        if array:
            start, end = clean.find('['), clean.rfind(']') + 1
        else:
            start, end = clean.find('{'), clean.rfind('}') + 1
        if start >= 0 and end > start:
            return json.loads(clean[start:end])
        raise ValueError(
            f"L'AI non ha restituito un JSON valido. "
            f"Risposta ({len(response_text)} caratteri): {response_text[:200]}..."
        )


def _parse_classification_result(result):
    """Parse document type from AI response using exact match before substring match."""
    r = result.lower().strip().rstrip('.')
    if r in ('verifica_elettrica', 'verifica'):
        return 'verifica_elettrica'
    if r in ('verbale_manutenzione', 'verbale'):
        return 'verbale_manutenzione'
    if r == 'inventario':
        return 'inventario'
    # Full-phrase substring fallback
    if 'verifica_elettrica' in r:
        return 'verifica_elettrica'
    if 'verbale_manutenzione' in r:
        return 'verbale_manutenzione'
    if 'inventario' in r:
        return 'inventario'
    # M14: una classificazione non riconosciuta non diventa 'inventario'.
    # Il documento va rivisto a mano, non importato come qualcos'altro.
    return TIPO_NON_CLASSIFICATO


# ---------------------------------------------------------------------------
# Inventory analysis
# ---------------------------------------------------------------------------
#
# Firme comuni: (testo|percorso, cfg_ia, modello, *, uso=None). `cfg_ia` e'
# il dict di get_ai_config() risolto una volta dal chiamante, `uso` un UsoIA
# che somma i token di tutte le chiamate di un'analisi. Le funzioni su testo
# sollevano TestoTroppoLungo oltre _MAX_CARATTERI_TESTO, quelle su PDF
# RispostaTroncata se il modello esaurisce il limite di uscita.

_ISTRUZIONE_CLASSIFICA_EMAIL = (
    "Rispondi solo con una parola: 'verifica_elettrica' se il documento riguarda "
    "verifiche di sicurezza elettrica (IEC 62353, corrente di dispersione, messa a "
    "terra), oppure 'manutenzione' negli altri casi.")


def analizza_testo_o_pdf(analizza_testo, analizza_pdf, testo, pdf_path, scansionato,
                         cfg_ia, modello, *, uso=None):
    """Analizza il testo estratto da un PDF; passa al PDF stesso se il testo
    manca (scansionato) o e' troppo lungo per essere mandato intero.

    `analizza_testo`/`analizza_pdf` sono la coppia *_with_ai / *_from_pdf_document
    dello stesso tipo di documento."""
    if not scansionato:
        try:
            return analizza_testo(testo, cfg_ia, modello, uso=uso)
        except TestoTroppoLungo:
            logger.info('Testo troppo lungo, analisi diretta del PDF %s',
                        os.path.basename(pdf_path))
    return analizza_pdf(pdf_path, cfg_ia, modello, uso=uso)


def _elenco(response_text):
    items = _parse_json_response(response_text, array=True)
    if not isinstance(items, list):
        items = [items]
    return items, response_text


def analyze_inventory_with_ai(text, cfg_ia, modello, *, uso=None):
    """Send extracted text to AI for structured parsing."""
    _controlla_lunghezza(text)
    risposta = _chiama_contando(
        cfg_ia, INVENTORY_SYSTEM_PROMPT,
        f"Analizza il seguente inventario ed estrai i dati degli apparecchi:\n\n{text}",
        modello, _budget(cfg_ia, modello, 8192), uso)
    return _elenco(risposta.testo)


def analyze_inventory_from_pdf_document(filepath, cfg_ia, modello, *, uso=None):
    """Analyze a scanned PDF inventory document."""
    risposta = _chiama_con_pdf(
        cfg_ia, INVENTORY_SYSTEM_PROMPT,
        "Analizza questo inventario ed estrai i dati degli apparecchi.",
        filepath, modello, _budget(cfg_ia, modello, 8192), uso)
    return _elenco(risposta.testo)


# ---------------------------------------------------------------------------
# Verbale (maintenance report) parsing
# ---------------------------------------------------------------------------

def parse_verbale_with_ai(pdf_text, cfg_ia, modello, *, uso=None):
    """Parse maintenance data from text."""
    _controlla_lunghezza(pdf_text)
    risposta = _chiama_contando(
        cfg_ia, VERBALE_SYSTEM_PROMPT,
        f"Analizza il seguente verbale di manutenzione:\n\n{pdf_text}",
        modello, _budget(cfg_ia, modello, 4096), uso)
    return _elenco(risposta.testo)


def parse_verbale_from_pdf_document(filepath, cfg_ia, modello, *, uso=None):
    """Parse a scanned PDF maintenance report."""
    risposta = _chiama_con_pdf(
        cfg_ia, VERBALE_SYSTEM_PROMPT,
        "Analizza questo verbale di manutenzione ed estrai tutti gli interventi presenti.",
        filepath, modello, _budget(cfg_ia, modello, 4096), uso)
    return _elenco(risposta.testo)


# ---------------------------------------------------------------------------
# Verifiche (electrical safety) parsing
# ---------------------------------------------------------------------------

def analyze_verifiche_with_ai(text, cfg_ia, modello, *, uso=None):
    """Extract electrical safety verifications from text."""
    _controlla_lunghezza(text)
    risposta = _chiama_contando(
        cfg_ia, VERIFICA_BATCH_SYSTEM_PROMPT,
        "Analizza il seguente documento ed estrai i dati delle verifiche di "
        f"sicurezza elettrica:\n\n{text}",
        modello, _budget(cfg_ia, modello, 4096), uso)
    return _elenco(risposta.testo)


def analyze_verifiche_from_pdf_document(filepath, cfg_ia, modello, *, uso=None):
    """Analyze a scanned PDF electrical safety report."""
    risposta = _chiama_con_pdf(
        cfg_ia, VERIFICA_BATCH_SYSTEM_PROMPT,
        "Analizza questo rapporto ed estrai i dati delle verifiche di sicurezza elettrica.",
        filepath, modello, _budget(cfg_ia, modello, 4096), uso)
    return _elenco(risposta.testo)


# ---------------------------------------------------------------------------
# Classificazione
# ---------------------------------------------------------------------------

def _testo_classificazione(cfg_ia, sistema, testo_utente, modello, uso, pdf_path=None):
    """Testo della risposta di classificazione.

    Una classificazione troncata non si butta: il parziale contiene spesso gia'
    la parola cercata, e i token sono contati comunque da _chiama_contando.
    """
    budget = budget_classificazione(cfg_ia.get('provider'), modello)
    try:
        if pdf_path:
            risposta = _chiama_con_pdf(cfg_ia, sistema, testo_utente, pdf_path,
                                       modello, budget, uso)
        else:
            risposta = _chiama_contando(cfg_ia, sistema, testo_utente, modello,
                                        budget, uso)
        return risposta.testo
    except RispostaTroncata as e:
        logger.warning('Classificazione troncata (%s): si usa il testo parziale', modello)
        return e.risposta.testo


def riconosci_documento(cfg_ia, sistema, testo_utente, *, uso=None, pdf_path=None):
    """Una chiamata di riconoscimento col modello della posta (`model_email`).

    Stessa regola della classificazione: una risposta troncata non si butta,
    se ne usa il testo parziale. Con `pdf_path` il PDF viaggia intero.
    """
    return _testo_classificazione(cfg_ia, sistema, testo_utente,
                                  cfg_ia['model_email'], uso, pdf_path=pdf_path)


def _tipo_email(risposta):
    risposta = (risposta or '').lower()
    if 'verifica' in risposta:
        return 'verifica_elettrica'
    if 'manutenzione' in risposta:
        return 'manutenzione'
    # M14: se l'AI non si pronuncia, il documento resta da classificare.
    return TIPO_NON_CLASSIFICATO


def classify_email_document_type(pdf_text, cfg_ia, modello, *, uso=None):
    """Classify document type from PDF text.
    Returns: 'verifica_elettrica' | 'manutenzione' | 'da_classificare'
    """
    text_lower = pdf_text.lower()

    # Keyword scoring per verifiche di sicurezza elettrica
    verifica_keywords = [
        'sicurezza elettrica', 'corrente di dispersione', 'iec 62353',
        'messa a terra', 'norma cei', 'vse', 'leakage current',
        'earth continuity', 'verifica elettrica', 'collaudo elettrico',
    ]
    score = sum(1 for kw in verifica_keywords if kw in text_lower)
    if score >= 2:
        return 'verifica_elettrica'

    manut_keywords = [
        'manutenzione', 'intervento', 'riparazione', 'sostituzione',
        'preventiva', 'correttiva', 'calibrazione', 'guasto',
    ]
    manut_score = sum(1 for kw in manut_keywords if kw in text_lower)
    if manut_score >= 2 and score == 0:
        return 'manutenzione'

    # Ambiguous: use AI
    try:
        return _tipo_email(_testo_classificazione(
            cfg_ia, _ISTRUZIONE_CLASSIFICA_EMAIL,
            f"Classifica questo documento:\n\n{pdf_text[:2000]}", modello, uso))
    except Exception:
        logger.warning("Classificazione AI del documento email fallita", exc_info=True)
    return TIPO_NON_CLASSIFICATO


def classify_email_document_type_from_pdf_document(filepath, cfg_ia, modello, *, uso=None):
    """Classify document type for a scanned PDF.
    Returns: 'verifica_elettrica' | 'manutenzione' | 'da_classificare'
    """
    try:
        return _tipo_email(_testo_classificazione(
            cfg_ia, _ISTRUZIONE_CLASSIFICA_EMAIL, "Classifica questo documento.",
            modello, uso, pdf_path=filepath))
    except Exception:
        logger.warning("Classificazione AI del PDF scansionato fallita", exc_info=True)
    return TIPO_NON_CLASSIFICATO


# ---------------------------------------------------------------------------
# Unified document classification (import)
# ---------------------------------------------------------------------------

def classify_document_type(text, cfg_ia, modello, *, uso=None):
    """Classify document type from extracted text.
    Returns: 'inventario' | 'verbale_manutenzione' | 'verifica_elettrica'
    """
    text_lower = text[:5000].lower()

    verifica_kw = [
        'sicurezza elettrica', 'corrente di dispersione', 'iec 62353',
        'messa a terra', 'norma cei', 'vse', 'verifica elettrica',
        'collaudo elettrico', 'leakage current',
    ]
    v_score = sum(1 for kw in verifica_kw if kw in text_lower)

    manut_kw = [
        'verbale', 'rapporto di intervento', 'manutenzione preventiva',
        'manutenzione correttiva', 'rapporto tecnico', 'intervento tecnico',
        'riparazione', 'guasto',
    ]
    m_score = sum(1 for kw in manut_kw if kw in text_lower)

    inv_kw = [
        'inventario', 'elenco apparecchi', 'lista dispositivi',
        'censimento', 'dotazione',
    ]
    i_score = sum(1 for kw in inv_kw if kw in text_lower)

    if v_score >= 2:
        return 'verifica_elettrica'
    if m_score >= 2 and v_score == 0:
        return 'verbale_manutenzione'
    if i_score >= 1 and m_score == 0 and v_score == 0:
        return 'inventario'

    # Ambiguous: use AI — exception propagates to caller.
    # Il testo e' un campione per riconoscere il tipo, non da analizzare:
    # qui il taglio e' voluto.
    return _parse_classification_result(_testo_classificazione(
        cfg_ia, CLASSIFICATION_SYSTEM_PROMPT,
        f"Classifica questo documento:\n\n{text[:3000]}", modello, uso))


def classify_document_type_from_pdf(filepath, cfg_ia, modello, *, uso=None):
    """Classify document type from a scanned PDF.
    Returns: 'inventario' | 'verbale_manutenzione' | 'verifica_elettrica'
    """
    return _parse_classification_result(_testo_classificazione(
        cfg_ia, CLASSIFICATION_SYSTEM_PROMPT, "Classifica questo documento.",
        modello, uso, pdf_path=filepath))


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------

def find_duplicates(items, divisione_id, struttura_id=None):
    """Match extracted items against existing apparecchi in the database.
    Filtra per struttura_id quando disponibile per garantire isolamento multi-tenant.
    """
    from models import query_one, query_all, scegli_apparecchio

    results = []
    for item in items:
        result = {
            'data': item,
            'match_type': 'nuovo',
            'match_id': None,
            'match_confidence': 0,
            'match_info': None,
        }

        matricola = item.get('matricola', '').strip()
        descrizione = item.get('descrizione', '').strip() if item.get('descrizione') else ''

        if matricola:
            # UNIQUE e' su (struttura_id, modello, matricola): la matricola da
            # sola puo' tornare piu' righe. Prenderne una a caso significava
            # dichiarare "duplicato esatto" di un apparecchio che poteva non
            # essere quello del documento.
            if struttura_id:
                candidati = query_all(
                    "SELECT * FROM apparecchi WHERE matricola = ? AND struttura_id = ? AND stato != 'dismesso'",
                    (matricola, struttura_id)
                )
            else:
                candidati = query_all(
                    "SELECT * FROM apparecchi WHERE matricola = ? AND stato != 'dismesso'",
                    (matricola,)
                )
            existing, motivo = scegli_apparecchio(candidati,
                                                  modello=item.get('modello'),
                                                  marca=item.get('marca'))
            if existing:
                result['match_type'] = 'esatto'
                result['match_id'] = existing['id']
                result['match_confidence'] = 1.0 if motivo == 'matricola' else 0.8
                result['match_info'] = f"{existing['marca']} {existing['modello']}"
                results.append(result)
                continue
            if motivo == 'ambiguo':
                # Non e' ne' nuovo ne' abbinato: senza una scelta umana
                # importarlo creerebbe un doppione della matricola.
                item['_match_ambiguo'] = [
                    {'id': c['id'], 'marca': c['marca'], 'modello': c['modello']}
                    for c in candidati
                ]
                result['match_type'] = 'ambiguo'
                result['match_info'] = ', '.join(
                    f"{c['marca']} {c['modello']}" for c in candidati)
                results.append(result)
                continue

        if descrizione:
            if struttura_id:
                existing = query_one(
                    "SELECT * FROM apparecchi WHERE descrizione = ? AND struttura_id = ? AND stato != 'dismesso'",
                    (descrizione, struttura_id)
                )
            else:
                existing = query_one(
                    "SELECT * FROM apparecchi WHERE descrizione = ? AND stato != 'dismesso'",
                    (descrizione,)
                )
            if existing:
                result['match_type'] = 'fuzzy'
                result['match_id'] = existing['id']
                result['match_confidence'] = 0.5
                result['match_info'] = f"{existing['marca']} {existing['modello']}"
                results.append(result)
                continue

        marca = item.get('marca', '').strip()
        modello = item.get('modello', '').strip()
        if marca and modello:
            if struttura_id:
                existing = query_one(
                    """SELECT * FROM apparecchi
                       WHERE LOWER(marca) = LOWER(?) AND LOWER(modello) = LOWER(?)
                       AND divisione_id = ? AND struttura_id = ?""",
                    (marca, modello, divisione_id, struttura_id)
                )
            else:
                existing = query_one(
                    """SELECT * FROM apparecchi
                       WHERE LOWER(marca) = LOWER(?) AND LOWER(modello) = LOWER(?)
                       AND divisione_id = ?""",
                    (marca, modello, divisione_id)
                )
            if existing:
                result['match_type'] = 'fuzzy'
                result['match_id'] = existing['id']
                result['match_confidence'] = 0.7
                result['match_info'] = f"{existing['marca']} {existing['modello']} ({existing['matricola']})"

        results.append(result)

    return results
