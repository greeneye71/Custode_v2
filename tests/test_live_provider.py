"""Prove dal vivo contro Gemini e OpenAI.

Girano solo se la chiave e' nell'ambiente (GEMINI_API_KEY / OPENAI_API_KEY):
nella suite normale vengono saltate. Il modello si sceglie con
GEMINI_TEST_MODEL / OPENAI_TEST_MODEL, altrimenti il piu' economico tra
quelli elencati dall'API. Le chiavi non compaiono mai nei messaggi.
"""
import os

import pytest

import ai_service
import strutture_bp

_TESTO_INVENTARIO = (
    "Inventario reparto Cardiologia\n"
    "1. Defibrillatore Philips HeartStart FRx, matricola AB12345, "
    "anno 2019, stato funzionante\n"
    "2. Elettrocardiografo Mortara ELI 250, matricola MX998877, "
    "anno 2021, stato funzionante\n"
)

PROVIDER = {
    'gemini': ('GEMINI_API_KEY', 'gemini_api_key',
               strutture_bp._fetch_gemini_models, ('flash',)),
    'openai': ('OPENAI_API_KEY', 'openai_api_key',
               strutture_bp._fetch_openai_models, ('mini',)),
}


def _parametri():
    return [pytest.param(nome, marks=pytest.mark.skipif(
        not os.environ.get(var), reason=f'{var} non impostata'))
        for nome, (var, *_resto) in PROVIDER.items()]


@pytest.fixture(params=_parametri())
def provider(request):
    nome = request.param
    var, campo, fetch, preferiti = PROVIDER[nome]
    chiave = os.environ[var]
    ids, da_api = fetch(chiave)
    assert da_api, f'{nome}: elenco modelli non letto dall\'API'
    assert ids, f'{nome}: elenco modelli vuoto'
    modello = os.environ.get(f'{nome.upper()}_TEST_MODEL')
    if not modello:
        adatti = [m for m in ids if any(p in m for p in preferiti)]
        modello = sorted(adatti or ids, key=len)[0]
    cfg = {'provider': nome, campo: chiave,
           'model_import': modello, 'model_email': modello}
    return nome, cfg, modello, ids


def test_elenco_modelli_solo_chat(provider):
    nome, _cfg, _modello, ids = provider
    print(f'\n{nome}: {len(ids)} modelli, es. {ids[:8]}')
    assert not any('embedding' in m or 'image' in m or 'tts' in m for m in ids)


def test_configurazione_accettata(provider):
    _nome, cfg, _modello, _ids = provider
    for uso in ('import', 'email'):
        ok, errore = ai_service.check_ai_configured(cfg_ia=cfg, uso=uso)
        assert ok, errore


def test_chiamata_minima_con_token(provider):
    nome, cfg, modello, _ids = provider
    risposta = ai_service._chiama_ia(
        cfg, 'Rispondi solo con la parola OK.', 'Ping', modello=modello,
        max_tokens=ai_service.budget_analisi(nome, modello, 256))
    print(f'\n{nome}/{modello}: {risposta.testo!r} '
          f'in={risposta.token_input} out={risposta.token_output} '
          f'stop={risposta.motivo_stop}')
    assert 'OK' in risposta.testo.upper()
    assert risposta.token_input and risposta.token_output
    assert not risposta.troncata


def test_analisi_inventario_da_testo(provider):
    nome, cfg, modello, _ids = provider
    uso = ai_service.UsoIA()
    elenco, _grezzo = ai_service.analyze_inventory_with_ai(
        _TESTO_INVENTARIO, cfg, modello, uso=uso)
    print(f'\n{nome}/{modello}: {elenco} token in={uso.token_input} '
          f'out={uso.token_output}')
    matricole = {str(a.get('matricola', '')).upper() for a in elenco}
    assert {'AB12345', 'MX998877'} <= matricole
    assert uso.chiamate >= 1 and uso.token_input


def test_analisi_inventario_da_pdf(provider, tmp_path):
    from fpdf import FPDF
    nome, cfg, modello, _ids = provider
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font('Helvetica', size=11)
    for riga in _TESTO_INVENTARIO.splitlines():
        pdf.cell(0, 8, riga, new_x='LMARGIN', new_y='NEXT')
    percorso = tmp_path / 'inventario.pdf'
    pdf.output(str(percorso))
    elenco, _grezzo = ai_service.analyze_inventory_from_pdf_document(
        str(percorso), cfg, modello)
    print(f'\n{nome}/{modello} PDF: {elenco}')
    matricole = {str(a.get('matricola', '')).upper() for a in elenco}
    assert {'AB12345', 'MX998877'} <= matricole
