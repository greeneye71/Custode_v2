# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**MedInventory v3.1.0** (Custode_v2) — Italian-language web application for managing medical devices (*apparecchi elettromedicali*) in healthcare facilities. Multi-tenant: one deployment hosts several *strutture* (facilities), each with its own divisions, users, data and AI configuration. Built for Windows LAN deployment by Studio Bergamaschi.

**Stack:** Flask 3.x + SQLite3 + HTMX + Bootstrap 5 + AI (Anthropic Claude / Google Gemini / OpenAI / Ollama / LM Studio)

## Running the Application

```bash
# Development (auto-reload, debug mode)
python app.py

# Production (Waitress WSGI, 8 threads, rotating logs)
python run_production.py

# First-time setup: initialize database schema + default admin user
python seed.py
# Default credentials: admin@medinventory.local / admin123

# Multi-tenant deployments also need a superadmin (seed.py only creates an admin)
python crea_superadmin.py

# Switch between single- and multi-struttura mode
python toggle_modalita.py --status

# Unified maintenance tool: status report, diagnostics, repairs
python manutenzione.py                  # status + diagnostics + interactive menu
python manutenzione.py diagnosi         # checks only; exit 1 on errors
python manutenzione.py utenti elenca    # users, with the state of each password hash
python manutenzione.py utenti azzera --nuovo-admin admin@example.it
python manutenzione.py --db OTHER/data/database.sqlite stato

# Import another installation's data as a new struttura (see below)
python importa_installazione.py <source-install-dir> --dry-run
```

No build step needed.

```bash
# Test suite (pytest). Circa quindici minuti: il round-trip di
# importa_installazione.py lancia lo script come sottoprocesso.
python -m pytest tests/ -q
```

## Importing another installation

`importa_installazione.py` absorbs a separate MedInventory installation — typically
a single-facility one already in service — into this deployment as a new struttura,
attachments included. The source is never modified: the tool reads a consistent
snapshot taken with `sqlite3.backup()`, so it works even against a running install.

The source may be on an older schema. Columns are resolved by introspection plus a
map of known renames (`RINOMINI`), missing columns get defaults, unknown ones are
reported and ignored; values outside the target's CHECK constraints are normalized
and listed. Add new renames to `RINOMINI` rather than writing per-version readers.

Behaviour worth knowing before changing it:
- `--dry-run` reports everything and writes nothing. The target DB is backed up
  automatically before any write, and the whole import is one transaction — files
  copied during a failed run are removed on rollback.
- Re-running is safe: each entity has a natural key (`apparecchi` by
  struttura+modello+matricola, `manutenzioni` by apparecchio+tipo+data, …) and a
  second run with `--in-struttura` skips everything. Creating a struttura whose
  name already exists is refused, with instructions.
- `utenti.email` is globally UNIQUE, so an already-present user is skipped and its
  references are remapped onto the existing account. A source `superadmin` is
  imported as `admin` of the new struttura — it must not gain global powers here.
- An `apparecchi.stato` the target does not know (e.g. `rottamato` from a customized
  install) falls back to the schema default, `funzionante` — an optimistic conversion
  that would silently put a retired device back among the active ones, deadlines
  included. The tool warns about it twice, before and after the import, and lists the
  affected devices by matricola; change the fallback in `VINCOLI` if that is wrong for
  a given migration.
- The 3.0.0 columns (`import_id`, `hash_sha256`, `conferma_automatica`, `riconoscimento`, `attesa_inventario_fino`, `annullato_il`) are not copied: they stay NULL/default on the imported rows.
- The 3.1.0 columns (`utenti.telegram_id`, `telegram_collegato_il`, `telegram_codice_hash`, `telegram_codice_scade`, `import_history.canale`) are not copied either: a Telegram link belongs to the person and the source's bot, so imported users must link again from "Il mio account".
- Not imported: `sessioni`, `login_attempts`, `api_tokens`, `email_config`,
  `import_preview`, `impianti_avvisi_inviati`, `uso_ia_principale`. They belong to
  the source deployment or are transient.

## Container deployment (Podman + Quadlet)

The Fedora deployment runs in a rootless Podman pod managed by Quadlet units (`deploy/podman/`, `Containerfile`). Full procedure: `docs/DEPLOYMENT.md` (read it in the repository on the host; `docs/` is not in the image).

- **State outside the sources.** Sources live in `/app`, state in the `custode-stato` volume mounted at `/stato`, selected by `MEDINVENTORY_RADICE=/stato`. Every state path must go through `percorsi.percorso()` instead of computing a root from `__file__`.
- **Names.** Pod `custode` (`custode-pod.service`), containers `custode-web` (app, `127.0.0.1:5000` inside the pod), `custode-lan` (nginx TLS) and `custode-tunnel` (cloudflared), volume `custode-stato`, image `localhost/custode:latest`, backups on the host in `/var/backups/custode`.
- **Maintenance CLIs** go through the `custode` wrapper, in four forms: `custode <script.py>` (app running), `custode manutenzione ...` (shortcut for `manutenzione.py`), `custode fermo <script.py>` (pod stopped, always restarted afterwards), `custode esterna <dir> <script.py>` (another installation, read-only, `--security-opt label=disable`).
- **Port 5000 is never published.** Only `8443:443` is (host 8443, above 1024: no sysctl change; nginx inside the pod stays on 443); outside access is the tunnel only.
- **Tunnel token** only as the Podman secret `custode-tunnel-token`, set via `configura.sh token` (hidden input). Never on a command line or in a file.
- **Telegram bot token** only as the Podman secret `custode-telegram-token`, set via `configura.sh telegram` (hidden input) and removed by `configura.sh telegram-off`. The secret reaches `custode-web` as `MEDINVENTORY_TELEGRAM_TOKEN` through the drop-in `deploy/podman/custode-web-telegram.conf` (installed as `custode-web.container.d/telegram.conf`), never through `custode-web.container`: without the secret the container would not start. No token, no bot thread.
- **`ca.key` never goes to a container**, a volume or a `podman` command; it stays in `/etc/pki/minventory-ca`.
- **SELinux labels.** `:Z` only on Custode's own folders; `--security-opt label=disable` on anyone else's.
- **Logs.** `journalctl CONTAINER_NAME=custode-web` (also `custode-lan`, `custode-tunnel`), never `journalctl --user`. Unit status: `systemctl --user -M custode@ status ...`.

## Configuration

Config is split in two files, merged at startup (`load_config()` in `app.py`, local wins):

- `config.json` — system defaults only (`version`, `database_path`, `uploads_path`, `backups_path`). Gitignored: `load_config()` creates it from `config.example.json` at first start, and rewrites `version` when the code is updated.
- `config.local.json` — everything the operator customizes. Auto-created from `config.local.example.json`; never touched by updates. `save_config()` only writes keys listed in `LOCAL_CONFIG_KEYS`.

Key fields (all in `config.local.json`):

- `single_struttura` — `true` for a single-facility install, `false` for multi-tenant
- `default_ai_provider` — `anthropic`, `gemini`, `openai`, `ollama`, `lmstudio`, or `openai_compatible`
- `default_anthropic_api_key` / `default_gemini_api_key` / `default_openai_api_key` — global fallback keys
- `default_ai_import_model`, `default_ai_email_model`, `default_ai_local_base_url`, `default_ai_local_model`
- `ai_local_url_allowlist` — system policy for the local-AI `base_url` (SSRF containment, `sicurezza_url.py`). Empty by default: http/https only, no credentials in the URL, no link-local / multicast / reserved / broadcast address (checked after DNS resolution, on every resolved address), no port below 1024 except 80 and 443. Loopback and RFC1918 stay reachable — it is a LAN product. Fill it with `host`, `host:port`, `CIDR` or `CIDR:port` entries (list or comma-separated string) to allow only those, which is also the only way to permit a system port. Always read from the global config, never from `strutture_config`, so a facility admin cannot widen it.
- `import_max_analisi` / `import_max_analisi_struttura` — concurrent AI import analyses allowed on the whole deployment and per facility (`coda_import.py`, defaults 4 and 3). Like the allowlist above these are system policy: read from the global config only, never from `strutture_config`, so a facility admin cannot raise their own quota. A value below 1 or non-numeric falls back to the default — a typo must not disable the cap.
- `imap_*`, `smtp_*` — global mail settings
- `MEDINVENTORY_TELEGRAM_TOKEN` (3.1.0) — token of the Telegram bot, read **only from the environment** (`telegram_api.token_da_ambiente()`), never from `config.json`, `config.local.json` or `strutture_config`. Absent or empty: the bot does not start and the rest of the application is unaffected.
- `email_import_notifiche` — optional extra recipients of the automatic email-import summary, besides the superadmins (`stato_sistema.destinatari`). System-only: in `LOCAL_CONFIG_KEYS`, never read from `strutture_config`
- `encryption_key` — derives the Fernet key for IMAP/SMTP password encryption (auto-generated)
- `force_https`, `cloudflare_mode` — deployment behind a tunnel/reverse proxy

**Per-struttura config** lives in the `strutture_config` table (`get_struttura_config()` / `set_struttura_config()` in `models.py`), and falls back to the global values above. AI keys and models can be overridden per facility. **The mail server cannot**: since 2.6.2 SMTP is system-wide only, and each facility keeps just the deadline-alert preferences (`avvisi_scadenza_attivi`, `avvisi_scadenza_formato`, `report_frequenza`). All alerts therefore leave from the same sender, and name their facility in the subject and body.

**AI key naming** — the same setting has two names: `ai_provider` on the facility
side, `default_ai_provider` in the system config. The map and the resolution
order live in one Flask-free module, `ai_chiavi.py`, and nowhere else:
*facility override -> `default_*` global -> legacy unprefixed key -> built-in
default*. An override stored as an empty string counts as absent, so clearing a
field in the UI returns the facility to the global value. Creating a struttura
writes no AI row at all: a copied row would be an override, and would pin the
facility to the defaults of the day it was created. `ai_local_url_allowlist` is
deliberately *not* in that map — it is system policy, and a facility admin must
not be able to widen it.

**Principal provider and model catalogue (2.9.1).** `strutture.ia_principale_consentita` (default 1) is a per-struttura switch that only a superadmin can change: it allows the facility to use the system-wide principal provider, whose calls are logged in `uso_ia_principale`. Like `ai_local_url_allowlist` it is not in the `ai_chiavi.py` map. The model catalogue lives in the global config only (`catalogo_modelli_anthropic|gemini|openai`, in `LOCAL_CONFIG_KEYS`, refreshed from the provider's API by "Aggiorna elenco"); local providers have none, and a facility never writes it.

## Architecture

### Flask Application Factory
`app.py` — `create_app()` registers all blueprints, sets security headers and cookie flags, enables CSRF protection, and injects globals into all templates via `inject_globals()`. The background scheduler is started by the entry points (`app.py __main__`, `run_production.py`), not by the factory. `/health/ready` is unauthenticated, opens the database and answers `200 {"status":"ok"}` or `503 {"status":"errore"}`; the container health check uses it. `/api/health` stays and does not touch the database.

### Blueprints
| File | Prefix | Responsibility |
|------|--------|---------------|
| `auth.py` | (root) | Login, logout, sessions, struttura impersonation, authorization decorators |
| `apparecchi.py` | `/apparecchi` | Medical device CRUD, accessories, file uploads, QR code, soft-delete (dismissione) |
| `manutenzioni.py` | `/manutenzioni` | Maintenance records, deadlines, scadenzario view, verbale PDF upload/download |
| `verifiche.py` | `/verifiche` | Electrical safety checks (verifiche di sicurezza elettrica) + AI bulk import |
| `admin.py` | `/admin` | Users, divisions, global config, backup, activity log, security, tecnici, system status (`/admin/stato-sistema`) |
| `strutture_bp.py` | `/strutture` | Facility CRUD, per-facility config + AI test, API tokens |
| `import_bp.py` | `/import` | AI-powered unified document import + email queue review |
| `export_bp.py` | `/export` | Excel/PDF report generation |
| `api_bp.py` | `/api/v1` | REST API, Bearer-token auth, scoped to the token's struttura (CSRF-exempt) |
| `impianti.py` | `/impianti` | Impianti delle divisioni: anagrafica, componenti, documentazione, piano di manutenzione, interventi |

### Services
| File | Responsibility |
|------|---------------|
| `ai_service.py` | AI provider abstraction: text extraction + structured JSON parsing, per-struttura config resolution. Every provider call goes through the single core `_chiama_ia` over `httpx` (retry, timeouts, readable network errors via `ErroreReteIA`, no SDK: the `anthropic` package is gone). Also the model-capability map (`capacita_modello`: reads PDF / text only, decides whether a scanned PDF can be sent) and the model catalogue helpers (`leggi_catalogo`, `cataloghi_per_pagina`) |
| `schema_ia.py` | DDL of `uso_ia_principale` and `strutture.ia_principale_consentita`; Flask-free like `schema_impianti.py`, shared by `models.apply_schema_updates()` and `migrate.py` |
| `email_monitor.py` | IMAP polling and message loop. Since 3.0.0 it runs in multi-struttura too: known senders (tecnico/admin/superadmin) go through the automatic import (`import_email.py`); in single-struttura installs an unregistered sender still gets the old flow (PDF only, `_process_email`) |
| `import_email.py` | Automatic import from email (3.0.0): sender admission and perimeter, attachments, duplicates by SHA-256, recognition, ordered analyses, wait for the inventory, confirmation, summary and short reply to the sender; `controlla_attese` runs after every mail check. Since 3.1.0 it holds the core shared with the Telegram bot: `elabora_allegati`, `applica_scelta` (the sender's struttura/divisione choice, validated against their perimeter), `divisioni_da_chiedere`, `rianalizza`, `_riserva_analisi`; an inventory without a divisione is never started. |
| `riconoscimento_struttura.py` | One AI call per file with the system configuration: struttura, divisione, confidence and document type; the code never trusts the answer (wrong ids, out of perimeter, bad types => `bassa`). Flask-free |
| `import_esecuzione.py` | Import execution shared by the manual preview and the email flow (inserts, matching, `import_id` on inserted rows) |
| `conferma_automatica.py` | Decides whether an import can be confirmed without a human: `anomalie_bloccanti()` lists the Italian reasons that block it |
| `riepilogo_import_email.py` | Builds the summary mail to superadmins (+ `email_import_notifiche`) and the short confirmation to the sender; the sender never sees reasons, anomalies or other facilities — only exception, the devices of their own division missing from an inventory (3.0.3). Flask-free |
| `schema_telegram.py` | DDL of the 3.1.0 columns and their unique index (`COLONNE_TELEGRAM`, `DDL_INDICI_TELEGRAM`, `SCHEMA_VERSION_TELEGRAM = 310`), shared by `models.apply_schema_updates()` and `migrate.py`. Flask-free |
| `telegram_api.py` | Bot API client over `httpx`: `token_da_ambiente()`, `ErroreTelegram` (Italian message, never the token; errors re-raised `from None`), 20 MB download limit. httpx/httpcore loggers kept at WARNING because their INFO lines carry the URL (= the token). Flask-free |
| `telegram_collegamento.py` | Link between an account and a Telegram user: 8-digit one-time code valid 10 minutes (only its SHA-256 is stored), `collega`, `scollega`, `scollega_telegram_id`, Jinja filter `data_locale`. Sender admission goes through `riconoscimento_struttura.trova_mittente`, not duplicated here. Flask-free |
| `telegram_logica.py` | Bot logic without network or database: grouping of documents into an *invio* (5 s pause, max 10 files), `getUpdates` offset registry, in-memory rate limits, `callback_data` coding (ids only, 64 bytes) and keyboards, chat texts. The chat never shows reasons, anomalies, links, `import_id` or facilities outside the sender's perimeter. Flask-free |
| `telegram_bot.py` | Polling thread (`telegram-polling`) and work thread (`telegram-lavoro`), started and stopped with the scheduler, only if the token is set. Commands `/collega <code>`, `/scollega`, `/aiuto`; sender re-read from the database at every job; status for the "Stato del sistema" row. Never logs the token or `exc_info` |
| `inventario_assenti.py` | 3.0.3: active devices of the import's division that no inventory row matched (not found, no serial, serial one edit away = likely misread). Report only, never writes; shown in the email summaries, the manual preview and, later, the bot. Flask-free |
| `annulla_import.py` | Undo of an automatic import within 7 days, by a superadmin or the admin of that struttura: deletes only the rows with that `import_id`, blocked with the list of reasons if they were modified or referenced (any document or accessorio added to a device it created blocks it). Flask-free |
| `schema_import_email.py` | DDL of the 3.0.0 columns and their indexes (`COLONNE_IMPORT_EMAIL`, `DDL_INDICI_IMPORT_EMAIL`), shared by `models.apply_schema_updates()` and `migrate.py`. Flask-free |
| `scheduler.py` | Background daemon: email checks, session cleanup, auto-backups, deadline digests, scheduled PDF reports, nightly diagnosis (from 02:00, mail to superadmins only on new or changed errors) |
| `backup_service.py` | SQLite backup/restore lifecycle |
| `archivio_recupero.py` | Disaster-recovery archive: one ZIP with database, `uploads/`, config, SHA-256 manifest and restore instructions, plus the verify step that doubles as the documented restore drill. Flask-free |
| `export_service.py` | Report generation logic (openpyxl, fpdf2) |
| `cloudflare_mode.py` | Cloudflare Tunnel setup helper; `--test` skips host checks inside the container and takes `--hostname` |
| `sicurezza_url.py` | URL validation for the local AI server: scheme, blocked networks after DNS resolution, ports, optional `ai_local_url_allowlist`. Flask-free |
| `allegati.py` | Upload validation: magic bytes against the declared extension, empty files, zip-bomb ratio. Every upload route calls `allegati.verifica()`. Flask-free |
| `allegati_mancanti.py` | Missing attachment references listed from `COLONNE_ALLEGATI` with original-case paths, `motivo_rifiuto` (unmounted/empty uploads folder, over 50% missing), `rimuovi_riferimenti` acting only on the shown, still-missing, unchanged keys; DB only, never files. Flask-free |
| `stato_sistema.py` | Diagnosis result in `data/stato_sistema.json`, fingerprint of the errors so the same mail is not repeated, recipients (superadmins; admins in single-struttura installs without a superadmin). Flask-free |
| `coda_import.py` | Admission limit for background AI import analyses: global and per-facility caps, slot reserved before the upload is written. Not a durable queue. Flask-free |
| `percorsi.py` | Where state lives: `radice()`, `percorso()`, `modello()`; honours `MEDINVENTORY_RADICE` so that sources and state can be separated (container). Flask-free |
| `models.py` | DB helpers: `get_db()`, query wrappers, scope helpers, incremental schema updates |
| `posta.py` | The only place mail leaves from: system-wide SMTP resolution and sending |
| `reset_password.py` | Forgotten-password flow: temporary password valid *alongside* the current one |
| `utente_service.py` | User deletion (tombstone rows), last-admin refusals |
| `fusione_service.py` | Duplicate-device detection and merge |
| `struttura_service.py` | Facility export/deletion, attachment perimeter |
| `impianti_service.py` | Impianti domain rules: deadline maths, intervention closing, catalogue application, alert recipients |
| `impianti_catalogo.py` | `CATALOGO`: the standard periodicities proposed when an impianto is created (a constant, not a table) |
| `manutenzione_lib/stato.py` | Installation snapshot: paths, schema version, counts. Never includes secrets |
| `manutenzione_lib/diagnosi.py` | Checks, each a function returning an `Esito` whose remedy is the command to run |
| `manutenzione_lib/utenti.py` | Account operations outside Flask: hash inspection, password reset, wipe |

### Database
SQLite with WAL mode and foreign keys enabled. Schema in `schema.sql`; seed data in `seed.py`. `models.apply_schema_updates()` applies idempotent incremental migrations at every startup — put new schema changes there, not only in standalone `migrate_*.py` scripts. The declared schema version (`PRAGMA user_version`, `major*100 + minor*10 + patch`) is raised there too — upward only, and only once the tables of that release actually exist. The impianti DDL lives in `schema_impianti.py`, imported by both `models.apply_schema_updates()` and `migrate.py`; that module must stay Flask-free, which is what keeps `migrate.py --db` able to point at another installation. `schema.sql` does not declare `PRAGMA user_version` any more: only `apply_schema_updates()` raises it, so a database never claims a version whose tables it lacks. Schema 310 (3.1.0) adds columns only: `utenti.telegram_id` (UNIQUE when set), `telegram_collegato_il`, `telegram_codice_hash`, `telegram_codice_scade` and `import_history.canale` (`telegram` for imports from the bot). Their index lives only in `schema_telegram.py`, never in `schema.sql`, for the same reason as the 3.0.0 ones.

Key tables: `strutture`, `strutture_config`, `api_tokens`, `divisioni`, `utenti`, `utenti_divisioni`, `tecnici_strutture`, `sessioni`, `login_attempts`, `apparecchi`, `accessori`, `manutenzioni`, `verifiche`, `documenti`, `import_history`, `import_preview`, `email_config`, `log_attivita`, plus the impianti side: `manutentori`, `impianti`, `impianti_componenti`, `impianti_documenti`, `impianti_scadenze`, `impianti_interventi`, `impianti_avvisi_inviati`, and `uso_ia_principale` (one row per analysis (a document, tokens summed across its calls) paid by the principal provider; deleted in CASCADE with its struttura; schema 291). Since 3.0.0 (schema 300) there are no new tables, only columns: `apparecchi|verifiche|manutenzioni.import_id` (`ON DELETE SET NULL`) and, on `import_history`, `hash_sha256`, `conferma_automatica`, `riconoscimento` (JSON), `attesa_inventario_fino` (UTC) and `annullato_il`. Their indexes live only in `schema_import_email.py`, never in `schema.sql`: `init_db()` runs `schema.sql` at every start before the migrations, and an index on a column not yet added stops the startup. The view `prossime_scadenze` merges maintenance and electrical-check deadlines, keeping only the latest record per (apparecchio, tipo), with a 5-priority classification (scaduto / urgente / attenzione / avviso / ok). The view `prossime_scadenze_impianti` does the same for impianti — one row per active `impianti_scadenze` of a non-dismissed impianto, with the same 5 priorities — and `/scadenzario` merges the two behind the `origine` filter (tutto / apparecchi / impianti).

`import_history.struttura_id` is the authoritative tenant column for imports — `divisione_id` is NULL for email imports and must not be used for isolation.

State of an email import (the CHECK of `import_history.stato` is untouched): in analysis = `processing`; in preview = `completed` with `completed_at IS NULL`; confirmed = `completed_at` set; waiting for the inventory = `pending` + `attesa_inventario_fino` + a note in `errori_dettaglio`; to assign = `pending`, `struttura_id IS NULL`, file under `uploads/email_senza_struttura/` (superadmin only); stopped before analysis (queue full, AI not allowed) = `pending` without rows, reason in `errori_dettaglio`; undone = `annullato_il` set.

Note: `email_config` is legacy. IMAP settings are read from the global config by `email_monitor.check_all_emails()`; rows in that table are not polled.

### Sessions & Auth
Sessions use UUID tokens stored in the `sessioni` table (not Flask cookies alone). Login is rate-limited per IP and per email via `login_attempts`.

Four roles:

| Role | Scope |
|------|-------|
| `superadmin` | All facilities. Can impersonate a struttura; global operations (backup, reset, global config). |
| `admin` | One struttura: its users, divisions, per-facility config, and all its data. |
| `tecnico` | The facilities assigned via `tecnici_strutture`; selects the active one at login. Since 3.0.2 every active tecnico is enabled by default on a newly created struttura (`utente_service.abilita_tecnici`, also used by `importa_installazione.py`); the superadmin removes it from the tecnico form. Since 3.1.0 a tecnico (and an admin/superadmin) can link a Telegram account from "Il mio account" (`/account`) and send documents to the bot; the link is removed from there, from the user form or from the tecnico form. |
| `utente` | The divisions assigned via `utenti_divisioni`. Can create and edit records there, but not delete or dismiss. |

Decorators in `auth.py`: `login_required`, `admin_required`, `superadmin_required`, `tecnico_o_admin_required`, `tecnico_o_superadmin_required`, `operazione_globale_required`.

### HTMX Pattern
Routes check `request.args.get('partial')` to return only a table fragment (from `templates/partials/`) for in-place updates, or the full page otherwise.

## Maintenance tool

`manutenzione.py` is the entry point; the logic lives in `manutenzione_lib/`
(`tui.py` presents and knows no domain, `stato.py` collects and never judges,
`diagnosi.py` judges and never prints, `utenti.py` operates on a raw
`sqlite3.Connection`, `menu.py` is the only caller of `input()`). It never
imports Flask, which is what lets `--db` point at a *different* installation —
including one on an older schema. `migrate.py`, `toggle_modalita.py` and
`pulisci_uploads.py` are unchanged and still work standalone; the tool calls
into them through `manutenzione_lib/operazioni.py`.

Diagnosing a login nobody can pass: `check_password_hash` **raises** on a hash
whose method Werkzeug 3 dropped (the old `sha256$…`). Since 2.6.4 every login
goes through `auth.verifica_password()`, which catches it, logs the offending
method and answers "credenziali non valide" — the account still cannot get in,
it just no longer produces a 500. `manutenzione.py diagnosi` separates that
case from the ones that really do produce the rejection message: no row with
that email, `attivo = 0`, a genuinely wrong password, or a lockout in
`login_attempts`.

Checks read columns that migrations added, so each one asks
`stato.colonna_esiste()` first: a check that raises on a v1.x database says
nothing, and the remedy there is `manutenzione.py migra`, not a bug report.

`manutenzione.py utenti azzera` wipes users while keeping every other row. It
reuses `utente_service.cancella_utente()` by default (tombstone rows, `*_by`
untouched) and `struttura_service._rimuovi_utenti()` under `--definitivo`. The
replacement login is created inside the same transaction, and the command
refuses to leave a database nobody can log into.

Removing missing attachment references is never automatic: it happens only from
the "Stato del sistema" page after an explicit confirmation, and no CLI tool or
scheduled task calls `allegati_mancanti.rimuovi_riferimenti`.

## Key Conventions

- **Language:** All UI text, comments, variable names, and database values are in Italian.
- **Tenant isolation:** Every query touching `apparecchi`, `manutenzioni`, `verifiche`, `documenti`, `import_history` or the `impianti*` tables must be scoped to the caller's struttura. Use `models.apparecchio_accessibile()` before serving or writing anything tied to a device (it checks struttura *and* division), `models.impianto_accessibile()` for an impianto, and `import_bp.get_import_in_scope()` for import records. The impianti child tables (`impianti_componenti`, `impianti_documenti`, `impianti_scadenze`, `impianti_interventi`) carry no `struttura_id`: reach them through a JOIN on `impianti`, never by id alone. Reaching a row by id alone is never sufficient.
- **Global vs per-facility operations:** Anything acting on the whole database (backup, restore, reset, global config) goes behind `@operazione_globale_required`, not `@admin_required` — a facility admin must not be able to dump or wipe other tenants' data.
- **Soft delete:** Devices are never physically deleted — `stato='dismesso'` marks them retired. Stati validi: `funzionante`, `in_manutenzione`, `da_sostituire`, `dismesso`.
- **Parameterized SQL:** All queries use `?` placeholders; never f-string user input. When a query *is* built with an f-string (division filters), remember Python does not consume `%%` — write `strftime('%Y-%m', ...)`, not the doubled form.
- **CSRF:** `CSRFProtect` is global. Every POST form needs a hidden `csrf_token` field rendered with `{{ csrf_token() }}` — including empty JS-driven forms. `fetch()` and HTMX get the header automatically from the wrapper in `base.html`.
- **Activity logging:** Every significant action must call `log_attivita()` from `models.py`.
- **Division filter:** Always apply `models.filtro_divisione(table_alias)` when querying `apparecchi`, `manutenzioni`, `verifiche` or `impianti` to respect the user's active division scope.
- **File uploads:** Go through `models.upload_subdir()`, which places files under `uploads/strutture/<id>/<tipo>/` in multi-tenant mode — the only path prefix `/uploads/<path>` knows how to isolate. Always `secure_filename()`; extensions are whitelisted per type.

## Context discipline

Everything written into the transcript is re-read on every later turn, so a
payload added at turn *k* is billed *(N−k)* times. Two rules follow:

- **New files over ~200 lines: delegate the writing to a subagent**, don't author
  them in the main thread. The file body then lives in the subagent's context and
  only its report comes back. `Write` vs `Edit` makes no difference here — for new
  content the payload crosses the context once either way; what matters is how
  many turns it is re-read afterwards.
- **Plans and specs: leave plan mode with "clear context"**, don't carry the plan
  document through the implementation session. It is on disk; read the sections
  you need when you need them.

## AI Features

`ai_service.py` wraps the AI workflows with multi-provider support (Anthropic Claude / Gemini / OpenAI / Ollama / LM Studio / OpenAI-compatible), resolving provider, key and model per struttura with fallback to the global defaults:
1. **Unified document import** (`import_bp.py`): Upload Excel/PDF/CSV → classify document type (inventario / verbale manutenzione / verifica elettrica) via keyword heuristics + AI fallback → for multi-page PDFs, split into individual pages (`pypdf`) → analyze each page with type-specific prompt → preview with apparecchio matching → batch insert into `apparecchi`, `manutenzioni`, or `verifiche`. Analysis runs in a background thread; `import_history.stato` tracks progress.
2. **Automatic import from email** (3.0.0, `email_monitor.py` + `import_email.py`): IMAP polling → the sender must be an active tecnico/admin/superadmin (perimeter = their strutture and divisioni; others are marked read, logged and not answered) → xlsx/xls/pdf/csv attachments (max 10 per message, 32 MB each, magic bytes checked, duplicates skipped by SHA-256) → one AI call per file recognizes struttura, divisione and type (confidence `alta|media|bassa`; below `alta` the import is created without a struttura for the superadmin to assign or create, never created automatically) → analyses run inventory first, verifiche last → if both confidences are `alta` and `anomalie_bloccanti()` is empty the import is confirmed on its own (`conferma_automatica = 1`), otherwise it stays in preview → verifiche whose only anomaly is unmatched serial numbers wait up to 24 hours for the inventory → summary mail to the superadmins, short confirmation to the sender → undo within 7 days from the import page, by a superadmin or the admin of that struttura. Maintenance PDFs with a certain struttura keep the old logic (`manutenzioni` with `verbale_path`, unmatched rows in the email queue, `tipo_import='verbale_email'`). In single-struttura installs an unregistered sender still gets the old PDF-only flow. Secret code in the subject and Telegram are not implemented.
3. **Import from Telegram** (3.1.0, `telegram_bot.py` + `import_email.py`): a linked sender (active tecnico/admin/superadmin, same perimeter and same recognition as email) sends PDF/Excel/CSV as files, max 10 per batch (documents less than 5 s apart form one *invio*), 20 MB each. Same core as the email flow (`elabora_allegati`, SHA-256 duplicates, ordered analyses, automatic confirmation rules, 7-day undo); `import_history.canale = 'telegram'`. When the struttura or divisione is not certain the bot asks with inline buttons (`applica_scelta`, validated against the sender's perimeter; "Altro" leaves it to the administrator, only for an import still waiting). In chat only the per-file outcome; the summary to the superadmins carries `Canale: Telegram` and its subject says "Import da Telegram". An import waiting for the inventory is also answered in chat when resolved. No token: no bot.

## RTK

`rtk` (Rust Token Killer, `/c/SV/rtk/rtk`) shrinks command output by *discarding*
content, not by compressing it. Measured on this repo, so use it deliberately.

Verified wins:

| command | measured |
|---|---|
| `rtk ls -la` | 4.988 → 1.720 char (drops permissions, size, date) |
| `rtk git status` | 316 → 132 char |
| `rtk grep <pattern> <path>` | 45.797 → 16.220 char, grouped by file — rtk's own syntax only |

Do **not** blind-prefix. Measured counter-examples:

- `rtk git diff` returns a `--stat` summary: 112 hunks → 0. It is not a diff.
- `rtk git log --stat` drops file-stat lines (20 → 16).
- `rtk find` refuses `-not` / `-exec` and exits with an error.
- `rtk grep -rn …` passes the flags straight through: zero saving. Translating
  to rtk's own syntax would silently drop `-i`, `-A`, `--include`.
- On small output rtk *adds* bytes: `git show HEAD` 312 → 1.316,
  `pytest -q` (green) 102 → 110, `git log --oneline -30` 2.165 → 2.274.

Rule of thumb: worth it above ~3k char of expected output, and only when a lossy
view answers the question. When the exact content matters, run the plain command
and bound it yourself (`| head`, `sed -n 'a,bp'`, `-q`).
