PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

-- ============================================
-- STRUTTURE
-- ============================================
CREATE TABLE IF NOT EXISTS strutture (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  nome                TEXT NOT NULL,
  codice              TEXT UNIQUE NOT NULL,
  descrizione         TEXT,
  tipo                TEXT DEFAULT 'altro'
                      CHECK(tipo IN ('ospedale','clinica_privata','rsa','ambulatorio',
                                     'poliambulatorio','laboratorio','altro')),
  indirizzo           TEXT,
  telefono            TEXT,
  email_notifiche     TEXT,
  pec                 TEXT,
  responsabile        TEXT,
  email_responsabile  TEXT,
  codice_fiscale      TEXT,
  partita_iva         TEXT,
  data_attivazione    DATE,
  scadenza_contratto  DATE,
  note                TEXT,
  logo_path           TEXT,
  modalita            TEXT NOT NULL DEFAULT 'standard'
                      CHECK(modalita IN ('standard', 'avanzata')),
  attiva              INTEGER DEFAULT 1,
  created_at          DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at          DATETIME DEFAULT CURRENT_TIMESTAMP,
  -- Interruttore del provider IA principale (2.9.1, schema_ia.py): lo scrive
  -- solo il superadmin, mai strutture_config.
  ia_principale_consentita INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_strutture_codice ON strutture(codice);
CREATE INDEX IF NOT EXISTS idx_strutture_attiva ON strutture(attiva);

-- ============================================
-- STRUTTURE_CONFIG (configurazione per-struttura)
-- ============================================
CREATE TABLE IF NOT EXISTS strutture_config (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  struttura_id INTEGER NOT NULL,
  chiave       TEXT NOT NULL,
  valore       TEXT,
  UNIQUE(struttura_id, chiave),
  FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_strutture_config_struttura ON strutture_config(struttura_id);

-- Chiavi valide: ai_provider, anthropic_api_key, ai_import_model,
-- ai_email_model, ai_local_base_url, ai_local_model,
-- report_frequenza, avvisi_scadenza_attivi, avvisi_scadenza_formato
-- Dalla 2.6.2 il server di posta e' solo di sistema: nessuna chiave smtp_*
-- vive qui. La migrazione in models.apply_schema_updates() le cancella.

-- ============================================
-- API_TOKENS
-- ============================================
CREATE TABLE IF NOT EXISTS api_tokens (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  struttura_id    INTEGER NOT NULL,
  nome            TEXT NOT NULL,
  token_hash      TEXT UNIQUE NOT NULL,
  scopes          TEXT DEFAULT 'read',
  ultimo_utilizzo DATETIME,
  scadenza        DATE,
  attivo          INTEGER DEFAULT 1,
  -- FK verso utenti (definita più avanti nel file - SQLite valida FK solo a runtime DML)
  created_by      INTEGER,
  created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE CASCADE,
  FOREIGN KEY (created_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_api_tokens_struttura ON api_tokens(struttura_id);
CREATE INDEX IF NOT EXISTS idx_api_tokens_hash ON api_tokens(token_hash);

-- ============================================
-- LOGIN_ATTEMPTS (rate limiting)
-- ============================================
CREATE TABLE IF NOT EXISTS login_attempts (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ip_address TEXT NOT NULL,
  email      TEXT,
  -- 'reset' e' la richiesta di password dimenticata (2.6.2). Ha un valore
  -- proprio e non riusa 'fallito' apposta: contarla fra i tentativi falliti
  -- significherebbe che cinque richieste di reset bloccano il LOGIN da
  -- quell'IP per un quarto d'ora, e dietro un tunnel dove i client si
  -- presentano tutti con lo stesso indirizzo sarebbe la serratura
  -- dell'installazione in mano a chiunque passi.
  esito      TEXT NOT NULL CHECK(esito IN ('fallito', 'bloccato', 'riuscito', 'reset')),
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_login_attempts_ip    ON login_attempts(ip_address, created_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts_email ON login_attempts(email, created_at);

-- ============================================
-- DIVISIONI
-- ============================================
CREATE TABLE IF NOT EXISTS divisioni (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  nome TEXT NOT NULL,
  codice TEXT NOT NULL,
  colore TEXT DEFAULT '#0ea5e9',
  descrizione TEXT,
  attiva INTEGER DEFAULT 1,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  struttura_id INTEGER NOT NULL,
  indirizzo TEXT,
  email TEXT,
  telefono TEXT,
  responsabile TEXT,
  UNIQUE(struttura_id, nome),
  UNIQUE(struttura_id, codice),
  FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_divisioni_codice ON divisioni(codice);
CREATE INDEX IF NOT EXISTS idx_divisioni_attiva ON divisioni(attiva);

-- ============================================
-- UTENTI
-- ============================================
CREATE TABLE IF NOT EXISTS utenti (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  nome TEXT NOT NULL,
  cognome TEXT NOT NULL,
  ruolo TEXT NOT NULL CHECK(ruolo IN ('superadmin', 'admin', 'utente', 'tecnico')),
  divisione_default_id INTEGER,
  attivo INTEGER DEFAULT 1,
  primo_accesso INTEGER DEFAULT 1,
  ultimo_accesso DATETIME,
  telegram_id INTEGER,
  telegram_collegato_il TEXT,
  telegram_codice_hash TEXT,
  telegram_codice_scade TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  struttura_id INTEGER,   -- NULL per superadmin
  -- RESTRICT e non SET NULL: azzerare il campo lascia un admin senza scope,
  -- che fino alla 2.6 significava vedere gli apparecchi di tutte le strutture.
  -- Chi elimina una struttura deve cancellarne prima gli utenti (lo fa
  -- struttura_service.rimuovi_strutture).
  -- Valorizzata = utente cancellato: l'account e' distrutto ma la riga resta,
  -- perche' otto colonne *_by referenziano utenti(id) e su un registro di
  -- elettromedicali "chi ha inserito questo apparecchio" non deve sparire.
  eliminato_il DATETIME,
  -- Password temporanea del reset dalla schermata di accesso (2.6.2). Vale
  -- ACCANTO a password_hash, non al suo posto: sulla pagina di accesso
  -- chiunque puo' digitare l'indirizzo di un collega, e una temporanea che
  -- sostituisse la vecchia sarebbe il modo di buttarlo fuori dal suo account.
  reset_hash TEXT,
  reset_scadenza DATETIME,
  FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE RESTRICT,
  FOREIGN KEY (divisione_default_id) REFERENCES divisioni(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_utenti_email ON utenti(email);
CREATE INDEX IF NOT EXISTS idx_utenti_ruolo ON utenti(ruolo);
CREATE INDEX IF NOT EXISTS idx_utenti_attivo ON utenti(attivo);

-- ============================================
-- UTENTI_DIVISIONI (associazione N:M)
-- ============================================
CREATE TABLE IF NOT EXISTS utenti_divisioni (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  utente_id INTEGER NOT NULL,
  divisione_id INTEGER NOT NULL,
  ruolo_divisione TEXT NOT NULL CHECK(ruolo_divisione IN ('admin', 'utente')),
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (utente_id) REFERENCES utenti(id) ON DELETE CASCADE,
  FOREIGN KEY (divisione_id) REFERENCES divisioni(id) ON DELETE CASCADE,
  UNIQUE(utente_id, divisione_id)
);

CREATE INDEX IF NOT EXISTS idx_utenti_divisioni_utente ON utenti_divisioni(utente_id);
CREATE INDEX IF NOT EXISTS idx_utenti_divisioni_divisione ON utenti_divisioni(divisione_id);

-- ============================================
-- TECNICI_STRUTTURE (strutture accessibili per tecnico)
-- ============================================
CREATE TABLE IF NOT EXISTS tecnici_strutture (
  tecnico_id   INTEGER NOT NULL,
  struttura_id INTEGER NOT NULL,
  PRIMARY KEY (tecnico_id, struttura_id),
  FOREIGN KEY (tecnico_id)   REFERENCES utenti(id) ON DELETE CASCADE,
  FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_tecnici_strutture_tecnico   ON tecnici_strutture(tecnico_id);
CREATE INDEX IF NOT EXISTS idx_tecnici_strutture_struttura ON tecnici_strutture(struttura_id);

-- ============================================
-- SESSIONI
-- ============================================
CREATE TABLE IF NOT EXISTS sessioni (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  utente_id INTEGER NOT NULL,
  token TEXT UNIQUE NOT NULL,
  expires_at DATETIME NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (utente_id) REFERENCES utenti(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessioni_token ON sessioni(token);
CREATE INDEX IF NOT EXISTS idx_sessioni_utente ON sessioni(utente_id);
CREATE INDEX IF NOT EXISTS idx_sessioni_expires ON sessioni(expires_at);

-- ============================================
-- APPARECCHI
-- ============================================
CREATE TABLE IF NOT EXISTS apparecchi (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  divisione_id INTEGER NOT NULL,
  descrizione TEXT,
  matricola TEXT NOT NULL,
  numero_inventario TEXT,
  marca TEXT NOT NULL,
  modello TEXT NOT NULL,
  anno_fabbricazione INTEGER,
  classificazione TEXT CHECK(classificazione IN ('I', 'IIa', 'IIb', 'III')),
  ubicazione TEXT,
  stato TEXT DEFAULT 'funzionante' CHECK(stato IN ('funzionante', 'in_manutenzione', 'dismesso', 'da_sostituire')),
  connesso_rete INTEGER DEFAULT 0,
  ip_address TEXT,
  mac_address TEXT,
  hostname TEXT,
  porta INTEGER,
  protocollo TEXT,
  url_interfaccia TEXT,
  fornitore TEXT,
  codice_fornitore TEXT,
  garanzia_scadenza DATE,
  contratto_manutenzione TEXT,
  note TEXT,
  foto_path TEXT,
  created_by INTEGER,
  updated_by INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  struttura_id INTEGER NOT NULL,
  import_id INTEGER REFERENCES import_history(id) ON DELETE SET NULL,
  UNIQUE(struttura_id, modello, matricola),
  FOREIGN KEY (struttura_id) REFERENCES strutture(id),
  FOREIGN KEY (divisione_id) REFERENCES divisioni(id),
  FOREIGN KEY (created_by) REFERENCES utenti(id),
  FOREIGN KEY (updated_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_apparecchi_divisione ON apparecchi(divisione_id);
CREATE INDEX IF NOT EXISTS idx_apparecchi_descrizione ON apparecchi(descrizione);
CREATE INDEX IF NOT EXISTS idx_apparecchi_matricola ON apparecchi(matricola);
CREATE INDEX IF NOT EXISTS idx_apparecchi_stato ON apparecchi(stato);
CREATE INDEX IF NOT EXISTS idx_apparecchi_marca ON apparecchi(marca);
CREATE INDEX IF NOT EXISTS idx_apparecchi_ubicazione ON apparecchi(ubicazione);
CREATE INDEX IF NOT EXISTS idx_apparecchi_ip ON apparecchi(ip_address);
CREATE INDEX IF NOT EXISTS idx_apparecchi_numero_inventario ON apparecchi(numero_inventario);

-- ============================================
-- MANUTENZIONI
-- ============================================
CREATE TABLE IF NOT EXISTS manutenzioni (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  apparecchio_id INTEGER NOT NULL,
  tipo TEXT NOT NULL CHECK(tipo IN ('preventiva', 'correttiva', 'verifica', 'calibrazione')),
  data_intervento DATE NOT NULL,
  prossima_scadenza DATE,
  periodicita_giorni INTEGER,
  tecnico_ditta TEXT,
  descrizione TEXT,
  esito TEXT,
  costo DECIMAL(10,2),
  verbale_path TEXT,
  created_by INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  import_id INTEGER REFERENCES import_history(id) ON DELETE SET NULL,
  FOREIGN KEY (apparecchio_id) REFERENCES apparecchi(id) ON DELETE CASCADE,
  FOREIGN KEY (created_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_manutenzioni_apparecchio ON manutenzioni(apparecchio_id);
CREATE INDEX IF NOT EXISTS idx_manutenzioni_tipo ON manutenzioni(tipo);
CREATE INDEX IF NOT EXISTS idx_manutenzioni_scadenza ON manutenzioni(prossima_scadenza);
CREATE INDEX IF NOT EXISTS idx_manutenzioni_data ON manutenzioni(data_intervento);

-- ============================================
-- DOCUMENTI
-- ============================================
CREATE TABLE IF NOT EXISTS documenti (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  apparecchio_id INTEGER NOT NULL,
  tipo TEXT NOT NULL CHECK(tipo IN ('manuale', 'certificato', 'foto', 'report')),
  filename TEXT NOT NULL,
  filepath TEXT NOT NULL,
  filesize INTEGER,
  uploaded_by INTEGER,
  uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (apparecchio_id) REFERENCES apparecchi(id) ON DELETE CASCADE,
  FOREIGN KEY (uploaded_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_documenti_apparecchio ON documenti(apparecchio_id);
CREATE INDEX IF NOT EXISTS idx_documenti_tipo ON documenti(tipo);

-- ============================================
-- ACCESSORI
-- ============================================
CREATE TABLE IF NOT EXISTS accessori (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  apparecchio_id INTEGER NOT NULL,
  descrizione TEXT NOT NULL,
  produttore TEXT,
  modello TEXT,
  matricola TEXT,
  created_by INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (apparecchio_id) REFERENCES apparecchi(id) ON DELETE CASCADE,
  FOREIGN KEY (created_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_accessori_apparecchio ON accessori(apparecchio_id);

-- ============================================
-- IMPORT_HISTORY
-- ============================================
CREATE TABLE IF NOT EXISTS verifiche (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  apparecchio_id INTEGER NOT NULL,
  data_verifica DATE NOT NULL,
  prossima_scadenza DATE,
  periodicita_giorni INTEGER DEFAULT 365,
  esito TEXT NOT NULL CHECK(esito IN ('positivo', 'negativo', 'con_riserva')),
  tecnico_ditta TEXT,
  note TEXT,
  documento_path TEXT,
  created_by INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  import_id INTEGER REFERENCES import_history(id) ON DELETE SET NULL,
  FOREIGN KEY (apparecchio_id) REFERENCES apparecchi(id) ON DELETE CASCADE,
  FOREIGN KEY (created_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_verifiche_apparecchio ON verifiche(apparecchio_id);
CREATE INDEX IF NOT EXISTS idx_verifiche_scadenza ON verifiche(prossima_scadenza);
CREATE INDEX IF NOT EXISTS idx_verifiche_data ON verifiche(data_verifica);

CREATE TABLE IF NOT EXISTS import_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tipo_import TEXT NOT NULL CHECK(tipo_import IN ('inventario', 'verbale_email', 'verbale_manutenzione', 'verifica_elettrica')),
  filename TEXT NOT NULL,
  filepath TEXT NOT NULL,
  tipo_documento TEXT,
  divisione_id INTEGER,
  struttura_id INTEGER,
  email_from TEXT,
  email_subject TEXT,
  totale_righe INTEGER,
  righe_importate INTEGER,
  righe_errori INTEGER,
  stato TEXT CHECK(stato IN ('pending', 'processing', 'completed', 'failed')),
  ai_prompt TEXT,
  ai_response TEXT,
  errori_dettaglio TEXT,
  imported_by INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  completed_at DATETIME,
  hash_sha256 TEXT,
  conferma_automatica INTEGER NOT NULL DEFAULT 0,
  riconoscimento TEXT,
  attesa_inventario_fino TEXT,
  annullato_il TEXT,
  canale TEXT,
  FOREIGN KEY (divisione_id) REFERENCES divisioni(id),
  FOREIGN KEY (struttura_id) REFERENCES strutture(id),
  FOREIGN KEY (imported_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_import_history_tipo ON import_history(tipo_import);
CREATE INDEX IF NOT EXISTS idx_import_history_stato ON import_history(stato);
CREATE INDEX IF NOT EXISTS idx_import_history_created ON import_history(created_at);

-- ============================================
-- IMPORT_PREVIEW
-- ============================================
CREATE TABLE IF NOT EXISTS import_preview (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  import_id INTEGER NOT NULL,
  riga_numero INTEGER,
  dati_estratti TEXT,
  apparecchio_match_id INTEGER,
  match_confidence DECIMAL(3,2),
  stato TEXT CHECK(stato IN ('pending', 'approved', 'rejected', 'imported')),
  note_revisione TEXT,
  FOREIGN KEY (import_id) REFERENCES import_history(id) ON DELETE CASCADE,
  FOREIGN KEY (apparecchio_match_id) REFERENCES apparecchi(id)
);

CREATE INDEX IF NOT EXISTS idx_import_preview_import ON import_preview(import_id);
CREATE INDEX IF NOT EXISTS idx_import_preview_stato ON import_preview(stato);

-- ============================================
-- EMAIL_CONFIG
-- ============================================
CREATE TABLE IF NOT EXISTS email_config (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  divisione_id INTEGER,
  email_account TEXT NOT NULL,
  email_password_encrypted TEXT NOT NULL,
  imap_server TEXT NOT NULL,
  imap_port INTEGER DEFAULT 993,
  check_interval_minutes INTEGER DEFAULT 15,
  attivo INTEGER DEFAULT 1,
  ultima_verifica DATETIME,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (divisione_id) REFERENCES divisioni(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_email_config_divisione ON email_config(divisione_id);
CREATE INDEX IF NOT EXISTS idx_email_config_attivo ON email_config(attivo);

-- ============================================
-- LOG_ATTIVITA
-- ============================================
CREATE TABLE IF NOT EXISTS log_attivita (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  utente_id INTEGER,
  azione TEXT NOT NULL,
  entita TEXT NOT NULL,
  entita_id INTEGER,
  dettagli TEXT,
  ip_address TEXT,
  struttura_id INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (struttura_id) REFERENCES strutture(id),
  FOREIGN KEY (utente_id) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_log_utente ON log_attivita(utente_id);
CREATE INDEX IF NOT EXISTS idx_log_entita ON log_attivita(entita, entita_id);
CREATE INDEX IF NOT EXISTS idx_log_data ON log_attivita(created_at);
CREATE INDEX IF NOT EXISTS idx_log_struttura ON log_attivita(struttura_id);
CREATE INDEX IF NOT EXISTS idx_apparecchi_struttura ON apparecchi(struttura_id);

-- ============================================
-- VISTA: prossime_scadenze (manutenzioni + verifiche)
-- ============================================
CREATE VIEW IF NOT EXISTS prossime_scadenze AS
SELECT
  a.id AS apparecchio_id,
  a.struttura_id,
  a.divisione_id,
  a.descrizione,
  a.marca,
  a.modello,
  a.matricola,
  a.ubicazione,
  m.id AS manutenzione_id,
  m.id AS record_id,
  'manutenzione' AS tipo_record,
  m.tipo AS tipo_manutenzione,
  m.prossima_scadenza,
  CAST((julianday(m.prossima_scadenza) - julianday('now')) AS INTEGER) AS giorni_rimasti,
  CASE
    WHEN julianday(m.prossima_scadenza) - julianday('now') < 0  THEN 'scaduto'
    WHEN julianday(m.prossima_scadenza) - julianday('now') <= 7  THEN 'urgente'
    WHEN julianday(m.prossima_scadenza) - julianday('now') <= 15 THEN 'attenzione'
    WHEN julianday(m.prossima_scadenza) - julianday('now') <= 30 THEN 'avviso'
    ELSE 'ok'
  END AS priorita
FROM apparecchi a
INNER JOIN manutenzioni m ON a.id = m.apparecchio_id
WHERE a.stato != 'dismesso'
  AND m.prossima_scadenza IS NOT NULL
  AND m.id = (
    SELECT m2.id FROM manutenzioni m2
    WHERE m2.apparecchio_id = m.apparecchio_id
      AND m2.tipo = m.tipo
    ORDER BY m2.data_intervento DESC, m2.id DESC
    LIMIT 1
  )

UNION ALL

SELECT
  a.id AS apparecchio_id,
  a.struttura_id,
  a.divisione_id,
  a.descrizione,
  a.marca,
  a.modello,
  a.matricola,
  a.ubicazione,
  NULL AS manutenzione_id,
  v.id AS record_id,
  'verifica' AS tipo_record,
  'verifica_elettrica' AS tipo_manutenzione,
  v.prossima_scadenza,
  CAST((julianday(v.prossima_scadenza) - julianday('now')) AS INTEGER) AS giorni_rimasti,
  CASE
    WHEN julianday(v.prossima_scadenza) - julianday('now') < 0  THEN 'scaduto'
    WHEN julianday(v.prossima_scadenza) - julianday('now') <= 7  THEN 'urgente'
    WHEN julianday(v.prossima_scadenza) - julianday('now') <= 15 THEN 'attenzione'
    WHEN julianday(v.prossima_scadenza) - julianday('now') <= 30 THEN 'avviso'
    ELSE 'ok'
  END AS priorita
FROM apparecchi a
INNER JOIN verifiche v ON a.id = v.apparecchio_id
WHERE a.stato != 'dismesso'
  AND v.prossima_scadenza IS NOT NULL
  AND v.id = (
    SELECT v2.id FROM verifiche v2
    WHERE v2.apparecchio_id = v.apparecchio_id
    ORDER BY v2.data_verifica DESC, v2.id DESC
    LIMIT 1
  )

ORDER BY prossima_scadenza ASC;

-- ============================================
-- IMPIANTI (2.7.0)
-- ============================================
CREATE TABLE IF NOT EXISTS manutentori (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    struttura_id INTEGER NOT NULL,
    ragione_sociale TEXT NOT NULL,
    indirizzo TEXT,
    telefono TEXT,
    email TEXT,
    partita_iva TEXT,
    note TEXT,
    attivo INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE CASCADE,
    UNIQUE (struttura_id, ragione_sociale)
);

CREATE INDEX IF NOT EXISTS idx_manutentori_struttura ON manutentori(struttura_id);
CREATE INDEX IF NOT EXISTS idx_manutentori_attivo ON manutentori(attivo);

CREATE TABLE IF NOT EXISTS impianti (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    struttura_id INTEGER NOT NULL,
    divisione_id INTEGER NOT NULL,
    nome TEXT NOT NULL,
    tipo TEXT NOT NULL DEFAULT 'altro' CHECK(tipo IN (
        'elettrico', 'idraulico', 'riscaldamento', 'climatizzazione',
        'antincendio', 'gas_medicali', 'ascensori', 'rete_dati', 'altro')),
    tipo_custom TEXT,
    descrizione TEXT,
    ubicazione TEXT,
    anno_installazione INTEGER,
    identificativo TEXT,
    stato TEXT NOT NULL DEFAULT 'attivo' CHECK(stato IN (
        'attivo', 'in_manutenzione', 'fuori_servizio', 'dismesso')),
    manutentore_id INTEGER,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    created_by INTEGER,
    updated_by INTEGER,
    FOREIGN KEY (struttura_id) REFERENCES strutture(id) ON DELETE CASCADE,
    FOREIGN KEY (divisione_id) REFERENCES divisioni(id) ON DELETE RESTRICT,
    FOREIGN KEY (manutentore_id) REFERENCES manutentori(id) ON DELETE SET NULL,
    FOREIGN KEY (created_by) REFERENCES utenti(id),
    FOREIGN KEY (updated_by) REFERENCES utenti(id),
    UNIQUE (struttura_id, nome)
);

CREATE INDEX IF NOT EXISTS idx_impianti_struttura ON impianti(struttura_id);
CREATE INDEX IF NOT EXISTS idx_impianti_divisione ON impianti(divisione_id);
CREATE INDEX IF NOT EXISTS idx_impianti_tipo ON impianti(tipo);
CREATE INDEX IF NOT EXISTS idx_impianti_stato ON impianti(stato);

CREATE TABLE IF NOT EXISTS impianti_componenti (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    impianto_id INTEGER NOT NULL,
    descrizione TEXT NOT NULL,
    marca TEXT,
    modello TEXT,
    matricola TEXT,
    ubicazione TEXT,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (impianto_id) REFERENCES impianti(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_impianti_componenti_impianto ON impianti_componenti(impianto_id);

CREATE TABLE IF NOT EXISTS impianti_documenti (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    impianto_id INTEGER NOT NULL,
    tipo TEXT NOT NULL DEFAULT 'altro' CHECK(tipo IN (
        'progetto', 'dichiarazione_conformita', 'collaudo', 'certificato',
        'libretto', 'planimetria', 'verbale', 'altro')),
    descrizione TEXT,
    data_documento DATE,
    emittente_ragione_sociale TEXT,
    emittente_indirizzo TEXT,
    emittente_telefono TEXT,
    emittente_email TEXT,
    filename TEXT NOT NULL,
    filepath TEXT NOT NULL,
    filesize INTEGER,
    uploaded_by INTEGER,
    uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (impianto_id) REFERENCES impianti(id) ON DELETE CASCADE,
    FOREIGN KEY (uploaded_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_impianti_documenti_impianto ON impianti_documenti(impianto_id);
CREATE INDEX IF NOT EXISTS idx_impianti_documenti_tipo ON impianti_documenti(tipo);

CREATE TABLE IF NOT EXISTS impianti_scadenze (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    impianto_id INTEGER NOT NULL,
    componente_id INTEGER,
    nome TEXT NOT NULL,
    riferimento_normativo TEXT,
    periodicita_mesi INTEGER,
    prossima_scadenza DATE NOT NULL,
    giorni_anticipo INTEGER NOT NULL DEFAULT 30,
    email_extra TEXT,
    avvisa_manutentore INTEGER NOT NULL DEFAULT 1,
    attiva INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (impianto_id) REFERENCES impianti(id) ON DELETE CASCADE,
    FOREIGN KEY (componente_id) REFERENCES impianti_componenti(id)
        ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_impianti_scadenze_impianto ON impianti_scadenze(impianto_id);
CREATE INDEX IF NOT EXISTS idx_impianti_scadenze_prossima ON impianti_scadenze(prossima_scadenza);
CREATE INDEX IF NOT EXISTS idx_impianti_scadenze_attiva ON impianti_scadenze(attiva);

CREATE TABLE IF NOT EXISTS impianti_interventi (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    impianto_id INTEGER NOT NULL,
    scadenza_id INTEGER,
    componente_id INTEGER,
    tipo TEXT NOT NULL DEFAULT 'ordinaria' CHECK(tipo IN (
        'verifica', 'ordinaria', 'straordinaria', 'riparazione')),
    data_intervento DATE NOT NULL,
    esito TEXT CHECK(esito IN ('positivo', 'negativo', 'con_riserva')),
    manutentore_id INTEGER,
    tecnico_ditta TEXT,
    descrizione TEXT,
    costo REAL,
    verbale_path TEXT,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    created_by INTEGER,
    FOREIGN KEY (impianto_id) REFERENCES impianti(id) ON DELETE CASCADE,
    FOREIGN KEY (scadenza_id) REFERENCES impianti_scadenze(id)
        ON DELETE SET NULL,
    FOREIGN KEY (componente_id) REFERENCES impianti_componenti(id)
        ON DELETE SET NULL,
    FOREIGN KEY (manutentore_id) REFERENCES manutentori(id)
        ON DELETE SET NULL,
    FOREIGN KEY (created_by) REFERENCES utenti(id)
);

CREATE INDEX IF NOT EXISTS idx_impianti_interventi_impianto ON impianti_interventi(impianto_id);
CREATE INDEX IF NOT EXISTS idx_impianti_interventi_scadenza ON impianti_interventi(scadenza_id);
CREATE INDEX IF NOT EXISTS idx_impianti_interventi_data ON impianti_interventi(data_intervento);

CREATE TABLE IF NOT EXISTS impianti_avvisi_inviati (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scadenza_id INTEGER NOT NULL,
    soglia TEXT NOT NULL,
    scadenza_target DATE NOT NULL,
    destinatari TEXT,
    inviato_il DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (scadenza_id) REFERENCES impianti_scadenze(id)
        ON DELETE CASCADE,
    UNIQUE (scadenza_id, soglia, scadenza_target)
);

CREATE INDEX IF NOT EXISTS idx_impianti_avvisi_scadenza ON impianti_avvisi_inviati(scadenza_id);

-- La vista si ricrea a ogni avvio in apply_schema_updates(): cambiarne il
-- corpo in un rilascio successivo non richiede altro che modificare quelle
-- righe (qui e in models.py restano allineate).
CREATE VIEW IF NOT EXISTS prossime_scadenze_impianti AS
SELECT
  i.id AS impianto_id, i.struttura_id, i.divisione_id,
  i.nome AS impianto_nome, i.tipo, i.tipo_custom, i.ubicazione,
  s.id AS scadenza_id, s.nome AS scadenza_nome, s.riferimento_normativo,
  s.periodicita_mesi, s.giorni_anticipo,
  c.descrizione AS componente_descrizione,
  s.prossima_scadenza,
  CAST((julianday(s.prossima_scadenza) - julianday('now')) AS INTEGER)
      AS giorni_rimasti,
  CASE
    WHEN julianday(s.prossima_scadenza) - julianday('now') < 0  THEN 'scaduto'
    WHEN julianday(s.prossima_scadenza) - julianday('now') <= 7  THEN 'urgente'
    WHEN julianday(s.prossima_scadenza) - julianday('now') <= 15 THEN 'attenzione'
    WHEN julianday(s.prossima_scadenza) - julianday('now') <= 30 THEN 'avviso'
    ELSE 'ok'
  END AS priorita
FROM impianti i
INNER JOIN impianti_scadenze s ON i.id = s.impianto_id
LEFT JOIN impianti_componenti c ON c.id = s.componente_id
WHERE i.stato != 'dismesso'
  AND s.attiva = 1
ORDER BY s.prossima_scadenza ASC;

-- ============================================
-- REGISTRO USO DEL PROVIDER IA PRINCIPALE (2.9.1)
-- ============================================
-- Stesso DDL di schema_ia.DDL_TABELLE_IA (tests/test_uso_ia_registro.py
-- verifica che coincidano). Una riga per analisi pagata dal deployment.
CREATE TABLE IF NOT EXISTS uso_ia_principale (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  struttura_id INTEGER NOT NULL REFERENCES strutture(id) ON DELETE CASCADE,
  divisione_id INTEGER REFERENCES divisioni(id) ON DELETE SET NULL,
  utente_id INTEGER REFERENCES utenti(id) ON DELETE SET NULL,
  import_id INTEGER REFERENCES import_history(id) ON DELETE SET NULL,
  origine TEXT NOT NULL CHECK(origine IN ('import', 'email')),
  provider TEXT,
  modello TEXT,
  pagine INTEGER,
  token_input INTEGER,
  token_output INTEGER,
  creato_il TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_uso_ia_principale_struttura ON uso_ia_principale(struttura_id, creato_il);

-- La versione dello schema (PRAGMA user_version) non si dichiara qui: la alza
-- models.apply_schema_updates() solo quando colonne e tabelle esistono davvero.
