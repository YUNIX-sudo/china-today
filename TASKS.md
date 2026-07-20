# TASKS — China Today MVP

Status of roadmap step 1 (Telegram → L1 → L2 local → Publisher).

## Done (core, hand-written)

| Module | File | What |
|---|---|---|
| Models | `src/china_today/models.py` | `Post`, `L2Result`, `Status`, `Source`, `Priority` |
| Config | `src/china_today/config.py` | `.env` (pydantic-settings) + YAML store with `watchfiles` hot-reload |
| Dedup | `src/china_today/dedup.py` | SHA-256 normalized hash + 64-bit SimHash + signed64 helpers |
| DB | `src/china_today/db.py` | asyncpg pool, insert/status/L2, exact + near-dup queries |
| Schema | `db/schema.sql` | `posts` table, unique (source, external_id), indexes |
| Queue | `src/china_today/queue.py` | Redis Streams: L1, L2 (high/normal), publish |
| Ingest | `src/china_today/ingest.py` | dedup → persist → enqueue L1 (shared by collectors) |
| L1 | `src/china_today/filters/l1.py` | blacklist/whitelist/min-words rules, priority=high on whitelist |
| L2 provider | `src/china_today/llm/provider.py` + `grammar.gbnf` | `LLMProvider` abstraction, llama.cpp (grammar JSON), Anthropic escalation |
| Collector | `src/china_today/collectors/telegram.py` | Telethon `events.NewMessage` + startup backfill |
| Workers | `src/china_today/workers/l1_worker.py`, `l2_worker.py` | queue consumers |
| Orchestrator | `src/china_today/main.py` | role dispatch (collector/l1/l2/publisher/all) |
| Metrics | `src/china_today/metrics.py` | Prometheus counters + L2 latency histogram |

Everything above byte-compiles. Runtime needs deps installed + Postgres/Redis/llama-server.

---

## TODO — delegated to Sonnet

Independent boilerplate. **Do NOT touch the core modules above** — only create the files listed. Match existing conventions (structlog logger `log = structlog.get_logger(__name__)`, `from __future__ import annotations`, type hints, docstrings).

### S1 — Config example files
Create:
- `config/filters.yaml` — keys: `blacklist`, `whitelist`, `min_words`, `min_words_with_media`. Fill realistic RU stop-words (реклама, дтп, розыск, гороскоп, погода…) and whitelist (китай, пекин, брикс, санкции, технологии, тайвань, юань, си цзиньпин…). Schema = `config.FiltersConfig`.
- `config/sources.yaml` — top key `sources:` list of `{name, type, ref, enabled}`. Add 3-4 example Telegram channels (`type: telegram`, `ref:` без @ или с @, enabled: true/false). Schema = `config.SourcesConfig` / `SourceEntry`.
- `config/llm.yaml` — keys from `config.LLMConfig`: `provider`, `model`, `n_threads`, `n_ctx`, `temperature`, `max_tokens`, `escalation_model`, `escalation_score_margin`, `relevance_threshold`. Defaults for Qwen2.5-1.5B-Instruct Q4_K_M.
- `.env.example` — every field in `config.Settings` (postgres_dsn, redis_url, telegram_api_id/hash/session, bot_token, editor_chat_id, llamacpp_url, anthropic_api_key, escalation_enabled) with placeholder values + short comments.

### S2 — Publisher (`src/china_today/publisher/bot.py` + `template.py`)
aiogram 3, fully async. **Exact interface** (main.py calls this):
```python
async def run_publisher(db: Database, queue: Queue, settings: Settings) -> None
```
Loop:
1. `for msg_id, post_id in await queue.read_publish(consumer_name):`
2. `post = await db.get_post(post_id)` (has `summary`, `reasoning`, `importance_score`, `url`, `source`).
3. Format via `template.render(post)` and send to `settings.editor_chat_id` with `Bot(settings.bot_token)`.
4. `await db.set_status(post_id, Status.PUBLISHED)`, `metrics.posts_published.inc()`, `await queue.ack_publish(msg_id)`.
Wrap send in try/except so one failure doesn't kill the loop; always ack in `finally`.

`template.render(post) -> str`: importance emoji indicator (1-5 → e.g. ⚪🟢🟡🟠🔴), bold summary, importance line, reasoning (italic/quoted), link to original. HTML parse mode. Escape user text.

### S3 — Docker
- `docker-compose.yml`: services `postgres` (mount `db/schema.sql` to `/docker-entrypoint-initdb.d/`), `redis`, `llm` (llama.cpp server CPU image, e.g. `ghcr.io/ggerganov/llama.cpp:server`, mount a `models/` volume, command serves the GGUF on :8080, `mem_limit`/`cpus` from `.env`), `collector`/`l1`/`l2`/`publisher` (same app image, differ by `CT_ROLE` env). Load `.env`. Depends_on wiring.
- `Dockerfile` — python:3.11-slim, install package (`pip install .`), entry `python -m china_today.main`.
- `.dockerignore`.
Note: GPU not required; add commented `llm-gpu` variant note.

### S4 — README.md
Quickstart: prereqs, `.env` setup, download a GGUF into `models/`, `docker compose up`, how to get Telegram api_id/hash, how the pipeline flows, how to edit `config/*.yaml` live. Link back to `CLAUDE.md` for architecture.

### Done since MVP
- **RSS collector** (`collectors/rss.py`) — feedparser + trafilatura (lazy/optional deps), executor-offloaded blocking calls, full-text extraction when feed carries only a teaser, wired into `main.py`, example feeds in `sources.yaml`. UTC time bug (`mktime` vs `timegm`) fixed.
- **Tests**: `test_dedup.py`, `test_l1.py`, `test_rss.py` — 20 passing (pure logic, offline).

- **Twitter/X collector** (`collectors/twitter.py`) — twscrape rotating account pool (per-account proxies), handle-timeline or search-query refs, exponential backoff on rate-limit/scrape failure, lazy/optional dep, wired into `main.py`, example sources + env fields. `test_twitter.py` offline. `accounts.db` gitignored.

- **Admin panel** (`admin/app.py` + `templates/`) — FastAPI + HTMX. Dashboard (status counts, top L1 drop reasons, recent posts), post inspector filterable by status, browser YAML editor for filters/sources/llm with **schema validation before write** + watchfiles hot-reload. New DB queries: `recent_posts`, `status_counts`, `drop_reasons`, `ids_in_status`. `admin` service + config mounts in compose, `.[admin]` extra. `test_admin.py`.
- **Startup recovery** (`recovery.py`) — re-enqueues posts stuck in Postgres (`collected`→L1, `l1_passed`→L2, priority preserved) if Redis was wiped; wired into orchestrator boot. `test_recovery.py`.
- **Fix**: container config-dir resolution (`/app/config` mount vs site-packages install), `CT_CONFIG_DIR` override.

Tests total: **31 passing**, all offline.

### Hardening pass
- **Structured logging** (`logging_setup.py`) — structlog config (level + console/json renderer via `CT_LOG_LEVEL`/`CT_LOG_FORMAT`); wired into orchestrator + admin. Previously structlog ran unconfigured everywhere.
- **L2 resilience** — `wait_ready()` polls llama-server `/health` before the L2 worker consumes (model load can be slow on weak CPUs); transient `analyze()` failures retry with exponential backoff (3 attempts) before a post is marked `ERROR`. `test_l2_retry.py`.
- **Anthropic provider** — verified against current Claude API reference (tool_use-forced structured output is valid + max-compatible; SDK auto-retries 429/5xx). Escalation model → bare alias `claude-haiku-4-5`.

Tests total: **33 passing**, all offline.

### Later (roadmap 4, optional)
Prefect orchestration (asyncio loop works today), Claude Batch API tuning, worker integration tests (need live Postgres/Redis fixtures).
