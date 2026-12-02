"""2.9.1 - nucleo di chiamata `_chiama_ia`.

Una sola funzione parla con tutti i provider: estrae il testo senza dare per
scontato `content[0]` o un `content` non nullo, riconosce il troncamento,
ritenta su 429/5xx/timeout e mette un timeout esplicito su ogni POST. I test
sostituiscono `ai_service.httpx.post` con risposte HTTP finte e `_attendi`
con un registro delle attese: nessuna rete, nessuna pausa vera.
"""
import httpx
import pytest

import ai_service
from ai_service import (
    ErroreReteIA, RispostaIA, RispostaTroncata, UsoIA,
    _chiama_ia, _parametri_openai, _thinking_gemini,
)

CFG_ANTHROPIC = {'provider': 'anthropic', 'api_key': 'sk-ant-finta'}
CFG_OPENAI = {'provider': 'openai', 'openai_api_key': 'sk-openai-finta'}
CFG_GEMINI = {'provider': 'gemini', 'gemini_api_key': 'chiave-gemini-finta'}
CFG_LOCALE = {
    'provider': 'ollama', 'local_base_url': 'http://127.0.0.1:11434',
    'local_model': 'llama3', 'local_url_allowlist': [],
}


def _risposta(status, corpo, url='https://esempio.test/'):
    return httpx.Response(status, json=corpo, request=httpx.Request('POST', url))


def json_anthropic(testo='ok', stop='end_turn'):
    return {'content': [{'type': 'text', 'text': testo}], 'stop_reason': stop,
            'usage': {'input_tokens': 10, 'output_tokens': 5}}


def json_openai(testo='ok', finish='stop'):
    return {'choices': [{'message': {'content': testo}, 'finish_reason': finish}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}


def json_gemini(testo='ok', finish='STOP'):
    return {'candidates': [{'content': {'parts': [{'text': testo}]}, 'finishReason': finish}],
            'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 5}}


class PostFinto:
    """Restituisce in ordine le risposte (o solleva le eccezioni) e registra le chiamate."""

    def __init__(self, *esiti):
        self.esiti = list(esiti)
        self.chiamate = []

    def __call__(self, url, **kwargs):
        self.chiamate.append((url, kwargs))
        esito = self.esiti.pop(0) if len(self.esiti) > 1 else self.esiti[0]
        if isinstance(esito, Exception):
            raise esito
        status, corpo = esito
        return _risposta(status, corpo, url)


@pytest.fixture
def attese(monkeypatch):
    registro = []
    monkeypatch.setattr(ai_service, '_attendi', lambda s: registro.append(s))
    return registro


def _usa(monkeypatch, *esiti):
    finto = PostFinto(*esiti)
    monkeypatch.setattr(ai_service.httpx, 'post', finto)
    return finto


# --- estrazione del testo --------------------------------------------------

def test_anthropic_concatena_blocchi_text(monkeypatch, attese):
    corpo = {
        'content': [
            {'type': 'thinking', 'thinking': 'ragionamento interno'},
            {'type': 'text', 'text': 'ab'},
            {'type': 'text', 'text': 'c'},
        ],
        'stop_reason': 'end_turn',
        'usage': {'input_tokens': 10, 'output_tokens': 5},
    }
    _usa(monkeypatch, (200, corpo))
    r = _chiama_ia(CFG_ANTHROPIC, 'sys', 'u', modello='claude-sonnet-5-5', max_tokens=100)
    assert r.testo == 'abc' and r.token_input == 10 and r.token_output == 5 and not r.troncata
    assert r.motivo_stop == 'end_turn'


def test_openai_content_none_da_testo_vuoto(monkeypatch, attese):
    _usa(monkeypatch, (200, json_openai(testo=None)))
    assert _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10).testo == ''


def test_anthropic_content_vuoto(monkeypatch, attese):
    _usa(monkeypatch, (200, {'content': [], 'stop_reason': 'end_turn'}))
    r = _chiama_ia(CFG_ANTHROPIC, 's', 'u', modello='claude-haiku-5-5', max_tokens=10)
    assert r.testo == ''
    assert r.token_input is None and r.token_output is None


def test_gemini_senza_candidati_da_testo_vuoto(monkeypatch, attese):
    _usa(monkeypatch, (200, {'candidates': [], 'promptFeedback': {'blockReason': 'SAFETY'}}))
    assert _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.5-flash', max_tokens=10).testo == ''


def test_gemini_esclude_le_parti_di_pensiero(monkeypatch, attese):
    corpo = json_gemini()
    corpo['candidates'][0]['content']['parts'] = [
        {'text': 'pensiero', 'thought': True}, {'text': '[1]'}]
    _usa(monkeypatch, (200, corpo))
    assert _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.5-pro', max_tokens=10).testo == '[1]'


def test_locale_usa_il_modello_locale_e_url_validato(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_openai('[]')))
    r = _chiama_ia(CFG_LOCALE, 's', 'u', modello='ignorato', max_tokens=10)
    url, kwargs = finto.chiamate[0]
    assert r.testo == '[]'
    assert url == 'http://127.0.0.1:11434/v1/chat/completions'
    assert kwargs['json']['model'] == 'llama3'


def test_locale_url_ostile_rifiutato_senza_chiamata(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_openai()))
    cfg = dict(CFG_LOCALE, local_base_url='http://169.254.169.254')
    with pytest.raises(ValueError):
        _chiama_ia(cfg, 's', 'u', modello='x', max_tokens=10)
    assert finto.chiamate == []


# --- troncamento ----------------------------------------------------------

CASI_TRONCATI = [
    (CFG_ANTHROPIC, 'claude-sonnet-5-5', json_anthropic('[{"a":', stop='max_tokens')),
    (CFG_OPENAI, 'gpt-4.1', json_openai('[{"a":', finish='length')),
    (CFG_GEMINI, 'gemini-2.5-flash', json_gemini('[{"a":', finish='MAX_TOKENS')),
    (CFG_LOCALE, 'llama3', json_openai('[{"a":', finish='length')),
]


@pytest.mark.parametrize('cfg, modello, corpo', CASI_TRONCATI,
                         ids=['anthropic', 'openai', 'gemini', 'locale'])
def test_troncamento_solleva_risposta_troncata(monkeypatch, attese, cfg, modello, corpo):
    _usa(monkeypatch, (200, corpo))
    with pytest.raises(RispostaTroncata, match='troncata') as info:
        _chiama_ia(cfg, 's', 'u', modello=modello, max_tokens=10)
    # La risposta viaggia con l'eccezione: i token spesi vanno contati lo stesso.
    assert info.value.risposta.troncata
    assert info.value.risposta.token_input == 10
    assert info.value.risposta.token_output == 5
    assert isinstance(info.value, ValueError)


# --- retry ----------------------------------------------------------------

def test_retry_su_429_e_503_poi_ok(monkeypatch, attese):
    _usa(monkeypatch, (429, {}), (503, {}), (200, json_anthropic('ok')))
    r = _chiama_ia(CFG_ANTHROPIC, 's', 'u', modello='claude-haiku-5-5', max_tokens=10)
    assert r.testo == 'ok' and attese == [2, 6]


def test_read_timeout_ritentato_una_sola_volta(monkeypatch, attese):
    # Una generazione scaduta e' gia' pagata: un solo nuovo tentativo.
    finto = _usa(monkeypatch, httpx.ReadTimeout('scaduto'))
    with pytest.raises(ErroreReteIA):
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert len(finto.chiamate) == 2
    assert attese == [2]


def test_read_timeout_poi_ok(monkeypatch, attese):
    _usa(monkeypatch, httpx.ReadTimeout('scaduto'), (200, json_openai('ok')))
    r = _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert r.testo == 'ok' and attese == [2]


def test_altri_timeout_senza_response_ritentati_tre_volte(monkeypatch, attese):
    finto = _usa(monkeypatch, httpx.ConnectTimeout('scaduto'))
    with pytest.raises(ErroreReteIA):
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert attese == [2, 6, 15]
    assert len(finto.chiamate) == 4


def test_retry_errore_di_connessione(monkeypatch, attese):
    _usa(monkeypatch, httpx.ConnectError('rifiutata'), (200, json_gemini('ok')))
    r = _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.0-flash', max_tokens=10)
    assert r.testo == 'ok' and attese == [2]


def test_400_non_ritenta(monkeypatch, attese):
    finto = _usa(monkeypatch, (400, {'error': 'richiesta non valida'}))
    with pytest.raises(httpx.HTTPStatusError):
        _chiama_ia(CFG_ANTHROPIC, 's', 'u', modello='claude-haiku-5-5', max_tokens=10)
    assert attese == []
    assert len(finto.chiamate) == 1


def test_5xx_persistente_rilancia_l_ultimo_errore(monkeypatch, attese):
    _usa(monkeypatch, (500, {}))
    with pytest.raises(httpx.HTTPStatusError) as info:
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert info.value.response.status_code == 500
    assert attese == [2, 6, 15]


# --- parametri per modello ------------------------------------------------

def test_parametri_openai_reasoning():
    assert _parametri_openai('gpt-5-mini', 500) == {'max_completion_tokens': 500}
    assert _parametri_openai('o3', 500) == {'max_completion_tokens': 500}
    assert _parametri_openai('o4-mini', 500) == {'max_completion_tokens': 500}
    assert _parametri_openai('gpt-4.1', 500) == {'max_tokens': 500, 'temperature': 0.1}
    assert _parametri_openai('gpt-4o-mini', 500) == {'max_tokens': 500, 'temperature': 0.1}


def test_thinking_gemini_solo_dove_accettato():
    assert _thinking_gemini('gemini-2.0-flash') is None
    assert _thinking_gemini('gemini-2.5-flash') == {'thinkingBudget': 0}
    assert _thinking_gemini('gemini-2.5-flash-lite') == {'thinkingBudget': 0}
    assert _thinking_gemini('gemini-2.5-pro') is None   # pro non accetta budget 0


def test_openai_reasoning_nel_corpo_della_richiesta(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_openai()))
    _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-5-mini', max_tokens=300)
    corpo = finto.chiamate[0][1]['json']
    assert corpo['max_completion_tokens'] == 300
    assert 'temperature' not in corpo and 'max_tokens' not in corpo


def test_gemini_thinking_config_nel_corpo(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_gemini()), (200, json_gemini()))
    _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.5-pro', max_tokens=10)
    _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.5-flash', max_tokens=10)
    assert 'thinkingConfig' not in finto.chiamate[0][1]['json']['generationConfig']
    assert finto.chiamate[1][1]['json']['generationConfig']['thinkingConfig'] == {'thinkingBudget': 0}


# --- intestazioni, chiavi, timeout ----------------------------------------

def _pdf_finto(tmp_path):
    percorso = tmp_path / 'verbale.pdf'
    percorso.write_bytes(b'%PDF-1.4\n%finto\n')
    return str(percorso)


def test_nessun_header_beta_pdf(monkeypatch, attese, tmp_path):
    finto = _usa(monkeypatch, (200, json_anthropic()))
    _chiama_ia(CFG_ANTHROPIC, 's', 'u', modello='claude-sonnet-5-5', max_tokens=10,
               pdf_path=_pdf_finto(tmp_path))
    url, kwargs = finto.chiamate[0]
    headers = kwargs['headers']
    assert url == 'https://api.anthropic.com/v1/messages'
    assert 'anthropic-beta' not in headers
    assert headers['x-api-key'] == 'sk-ant-finta'
    assert headers['anthropic-version'] == '2023-06-01'
    blocco = kwargs['json']['messages'][0]['content'][0]
    assert blocco['type'] == 'document' and blocco['source']['type'] == 'base64'


def test_timeout_pdf_cloud_180(monkeypatch, attese, tmp_path):
    finto = _usa(monkeypatch, (200, json_anthropic()))
    _chiama_ia(CFG_ANTHROPIC, 's', 'u', modello='claude-sonnet-5-5', max_tokens=10,
               pdf_path=_pdf_finto(tmp_path))
    assert finto.chiamate[0][1]['timeout'] == 180


@pytest.mark.parametrize('cfg, atteso', [
    (CFG_ANTHROPIC, 180), (CFG_OPENAI, 180), (CFG_GEMINI, 180), (CFG_LOCALE, 300),
], ids=['anthropic', 'openai', 'gemini', 'locale'])
def test_timeout_testo_cloud_180_locale_300(monkeypatch, attese, cfg, atteso):
    corpo = {'anthropic': json_anthropic(), 'gemini': json_gemini()}.get(
        cfg['provider'], json_openai())
    finto = _usa(monkeypatch, (200, corpo))
    _chiama_ia(cfg, 's', 'u', modello='m', max_tokens=10)
    assert finto.chiamate[0][1]['timeout'] == atteso


def test_timeout_esplicito_prevale(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_openai()))
    _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10, timeout=7)
    assert finto.chiamate[0][1]['timeout'] == 7


def test_gemini_chiave_in_header_mai_nell_url(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_gemini()))
    _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.5-flash', max_tokens=10)
    url, kwargs = finto.chiamate[0]
    assert kwargs['headers']['x-goog-api-key'] == 'chiave-gemini-finta'
    assert 'chiave-gemini-finta' not in url and 'key=' not in url
    assert 'params' not in kwargs


def test_retry_non_scrive_la_chiave_nel_log(monkeypatch, attese, caplog):
    _usa(monkeypatch, (503, {}), (200, json_gemini()))
    with caplog.at_level('WARNING', logger='medinventory.ai'):
        _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.5-flash', max_tokens=10)
    assert caplog.records, 'il tentativo fallito deve lasciare un avviso'
    assert 'chiave-gemini-finta' not in caplog.text


# --- uso ------------------------------------------------------------------

def test_uso_somma_e_none():
    u = UsoIA()
    u.aggiungi(RispostaIA('a', 10, 5, 'end_turn', False))
    u.aggiungi(RispostaIA('b', None, None, None, False))
    assert (u.token_input, u.token_output, u.chiamate) == (10, 5, 2)
    assert UsoIA().token_input is None
    assert UsoIA().token_output is None


# --- timeout derivato da max_tokens (revisione 2.9.1, F5) -------------------

@pytest.mark.parametrize('max_tokens, atteso', [
    (10, 180), (4096, 180), (8192, 196), (16000, 326),
])
def test_timeout_cloud_derivato_da_max_tokens(monkeypatch, attese, max_tokens, atteso):
    """Senza timeout esplicito il cloud concede max(180, max_tokens // 60 + 60)
    secondi: 16000 token di uscita a ~90 token/s non stanno in 180 s."""
    finto = _usa(monkeypatch, (200, json_anthropic()))
    _chiama_ia(CFG_ANTHROPIC, 's', 'u', modello='claude-sonnet-5-5', max_tokens=max_tokens)
    assert finto.chiamate[0][1]['timeout'] == atteso


def test_timeout_locale_non_derivato(monkeypatch, attese):
    finto = _usa(monkeypatch, (200, json_openai()))
    _chiama_ia(CFG_LOCALE, 's', 'u', modello='m', max_tokens=16000)
    assert finto.chiamate[0][1]['timeout'] == 300


def test_url_completions_gemini_inutilizzato_rimosso():
    """M3: la chiamata Gemini usa generateContent; l'URL OpenAI-compatibile
    non serve piu'."""
    assert not hasattr(ai_service, '_GEMINI_COMPLETIONS_URL')


# --- errori del provider leggibili ------------------------------------------

from ai_service import ErroreProviderIA


def _errore(cfg, modello='m-test'):
    with pytest.raises(ErroreProviderIA) as info:
        _chiama_ia(cfg, 's', 'u', modello=modello, max_tokens=10)
    return info.value


def test_429_credito_esaurito_una_sola_chiamata(monkeypatch, attese):
    finto = _usa(monkeypatch, (429, {'error': {
        'type': 'insufficient_quota', 'code': 'credit_balance_exhausted',
        'message': 'You exceeded your current quota'}}))
    e = _errore(CFG_OPENAI)
    assert len(finto.chiamate) == 1
    assert attese == []
    assert 'Credito OpenAI esaurito' in str(e)
    assert isinstance(e, httpx.HTTPStatusError)
    assert e.status == 429 and e.provider == 'OpenAI'
    assert e.response.status_code == 429


@pytest.mark.parametrize('marcatore', [
    {'type': 'insufficient_quota'}, {'code': 'credit_balance_exhausted'},
    {'code': 'billing_hard_limit_reached'}])
def test_429_marcatori_quota(monkeypatch, attese, marcatore):
    finto = _usa(monkeypatch, (429, {'error': marcatore}))
    _errore(CFG_OPENAI)
    assert len(finto.chiamate) == 1


def test_429_rate_limit_ritentato_poi_troppe_richieste(monkeypatch, attese):
    finto = _usa(monkeypatch, (429, {'error': {'type': 'rate_limit_exceeded'}}))
    e = _errore(CFG_OPENAI)
    assert len(finto.chiamate) == 4
    assert attese == [2, 6, 15]
    assert str(e) == 'Troppe richieste a OpenAI: riprova fra qualche minuto.'


def test_429_corpo_non_json_ritentato(monkeypatch, attese):
    risposta = httpx.Response(429, content=b'<html>',
                              request=httpx.Request('POST', 'https://x.test/'))
    monkeypatch.setattr(ai_service.httpx, 'post', lambda *a, **k: risposta)
    _errore(CFG_OPENAI)
    assert attese == [2, 6, 15]


def test_gemini_429_resta_ritentato(monkeypatch, attese):
    finto = _usa(monkeypatch, (429, {'error': {'status': 'RESOURCE_EXHAUSTED'}}))
    e = _errore(CFG_GEMINI)
    assert len(finto.chiamate) == 4
    assert 'Troppe richieste a Gemini' in str(e)


def test_402_credito(monkeypatch, attese):
    _usa(monkeypatch, (402, {}))
    assert 'Credito Anthropic esaurito' in str(_errore(CFG_ANTHROPIC))


def test_400_anthropic_credit_balance(monkeypatch, attese):
    _usa(monkeypatch, (400, {'error': {
        'type': 'invalid_request_error',
        'message': 'Your credit balance is too low to access the API'}}))
    assert 'Credito Anthropic esaurito' in str(_errore(CFG_ANTHROPIC))


@pytest.mark.parametrize('status', [401, 403])
def test_401_403_messaggio_chiave_senza_chiave(monkeypatch, attese, status):
    _usa(monkeypatch, (status, {'error': {
        'message': 'Incorrect API key provided: sk-openai-finta. sk-proj-abcdefgh1234567890'}}))
    e = _errore(CFG_OPENAI)
    assert str(e) == 'Chiave API OpenAI non valida o senza permessi.'


def test_404_nome_modello(monkeypatch, attese):
    _usa(monkeypatch, (404, {'error': {'message': 'no'}}))
    assert str(_errore(CFG_GEMINI, 'gemini-9')) == \
        'Modello «gemini-9» non disponibile su Gemini.'


def test_5xx_messaggio(monkeypatch, attese):
    _usa(monkeypatch, (503, {}))
    assert str(_errore(CFG_ANTHROPIC)) == \
        'Servizio Anthropic non disponibile (HTTP 503): riprova più tardi.'


def test_locale_nome_provider(monkeypatch, attese):
    _usa(monkeypatch, (401, {}))
    assert 'server IA locale' in str(_errore(CFG_LOCALE))


def test_altri_4xx_messaggio_ripulito_dalle_chiavi(monkeypatch, attese):
    _usa(monkeypatch, (400, {'error': {'message':
        'bad: AIzaSyABCDEFGHIJKLMNOP1234 sk-proj-abcdefgh12345678 ok'}}))
    testo = str(_errore(CFG_ANTHROPIC))
    assert testo.startswith('Richiesta rifiutata da Anthropic (HTTP 400): bad:')
    assert 'sk-' not in testo and 'AIza' not in testo


def test_altri_4xx_tolto_il_valore_delle_intestazioni(monkeypatch, attese):
    _usa(monkeypatch, (400, {'error': {'message': 'header sk-ant-finta errato'}}))
    assert 'sk-ant-finta' not in str(_errore(CFG_ANTHROPIC))
    _usa(monkeypatch, (400, {'error': {'message': 'chiave-gemini-finta errata'}}))
    assert 'chiave-gemini-finta' not in str(_errore(CFG_GEMINI))


def test_altri_4xx_taglio_a_300(monkeypatch, attese):
    _usa(monkeypatch, (422, {'error': {'message': 'x' * 1000}}))
    assert len(str(_errore(CFG_OPENAI))) < 400


def test_nessun_url_nel_messaggio(monkeypatch, attese):
    _usa(monkeypatch, (400, {'error': {'message': 'ko'}}))
    assert 'esempio.test' not in str(_errore(CFG_OPENAI))


def test_read_timeout_ripetuto_messaggio_leggibile(monkeypatch, attese):
    _usa(monkeypatch, httpx.ReadTimeout('scaduto'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert str(info.value) == 'Il provider OpenAI non risponde (timeout)'
    assert info.value.timeout is True and info.value.provider == 'OpenAI'


def test_errore_di_rete_logga_la_classe_senza_url(monkeypatch, attese, caplog):
    _usa(monkeypatch, httpx.ConnectError('rifiutata https://segreto.test/v1?key=abc'))
    with caplog.at_level('WARNING', logger='medinventory.ai'):
        with pytest.raises(ErroreReteIA):
            _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    finali = [r.getMessage() for r in caplog.records if 'Errore di rete' in r.getMessage()]
    assert len(finali) == 1 and 'ConnectError' in finali[0] and 'OpenAI' in finali[0]
    assert 'segreto.test' not in caplog.text and 'key=abc' not in caplog.text


def test_connect_timeout_e_un_timeout(monkeypatch, attese):
    _usa(monkeypatch, httpx.ConnectTimeout('scaduto'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_GEMINI, 's', 'u', modello='gemini-2.0-flash', max_tokens=10)
    assert str(info.value) == 'Il provider Gemini non risponde (timeout)'
    assert attese == [2, 6, 15]


def test_connessione_rifiutata_dopo_i_tentativi(monkeypatch, attese):
    finto = _usa(monkeypatch, httpx.ConnectError('http://10.0.0.5:11434/v1 rifiutata'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
    assert str(info.value) == 'Il provider OpenAI non risponde (connessione non riuscita)'
    assert info.value.timeout is False
    assert '10.0.0.5' not in str(info.value)
    assert len(finto.chiamate) == 4


def test_errore_rete_provider_locale(monkeypatch, attese):
    _usa(monkeypatch, httpx.ConnectError('x'))
    with pytest.raises(ErroreReteIA) as info:
        _chiama_ia(CFG_LOCALE, 's', 'u', modello='llama3', max_tokens=10)
    assert str(info.value) == 'Il server IA locale non risponde (connessione non riuscita)'
    assert info.value.provider is None


def test_errore_rete_e_ancora_un_transport_error(monkeypatch, attese):
    _usa(monkeypatch, httpx.ConnectError('x'))
    with pytest.raises(httpx.TransportError):
        _chiama_ia(CFG_OPENAI, 's', 'u', modello='gpt-4.1', max_tokens=10)
