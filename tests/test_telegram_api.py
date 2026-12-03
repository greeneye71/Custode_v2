"""Test del client della Bot API: nessuna rete, solo httpx.MockTransport."""
import json
import logging

import httpx
import pytest

from telegram_api import (MAX_BYTE_FILE, TOKEN_ENV, ErroreTelegram,
                          TelegramAPI, token_da_ambiente)

TOKEN = '123456:FINTO-token-di-prova-abcdefghijklmnop'


def _api(gestore, **kw):
    richieste = []

    def wrapper(request):
        richieste.append(request)
        return gestore(request)

    return TelegramAPI(TOKEN, transport=httpx.MockTransport(wrapper), **kw), richieste


def _ok(risultato):
    return httpx.Response(200, json={'ok': True, 'result': risultato})


def test_get_me():
    api, _ = _api(lambda r: _ok({'username': 'custode_bot'}))
    assert api.get_me()['username'] == 'custode_bot'


def test_get_updates_parametri():
    api, richieste = _api(lambda r: _ok([{'update_id': 7}]))
    assert api.get_updates(7, 50) == [{'update_id': 7}]
    corpo = json.loads(richieste[0].content)
    assert corpo['offset'] == 7 and corpo['timeout'] == 50
    assert corpo['allowed_updates'] == ['message', 'callback_query']
    assert corpo['limit'] == 100
    assert richieste[0].extensions['timeout']['read'] == 60


def test_send_message_tastiera_senza_parse_mode():
    api, richieste = _api(lambda r: _ok({'message_id': 1}))
    tast = [[{'text': 'A', 'callback_data': 'a:1'}]]
    api.send_message(5, 'ciao', tast)
    corpo = json.loads(richieste[0].content)
    assert corpo['reply_markup'] == {'inline_keyboard': tast}
    assert 'parse_mode' not in corpo and corpo['chat_id'] == 5


def test_answer_e_rimuovi_tastiera():
    api, richieste = _api(lambda r: _ok(True))
    api.answer_callback('cb1', 'fatto')
    api.rimuovi_tastiera(5, 9)
    assert richieste[0].url.path.endswith('/answerCallbackQuery')
    assert richieste[1].url.path.endswith('/editMessageReplyMarkup')
    assert json.loads(richieste[1].content)['message_id'] == 9


def test_errore_401_leggibile_senza_token():
    api, _ = _api(lambda r: httpx.Response(
        401, json={'ok': False, 'error_code': 401, 'description': 'Unauthorized'}))
    with pytest.raises(ErroreTelegram) as e:
        api.get_me()
    assert e.value.codice == 401 and TOKEN not in str(e.value)
    assert str(e.value) == 'Token del bot rifiutato da Telegram.'


def test_errore_409():
    api, _ = _api(lambda r: httpx.Response(
        409, json={'ok': False, 'error_code': 409, 'description': 'Conflict'}))
    with pytest.raises(ErroreTelegram) as e:
        api.get_updates(None, 0)
    assert e.value.codice == 409 and 'webhook' in str(e.value)


def test_altro_errore_usa_description_ma_non_il_token():
    api, _ = _api(lambda r: httpx.Response(
        400, json={'ok': False, 'error_code': 400, 'description': 'Bad Request: chat not found'}))
    with pytest.raises(ErroreTelegram) as e:
        api.send_message(1, 'x')
    assert str(e.value) == 'Bad Request: chat not found' and e.value.codice == 400

    api, _ = _api(lambda r: httpx.Response(
        400, json={'ok': False, 'error_code': 400, 'description': f'boom {TOKEN}'}))
    with pytest.raises(ErroreTelegram) as e:
        api.send_message(1, 'x')
    assert str(e.value) == 'Errore Telegram 400' and TOKEN not in str(e.value)


def test_errore_di_rete_senza_token(caplog):
    def gestore(request):
        raise httpx.ConnectError(f'impossibile connettersi a {request.url}')

    api, _ = _api(gestore)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ErroreTelegram) as e:
        api.get_me()
    err = e.value
    assert 'ConnectError' in str(err) and 'non raggiungibile' in str(err)
    # P5: l'eccezione originale (con l'URL) non resta agganciata
    assert err.__cause__ is None and err.__suppress_context__ is True
    assert TOKEN not in str(err) and TOKEN not in repr(err)
    assert TOKEN not in caplog.text


def test_errore_di_rete_nello_scarico_senza_token():
    def gestore(request):
        if request.url.path.endswith('/getFile'):
            return _ok({'file_path': 'documents/f.pdf', 'file_size': 10})
        raise httpx.ReadError(f'errore su {request.url}')

    api, _ = _api(gestore)
    with pytest.raises(ErroreTelegram) as e:
        api.scarica('f1')
    assert e.value.__cause__ is None and e.value.__suppress_context__ is True
    assert TOKEN not in str(e.value) and TOKEN not in repr(e.value)


def test_log_httpx_senza_token(caplog):
    api, _ = _api(lambda r: _ok({'username': 'x'}))
    caplog.set_level(logging.INFO)
    api.get_me()
    assert TOKEN not in caplog.text
    assert logging.getLogger('httpx').level == logging.WARNING
    assert logging.getLogger('httpcore').level == logging.WARNING


def test_scarica_oltre_il_limite_senza_download():
    api, richieste = _api(lambda r: _ok(
        {'file_path': 'documents/f.pdf', 'file_size': 21 * 1024 * 1024}))
    with pytest.raises(ErroreTelegram) as e:
        api.scarica('f1')
    assert str(e.value) == 'File troppo grande (oltre 20 MB).'
    assert len(richieste) == 1


def test_scarica_interrotto_oltre_il_limite_in_streaming():
    def gestore(request):
        if request.url.path.endswith('/getFile'):
            return _ok({'file_path': 'documents/f.pdf'})
        return httpx.Response(200, content=b'x' * 5000)

    api, _ = _api(gestore)
    with pytest.raises(ErroreTelegram) as e:
        api.scarica('f1', massimo=1000)
    assert 'troppo grande' in str(e.value)


def test_scarica_contenuto():
    def gestore(request):
        if request.url.path.endswith('/getFile'):
            return _ok({'file_path': 'documents/f.pdf', 'file_size': 12})
        assert request.url.path == f'/file/bot{TOKEN}/documents/f.pdf'
        return httpx.Response(200, content=b'%PDF-1.4 ...')

    api, _ = _api(gestore)
    assert api.scarica('f1') == b'%PDF-1.4 ...'
    assert MAX_BYTE_FILE == 20 * 1024 * 1024


def test_token_da_ambiente():
    assert token_da_ambiente({}) is None
    assert token_da_ambiente({TOKEN_ENV: '  '}) is None
    assert token_da_ambiente({TOKEN_ENV: ' abc '}) == 'abc'


@pytest.mark.parametrize('eccezione', [httpx.InvalidURL, httpx.StreamError,
                                       httpx.ConnectError])
def test_eccezioni_non_httperror_senza_token(eccezione, caplog):
    def gestore(request):
        raise eccezione(f'problema con {request.url}')

    api, _ = _api(gestore)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ErroreTelegram) as e:
        api.get_me()
    err = e.value
    assert err.__cause__ is None and err.__suppress_context__ is True
    assert TOKEN not in str(err) and TOKEN not in repr(err)
    assert TOKEN not in caplog.text


def test_eccezione_streaming_nello_scarico_senza_token():
    def gestore(request):
        if request.url.path.endswith('/getFile'):
            return _ok({'file_path': 'documents/f.pdf'})
        raise httpx.StreamError(f'flusso rotto su {request.url}')

    api, _ = _api(gestore)
    with pytest.raises(ErroreTelegram) as e:
        api.scarica('f1')
    assert e.value.__cause__ is None
    assert TOKEN not in str(e.value) and TOKEN not in repr(e.value)


def test_scarica_stato_non_200():
    def gestore(request):
        if request.url.path.endswith('/getFile'):
            return _ok({'file_path': 'documents/f.pdf'})
        return httpx.Response(404, content=b'no')

    api, _ = _api(gestore)
    with pytest.raises(ErroreTelegram) as e:
        api.scarica('f1')
    assert e.value.codice == 404 and TOKEN not in str(e.value)


def test_scarica_senza_file_path():
    api, richieste = _api(lambda r: _ok({'file_size': 5}))
    with pytest.raises(ErroreTelegram) as e:
        api.scarica('f1')
    assert 'None' not in str(e.value) and len(richieste) == 1


def test_corpo_non_json():
    api, _ = _api(lambda r: httpx.Response(502, content=b'<html>bad gateway</html>'))
    with pytest.raises(ErroreTelegram) as e:
        api.get_me()
    assert e.value.codice == 502 and TOKEN not in str(e.value)


def test_errore_api_senza_codice_non_dice_none():
    err = TelegramAPI(TOKEN)._errore_api(None, None)
    assert 'None' not in str(err) and err.codice is None
