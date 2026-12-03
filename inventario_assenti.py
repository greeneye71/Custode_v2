"""
MedInventory - Apparecchi di una divisione non presenti in un inventario (3.0.3).

Dopo l'analisi di un inventario, gli apparecchi attivi della divisione di
destinazione che nessuna riga dell'inventario abbina restano attivi con le loro
scadenze. Qui si calcola solo la segnalazione: nessuna scrittura sulle schede,
la dismissione resta una decisione dell'utente.

Tre gruppi: non trovati; senza matricola (non confrontabili); matricola quasi
uguale a una riga dell'inventario che creerebbe un apparecchio nuovo (probabile
errore di lettura). Flask-free: riceve una connessione sqlite3, cosi' la usano
l'import da mail, l'import manuale e il bot.
"""

import json
import re
from dataclasses import dataclass, field

# Sotto questa lunghezza una differenza di un carattere non dice nulla.
LUNGHEZZA_MINIMA_QUASI_UGUALE = 5
# Con nessun apparecchio abbinato su almeno tanti attivi, la divisione
# riconosciuta e' probabilmente sbagliata.
SOGLIA_DIVISIONE_SBAGLIATA = 5
LIMITE_RIGHE_MAIL = 50

_SEPARATORI = re.compile(r'[\s\-./\\]+')


def normalizza_matricola(valore) -> str:
    """Maiuscole, senza spazi, trattini, punti e barre."""
    return _SEPARATORI.sub('', str(valore or '')).upper()


def quasi_uguali(a: str, b: str) -> bool:
    """Vero se due matricole normalizzate differiscono di una sola modifica.

    Una sostituzione, un inserimento o una cancellazione; uguali o troppo corte
    non contano.
    """
    if a == b or min(len(a), len(b)) < LUNGHEZZA_MINIMA_QUASI_UGUALE:
        return False
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    corta, lunga = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(corta) and corta[i] == lunga[i]:
        i += 1
    return corta[i:] == lunga[i + 1:]


@dataclass(frozen=True)
class Apparecchio:
    id: int
    marca: str
    modello: str
    matricola: str
    ubicazione: str


@dataclass(frozen=True)
class QuasiUguale:
    apparecchio: Apparecchio
    matricola_inventario: str


@dataclass
class Assenti:
    non_trovati: list = field(default_factory=list)
    senza_matricola: list = field(default_factory=list)
    quasi_uguali: list = field(default_factory=list)
    divisione_sbagliata: bool = False

    @property
    def vuota(self) -> bool:
        return not (self.non_trovati or self.senza_matricola or self.quasi_uguali
                    or self.divisione_sbagliata)

    @property
    def totale(self) -> int:
        return len(self.non_trovati) + len(self.senza_matricola) + len(self.quasi_uguali)


def _segnaposto(valori):
    return ','.join('?' * len(valori))


def calcola(conn, divisione_id, import_ids):
    """La segnalazione per gli import `import_ids` sulla divisione `divisione_id`.

    `None` senza divisione (struttura o divisione ancora da assegnare) o senza
    import. Abbinati: gli apparecchi in `import_preview.apparecchio_match_id` di
    quelle righe e quelli inseriti da quegli import (`apparecchi.import_id`),
    altrimenti un inventario confermato da solo segnalerebbe i propri nuovi.
    """
    if divisione_id is None or not import_ids:
        return None
    ids = [int(i) for i in import_ids]
    ph = _segnaposto(ids)

    attivi = [Apparecchio(r[0], r[1] or '', r[2] or '', r[3] or '', r[4] or '')
              for r in conn.execute(
                  "SELECT id, marca, modello, matricola, ubicazione FROM apparecchi "
                  "WHERE divisione_id = ? AND stato != 'dismesso' "
                  "ORDER BY marca, modello, matricola, id", (divisione_id,))]

    abbinati = {r[0] for r in conn.execute(
        f"SELECT apparecchio_match_id FROM import_preview WHERE import_id IN ({ph}) "
        "AND apparecchio_match_id IS NOT NULL", ids)}
    abbinati |= {r[0] for r in conn.execute(
        f"SELECT id FROM apparecchi WHERE import_id IN ({ph})", ids)}

    # Matricole delle righe non abbinate, per lunghezza: il confronto guarda
    # solo le lunghezze L-1, L, L+1, cosi' una divisione grande non costa
    # attivi x righe chiamate a ogni apertura dell'anteprima.
    nel_file = {}
    for (dati,) in conn.execute(
            f"SELECT dati_estratti FROM import_preview WHERE import_id IN ({ph}) "
            "AND apparecchio_match_id IS NULL ORDER BY import_id, riga_numero", ids):
        try:
            matricola = (json.loads(dati or '{}') or {}).get('matricola')
        except (ValueError, TypeError, AttributeError):
            continue
        normalizzata = normalizza_matricola(matricola)
        if normalizzata:
            nel_file.setdefault(len(normalizzata), []).append(
                (normalizzata, str(matricola).strip()))

    esito = Assenti()
    for app in attivi:
        if app.id in abbinati:
            continue
        propria = normalizza_matricola(app.matricola)
        if not propria:
            esito.senza_matricola.append(app)
            continue
        # Uguale dopo la normalizzazione (SN-1234 / sn1234) o ambigua: l'abbinamento
        # dell'import cerca la matricola esatta, quindi la riga non l'ha presa e
        # creerebbe un doppione. Stesso gruppo degli errori di lettura.
        candidate = [c for n in (len(propria) - 1, len(propria), len(propria) + 1)
                     for c in nel_file.get(n, ())]
        simile = next((originale for norm, originale in candidate
                       if norm == propria or quasi_uguali(propria, norm)), None)
        if simile is not None:
            esito.quasi_uguali.append(QuasiUguale(app, simile))
        else:
            esito.non_trovati.append(app)

    nessuno_abbinato = not any(a.id in abbinati for a in attivi)
    esito.divisione_sbagliata = (nessuno_abbinato
                                 and len(attivi) >= SOGLIA_DIVISIONE_SBAGLIATA)
    return esito


def _una_riga(valore):
    return ' '.join(str(valore or '').split())


def _descrivi(app, con_link=True):
    testo = f"{_una_riga(app.marca)} {_una_riga(app.modello)}".strip()
    testo += f", matricola {_una_riga(app.matricola) or '(nessuna)'}"
    if app.ubicazione:
        testo += f", {_una_riga(app.ubicazione)}"
    return f"{testo} — /apparecchi/{int(app.id)}" if con_link else testo


def _gruppo(titolo, voci, limite):
    if not voci:
        return []
    righe = [f"  {titolo}:"]
    righe += [f"    - {v}" for v in voci[:limite]]
    if len(voci) > limite:
        righe.append(f"    e altri {len(voci) - limite}")
    return righe


def righe_testo(assenti: Assenti, limite: int = LIMITE_RIGHE_MAIL,
                con_link: bool = True) -> list:
    """Le righe della segnalazione per una mail di testo.

    `con_link=False` toglie il percorso interno (per i canali senza pagine).
    """
    def descr(a):
        return _descrivi(a, con_link)

    righe = []
    if assenti.divisione_sbagliata:
        righe.append("  Attenzione: nessun apparecchio della divisione è stato trovato "
                     "nell'inventario. La divisione potrebbe essere sbagliata.")
    righe += _gruppo("Non trovati",
                     [descr(a) for a in assenti.non_trovati], limite)
    righe += _gruppo("Matricola simile a una riga del file (possibile errore di lettura o doppione)",
                     [f"{descr(q.apparecchio)}; nel file: "
                      f"{_una_riga(q.matricola_inventario)}"
                      for q in assenti.quasi_uguali], limite)
    righe += _gruppo("Senza matricola (non confrontabili)",
                     [descr(a) for a in assenti.senza_matricola], limite)
    return righe
