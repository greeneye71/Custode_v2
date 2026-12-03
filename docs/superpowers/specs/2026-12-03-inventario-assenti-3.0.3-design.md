# 3.0.3 — Apparecchi non presenti nell'inventario (design breve)

## Intento

Quando arriva un inventario per una divisione che ha già apparecchi, oggi
l'import aggiunge i nuovi e aggiorna quelli abbinati; quelli che nel file non ci
sono più restano attivi, con le loro scadenze. L'utente vuole saperlo, ma
**decidere a mano**: nessuna dismissione automatica. Vale per l'import da mail
(3.0.0), per l'import manuale e, dalla 3.1.0, per Telegram.

## Obiettivi

- Dopo l'analisi di un inventario, calcolare gli apparecchi della divisione che
  l'inventario non contiene e segnalarli.
- Segnalazione in tre gruppi:
  1. **non trovati**: apparecchi attivi (stato diverso da `dismesso`) della
     divisione di destinazione con matricola, non abbinati da nessuna riga
     dell'inventario;
  2. **senza matricola**: apparecchi attivi della divisione senza matricola e
     non abbinati — non confrontabili;
  3. **matricola quasi uguale**: coppie (apparecchio "non trovato", riga
     dell'inventario che creerebbe un apparecchio nuovo) con matricole
     normalizzate a distanza di modifica 1 e lunghezza ≥ 5. Probabile errore di
     lettura: la coppia esce dal gruppo 1 e viene mostrata qui.
- Normalizzazione della matricola: maiuscole, senza spazi, trattini, punti e
  barre.

## Non obiettivi / anti-obiettivi

- Nessuna scrittura sulle schede: niente dismissione, niente nota. Nessuna
  modifica di schema; l'annullamento resta invariato.
- La segnalazione **non** è un'anomalia bloccante: non ferma la conferma
  automatica.
- Anti-obiettivo: segnalare apparecchi di un'altra divisione o di un'altra
  struttura (fuori dal perimetro di chi riceve il messaggio).

## Decisioni prese

- "Abbinato" = l'id dell'apparecchio compare in `import_preview.apparecchio_match_id`
  di una riga dell'import (lo stesso abbinamento usato per l'esecuzione), non un
  secondo confronto per matricola.
- Più inventari della stessa divisione nello stesso messaggio: la segnalazione
  si calcola sull'unione delle loro righe, una sola volta (un inventario
  spezzato in due file non deve dare falsi "non trovati").
- Nessuna divisione di destinazione nota (struttura da assegnare): nessuna
  segnalazione finché la destinazione non c'è.
- Se **nessun** apparecchio della divisione risulta abbinato e la divisione ne
  ha almeno 5: avviso in testa "nessun apparecchio della divisione trovato
  nell'inventario: la divisione potrebbe essere sbagliata".
- Elenco per apparecchio: marca, modello, matricola, ubicazione, link alla
  scheda. Nella mail al massimo 50 righe per gruppo, poi "e altri N".
- Dove compare:
  - **mail di riepilogo ai superadmin**: sezione per file;
  - **risposta al mittente**: stessa sezione. È l'unica eccezione alla regola
    "il mittente non vede anomalie", accettata perché riguarda solo la sua
    divisione (dentro il suo perimetro);
  - **import manuale**: nell'anteprima, prima di confermare, e nella pagina
    dell'esito, con il link a ogni scheda per dismettere a mano.
- Calcolo in un modulo Flask-free (`inventario_assenti.py`, connessione
  `sqlite3` in ingresso), così lo riusano mail, import manuale e il bot.

## Approcci

- **A. Segnalazione sola** — scelto dall'utente: l'utente dismette a mano.
- B. Dismissione automatica con soglia e annullamento — scartato dall'utente:
  rischio di dismettere apparecchi buoni per un inventario parziale o letto
  male.

## Lasciato a chi costruisce

- Struttura dati del risultato e posizione esatta nell'anteprima.
- Distanza di modifica: implementazione semplice, nessuna dipendenza nuova.
- Testi esatti, in italiano.
