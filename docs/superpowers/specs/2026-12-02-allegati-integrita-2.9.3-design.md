# 2.9.3 — allegati mancanti e controllo di integrità — design breve

Data: 2026-12-02. Approvato dall'utente in conversazione.

## Intento

Sulla VM di produzione la diagnosi segnala 48 riferimenti ad allegati che non
esistono più sul disco e tre strutture senza amministratore attivo, ma nessuno
lo vede: la diagnosi gira solo nel timer del container e finisce nel log.
Obiettivo: rendere visibile lo stato del sistema al superadmin, avvisarlo quando
qualcosa non va, e dargli un modo sicuro per togliere i riferimenti agli
allegati mancanti.

## Obiettivi

1. **Pagina "Stato del sistema"** (`/admin/stato-sistema`,
   `@operazione_globale_required`): esito dell'ultima diagnosi (gli stessi
   controlli di `manutenzione_lib/diagnosi.py`: integrity_check, chiavi esterne,
   allegati mancanti, file orfani, strutture senza admin, ecc.), con data/ora,
   e un pulsante "Esegui ora".
2. **Diagnosi notturna nello scheduler dell'app** (non solo nel timer del
   container): salva l'esito (tabella o file di stato) e, se ci sono **errori**
   (non semplici avvisi) o se gli errori cambiano rispetto all'ultima mail, manda
   una mail ai superadmin via `posta.py`. Nessuna mail ripetuta ogni notte per lo
   stesso problema già segnalato.
3. **Rimozione dei riferimenti ad allegati mancanti — mai automatica.** Nella
   pagina Stato del sistema: elenco dei riferimenti mancanti (tabella, scheda,
   struttura, percorso), pulsante "Rimuovi riferimenti", poi **pagina di conferma**
   con il riepilogo e un secondo pulsante; solo superadmin. Effetto per tipo:
   - `documenti`, `impianti_documenti` (righe che sono solo un allegato): riga
     cancellata;
   - `apparecchi.foto_path`, `manutenzioni.verbale_path`,
     `verifiche.documento_path`, `impianti_interventi.verbale_path`,
     `strutture.logo_path`: colonna a NULL, la scheda resta;
   - `import_history.filepath` (NOT NULL): la riga resta, il file è segnato come
     non più disponibile (valore o nota decisi dal builder) e il download mostra
     un messaggio invece di un 404 grezzo.
   Tutto in una transazione; `log_attivita` con l'elenco dei percorsi rimossi.
4. **Protezione dalla cartella non montata**: la rimozione si rifiuta se la
   cartella uploads è vuota o assente, o se i mancanti superano una quota anomala
   dei riferimenti (es. > 50 %), con un messaggio che spiega di controllare il
   volume. Stesso principio di `pulisci_uploads._verifica_insieme_plausibile`.
5. **Elenco usato per la rimozione = elenco mostrato**: la conferma lavora sui
   riferimenti mostrati (ricalcolati e confrontati), non su un nuovo calcolo che
   potrebbe includere altro.

## Non obiettivi

- Pulizia automatica, di qualunque tipo.
- Cancellazione dei file orfani dalla UI (resta `pulisci_uploads.py`).
- Riparazione automatica del database.

## Anti-obiettivi

- Perdere riferimenti validi perché il volume non era montato.
- Un admin di struttura che vede lo stato di altre strutture o rimuove riferimenti.

## Vincoli

Le regole di CLAUDE.md (tenant, CSRF, `log_attivita`, italiano, `percorsi`,
Flask-free per `manutenzione_lib`). Riusare `COLONNE_ALLEGATI` e i controlli
esistenti, non riscriverli. Eventuale tabella di stato in
`apply_schema_updates()` + `migrate.py`, `user_version` 293.

## Approcci

- Scelto: pulsante con conferma del superadmin (richiesta esplicita dell'utente:
  "non deve essere assolutamente automatica").
- Scartato: pulizia notturna automatica con protezioni.

## Lasciato al builder

Dove salvare l'esito della diagnosi; layout della pagina; testo delle mail;
soglia esatta della protezione.
