"""Mappa unica delle chiavi di configurazione AI.

Una struttura puo' avere le proprie impostazioni AI in `strutture_config`;
quando non le ha deve seguire i default di sistema, che nella configurazione
globale si chiamano `default_*`. Prima della 2.8.3 la corrispondenza fra i due
nomi era ricopiata in cinque punti diversi (ai_service, models, admin,
strutture_bp, manutenzione_lib.stato) e in nessuno di essi era completa: il
runtime di struttura leggeva solo `strutture_config` e il fallback globale di
`get_struttura_config()` cercava lo stesso nome della chiave di struttura, che
globalmente non esiste mai. Funzionava soltanto perche' i default venivano
copiati dentro `strutture_config` alla creazione della struttura, quindi una
modifica successiva al default non raggiungeva nessuno.

Qui la corrispondenza sta scritta una volta sola e la risoluzione ha un ordine
unico:

    override della struttura  ->  `default_*` globale  ->  chiave legacy  ->  default

La chiave legacy e' il nome senza prefisso (`ai_provider`, `anthropic_api_key`,
...), che le installazioni antecedenti alla 2.6 hanno ancora in
`config.local.json`: si continua a leggerla per non spegnere l'AI a chi
aggiorna, ma non la si scrive piu'.

`ai_local_url_allowlist` non compare in questa mappa apposta: e' politica di
sistema (contenimento SSRF, vedi `sicurezza_url.py`) e si legge sempre e solo
dalla configurazione globale, altrimenti l'admin di una struttura potrebbe
allargarsi il limite che lo vincola.

Provider principale. "Principale" e' l'IA pagata dal deployment: si usa
quando la credenziale effettiva arriva dalla configurazione di sistema
(origine `globale`, `legacy` o `default`) invece che da `strutture_config`.
Per i provider cloud la credenziale e' la chiave API del provider scelto, per
quelli locali l'URL del server (`ai_local_base_url`): chi paga e' chi ha
messo la chiave o il server, non chi ha scelto il provider o il modello.
`usa_principale()` lo calcola sugli stessi valori e con lo stesso ordine di
`risolvi()`, che e' `risolvi_con_origine()` senza l'origine.

L'interruttore che consente o nega il principale a una struttura
(`strutture.ia_principale_consentita`) non e' in questa mappa per lo stesso
motivo dell'allowlist: e' una politica che vincola l'admin di struttura, e
una chiave risolvibile da `strutture_config` gli permetterebbe di
riaccenderselo. Sta in una colonna di `strutture`, che scrive solo il
superadmin.

Modulo senza Flask: lo importa anche `manutenzione_lib/stato.py`, che deve
poter fotografare un'installazione diversa da quella in esecuzione.
"""
import re

# chiave per-struttura -> chiave nella configurazione globale di sistema
CHIAVI_AI = {
    'ai_provider':       'default_ai_provider',
    'anthropic_api_key': 'default_anthropic_api_key',
    'gemini_api_key':    'default_gemini_api_key',
    'openai_api_key':    'default_openai_api_key',
    'ai_import_model':   'default_ai_import_model',
    'ai_email_model':    'default_ai_email_model',
    'ai_local_base_url': 'default_ai_local_base_url',
    'ai_local_model':    'default_ai_local_model',
}

# Valore usato quando ne' la struttura ne' la configurazione globale dicono
# nulla. Sono i default storici del programma, spostati qui dai punti che
# prima li ripetevano.
DEFAULT_AI = {
    'ai_provider':       'anthropic',
    'anthropic_api_key': '',
    'gemini_api_key':    '',
    'openai_api_key':    '',
    'ai_import_model':   'claude-sonnet-5-5',
    'ai_email_model':    'claude-haiku-5-5',
    'ai_local_base_url': 'http://localhost:11434',
    'ai_local_model':    '',
}

# chiave globale -> chiave per-struttura, per chi parte dal nome `default_*`
CHIAVI_GLOBALI = {globale: struttura for struttura, globale in CHIAVI_AI.items()}

_ASSENTE = object()


def e_chiave_ai(chiave):
    """Vero se la chiave e' una delle impostazioni AI per-struttura."""
    return chiave in CHIAVI_AI


def chiave_globale(chiave_struttura):
    """Nome `default_*` corrispondente, o None se non e' una chiave AI."""
    return CHIAVI_AI.get(chiave_struttura)


def _valorizzata(valore):
    """Una chiave svuotata vale come assente: chi cancella un campo
    dall'interfaccia vuole tornare al default, non spegnere l'AI."""
    return valore is not None and valore != ''


# Provider cloud -> chiave API che lo paga. Ogni altro provider e' locale
# (ollama, lmstudio, openai_compatible) e lo "paga" chi ne ha l'URL.
CHIAVE_DEL_PROVIDER = {
    'anthropic': 'anthropic_api_key',
    'gemini':    'gemini_api_key',
    'openai':    'openai_api_key',
}

# Famiglia dei modelli di ogni provider cloud: un modello Claude mandato a
# Gemini (o viceversa) non e' una scelta, e' una configurazione sbagliata.
# I provider locali servono modelli di qualunque nome e non si controllano.
_FAMIGLIA_MODELLI = {
    'anthropic': re.compile(r'claude-'),
    'gemini':    re.compile(r'gemini-'),
    'openai':    re.compile(r'gpt-|o\d'),
}


def modello_compatibile(provider, modello):
    """Vero se `modello` appartiene alla famiglia del provider cloud.

    Un modello vuoto vale come assente (si eredita) ed e' sempre ammesso; per
    i provider locali non c'e' controllo."""
    famiglia = _FAMIGLIA_MODELLI.get(provider)
    if famiglia is None or not modello:
        return True
    return famiglia.match(modello.strip().lower()) is not None


def messaggio_modello_incompatibile(provider, modello):
    """Rifiuto di un salvataggio con un modello di un'altra famiglia."""
    return (f'Il modello {modello} non è un modello {provider}: '
            f'scegline uno dall\'elenco del provider. Nulla è stato salvato.')


def messaggio_modello_ereditato_incompatibile(provider, modello, origine='globale'):
    """Rifiuto di un salvataggio che lascia vuoto un modello: quello ereditato
    non e' della famiglia del provider scelto. `origine` e' quella di
    `risolvi_con_origine`: 'default' = predefinito del programma."""
    da = ('predefinito del programma' if origine == 'default'
          else 'configurazione di sistema')
    return (f'Il modello {modello}, ereditato dalla {da}, non è un modello '
            f'{provider}: scegline uno dall\'elenco del provider. '
            f'Nulla è stato salvato.')


# Origini che indicano la configurazione di sistema, cioe' il principale.
ORIGINI_PRINCIPALE = frozenset({'globale', 'legacy', 'default'})


def risolvi_con_origine(chiave_struttura, valore_struttura, config, default=_ASSENTE):
    """Come `risolvi()`, ma restituisce anche da dove arriva il valore.

    Ritorna `(valore, origine)` con origine fra `'struttura'` (override in
    `strutture_config`), `'globale'` (`default_<chiave>`), `'legacy'` (chiave
    senza prefisso) e `'default'` (default del chiamante o di `DEFAULT_AI`).
    """
    if _valorizzata(valore_struttura):
        return valore_struttura, 'struttura'
    config = config or {}
    globale = CHIAVI_AI.get(chiave_struttura)
    if globale is not None:
        valore = config.get(globale)
        if _valorizzata(valore):
            return valore, 'globale'
    valore = config.get(chiave_struttura)
    if _valorizzata(valore):
        return valore, 'legacy'
    if default is not _ASSENTE:
        return default, 'default'
    return DEFAULT_AI.get(chiave_struttura), 'default'


def valore_globale(config, chiave_struttura, default=_ASSENTE):
    """Risolve una chiave AI nella sola configurazione globale.

    Ordine: `default_<chiave>`, poi la chiave legacy senza prefisso, poi il
    default indicato dal chiamante, poi quello di `DEFAULT_AI`.
    """
    return risolvi_con_origine(chiave_struttura, None, config, default)[0]


def risolvi(chiave_struttura, valore_struttura, config, default=_ASSENTE):
    """Risoluzione completa: override di struttura, altrimenti il globale.

    `valore_struttura` e' il valore letto da `strutture_config` (None se la
    riga non c'e'). L'ordine e' quello documentato nel modulo.
    """
    return risolvi_con_origine(chiave_struttura, valore_struttura, config, default)[0]


def usa_principale(valori_struttura, config):
    """Vero se la struttura usa il provider principale (pagato dal sistema).

    `valori_struttura` sono le righe di `strutture_config` della struttura
    (dict, anche vuoto). Si risolve il provider, poi l'origine della sua
    credenziale: la chiave API per i provider cloud, `ai_local_base_url` per
    quelli locali. Principale se l'origine non e' la struttura.
    """
    valori_struttura = valori_struttura or {}
    provider = risolvi('ai_provider', valori_struttura.get('ai_provider'), config)
    chiave = CHIAVE_DEL_PROVIDER.get(provider, 'ai_local_base_url')
    _, origine = risolvi_con_origine(chiave, valori_struttura.get(chiave), config)
    return origine in ORIGINI_PRINCIPALE


def config_ai_globale(config):
    """Tutte le impostazioni AI risolte sulla sola configurazione globale."""
    return {chiave: valore_globale(config, chiave) for chiave in CHIAVI_AI}
