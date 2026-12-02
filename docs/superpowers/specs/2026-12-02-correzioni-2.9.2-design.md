# 2.9.2 — correzioni minori rimandate dalla 2.9.1 — design breve

Data: 2026-12-02. Approvato dall'utente in conversazione.

## Intento

Chiudere i minor rimasti aperti dopo la revisione finale della 2.9.1, prima di
nuove funzioni. Nessun cambio di comportamento visibile oltre a quelli elencati;
nessuna modifica di schema (resta `user_version` 291 → 292 solo se serve: non
serve).

## Voci

1. **"Modello non verificato" via email anche in UI.** Oggi per l'email finisce
   solo nel log; va anche in `errori_dettaglio` dell'import (`verbale_email`),
   come per l'import manuale.
2. **Budget di classificazione per i modelli che ragionano.**
   `_MAX_TOKENS_CLASSIFICAZIONE = 2048` va alzato con la stessa regola di
   `budget_analisi` (modelli che ragionano di default: Gemini 2.5 Pro, gpt-5,
   serie o, Claude con ragionamento).
3. **`_da_api` non deve uscire nel JSON** di admin.py (≈172-173) quando il test
   fallisce.
4. **Fetcher per nome via `globals()` e import di `_PROVIDER_CLOUD` privato
   da un altro modulo**: sostituire con una mappa esplicita e un nome pubblico.
5. **"Test & Salva" con modello vuoto (ereditato) di un'altra famiglia** rispetto
   al provider scelto: avviso leggibile prima del salvataggio (stessa regola di
   `messaggio_modello_incompatibile`, applicata al modello effettivo ereditato).
6. **Docstring di `_salva_modelli_struttura`** allineata alla regola R5 (confronto
   solo con un globale impostato esplicitamente).
7. **Errori di rete in italiano**: timeout e connessione dopo i tentativi diventano
   un errore leggibile ("Il provider {nome} non risponde (timeout)" /
   "(connessione non riuscita)"), stesso schema di `ErroreProviderIA`, senza URL.
8. **`test_la_versione_e_coerente_ovunque`** non deve dipendere dal `config.json`
   gitignored della macchina: confronta il file di esempio e `APP_VERSION`, e
   verifica il riallineamento di `config.json` in una cartella temporanea.
9. **Documentazione**: CHANGELOG precisa 3 tentativi (2/6/15 s) per errori
   transitori e 1 per il timeout di lettura; README.md (valori di `ai_provider`
   con gemini/openai, id modello aggiornati) e DOCUMENTAZIONE.md (chiavi Gemini e
   OpenAI) allineati.
10. **Rilascio 2.9.2**: versione in `app.py`, file di esempio, CHANGELOG,
    CLAUDE.md/AGENTS.md.

## Approcci

Una sola via sensata: correzioni puntuali, ciascuna con test prima del codice.

## Lasciato al builder

Raggruppamento in task, testi esatti dei messaggi dove non indicati.
