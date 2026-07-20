# China Today

News aggregator with AI filtering: collects Telegram/Twitter/RSS posts, filters them
in two stages (fast rules, then a local LLM), and publishes the survivors — with a
score, summary, and reasoning — to a Telegram channel for an editor tracking topics
that matter to a Chinese audience.

Full architecture, rationale, and roadmap: **[CLAUDE.md](./CLAUDE.md)**. This file is
a practical quickstart.

## Pipeline

```
Collectors (Telethon)  →  L1 filter (rules, filters.yaml)  →  Postgres + Redis Streams
                                                                        ↓
                        Publisher (aiogram bot)  ←  L2 filter (local LLM, llm.yaml)
```

Each stage is its own container (`collector`, `l1`, `l2`, `publisher`), talking only
through Postgres (state of record) and a Redis Streams queue — never directly to each
other. Postgres is the single source of truth: posts, dedup hashes, pipeline status.

## Prerequisites

- Docker + Docker Compose v2 (`docker compose version`)
- A GGUF model file for the local LLM — the MVP runs L2 filtering **fully offline**,
  no API key required. Default: **Qwen2.5-1.5B-Instruct**, quantized `Q4_K_M`
  (~1 GB). Grab it from Hugging Face, e.g.:
  ```
  https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF
  ```
  On very weak hardware, use a smaller quant/model (Gemma 3 1B, Qwen2.5-0.5B Q4)
  instead — just point `llm.yaml` / `LLM_MODEL` at it.
- A Telegram account, to create a Telethon session for the collector and a bot for
  the publisher.

## 1. Get Telegram credentials

**Collector (Telethon, reads channels as a user — no admin rights needed):**
1. Go to https://my.telegram.org → log in → **API development tools**.
2. Create an app, copy the **api_id** and **api_hash**.

**Publisher (aiogram bot, posts into the editor's channel):**
1. Talk to [@BotFather](https://t.me/BotFather), `/newbot`, copy the **bot token**.
2. Add the bot to the destination channel/group as an admin (so it can post).
3. Get the channel/group's numeric `chat_id` (e.g. forward a message to
   [@userinfobot](https://t.me/userinfobot), or check the Bot API `getUpdates`
   response) — group/channel ids are usually negative.

## 2. Configure

```bash
cp .env.example .env
```

Fill in `.env`:
- `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` — from step 1.
- `BOT_TOKEN`, `EDITOR_CHAT_ID` — from step 1.
- Leave `ANTHROPIC_API_KEY` / `ESCALATION_ENABLED=false` unless you want the
  optional Claude API escalation for whitelist/borderline posts (see CLAUDE.md,
  section "L2 Filter").
- `POSTGRES_DSN`, `REDIS_URL`, `LLAMACPP_URL` in `.env` are for **local (non-Docker)**
  runs — `docker-compose.yml` already points these at the `postgres`/`redis`/`llm`
  containers, so you don't need to touch them for `docker compose up`.

Drop your model into `./models/`:

```bash
mkdir -p models
mv ~/Downloads/qwen2.5-1.5b-instruct-q4_k_m.gguf ./models/
```

If your filename differs from the default, set it once in `.env`:
```
LLM_MODEL=qwen2.5-1.5b-instruct-q4_k_m.gguf
```
(also update `provider.model` in `config/llm.yaml` — see below — so the app-side
config and the `llm` container agree on which model is loaded)

Adjust `LLM_THREADS`, `LLM_MEM_LIMIT`, `LLM_CPUS` in `.env` to fit your machine
(defaults: 4 threads, 3 GB RAM cap, 2 CPUs).

Add your Telegram source channels in `config/sources.yaml` (each entry has
`enabled: true/false` — no rebuild needed to toggle a source).

## 3. Run

```bash
docker compose up -d
```

This starts, in order (via healthchecks): `postgres` (schema auto-applied from
`db/schema.sql` on first boot), `redis`, `llm` (llama.cpp server), then the four
app roles: `collector`, `l1`, `l2`, `publisher`.

First run of the collector will prompt for a Telegram login code — watch its logs:

```bash
docker compose logs -f collector
```

To run everything as a single process instead (e.g. local dev without Docker):

```bash
pip install -e .
CT_ROLE=all python -m china_today.main
```

## Live config editing

`config/filters.yaml`, `config/sources.yaml`, and `config/llm.yaml` hot-reload via
`watchfiles` — edit and save, no restart or rebuild needed:

- **`filters.yaml`** — L1 blacklist/whitelist words, `min_words` thresholds.
- **`sources.yaml`** — channels/handles/feeds, `enabled: true/false` per source.
- **`llm.yaml`** — model, threads/context, `relevance_threshold`, escalation
  settings. (Changing which *file* the `llm` container loads still needs a
  container restart — `docker compose restart llm` — since that's baked into the
  compose `command`/`LLM_MODEL`, not read from this YAML.)

## Observability

Each app service exposes Prometheus metrics on container port `9000`, mapped to
distinct host ports so they don't collide:

| service   | metrics URL              |
|-----------|---------------------------|
| collector | http://localhost:9001/metrics |
| l1        | http://localhost:9002/metrics |
| l2        | http://localhost:9003/metrics |
| publisher | http://localhost:9004/metrics |

Counters/histograms: posts ingested/dropped per stage+reason, L1/L2 decisions,
posts published, L2 latency. Structured logs (`structlog`) go to stdout —
`docker compose logs -f <service>`.

The `llm` service's own health/status: http://localhost:8080/health.

## Admin panel (optional)

A small FastAPI + HTMX admin panel is available for the editor to calibrate the
pipeline without touching code or SSHing in — the `.[admin]` extra (already
bundled into the Docker image).

```bash
docker compose up -d admin
```

(or just `docker compose up -d`, which starts the whole stack including `admin`).
Then open **http://localhost:8000**.

It gives you:
- **Dashboard** — per-status post counts and the top L1 drop reasons at a glance.
- **Post inspector** — browse filtered/passed posts and see why each was dropped,
  useful for tuning `filters.yaml`.
- **Live config editing** — edit `filters.yaml`, `sources.yaml`, and `llm.yaml`
  right in the browser. Edits are validated against the pydantic schema before
  being written to disk, so a typo never reaches the running pipeline; a valid
  save lands in `./config` on the host and the workers pick it up immediately
  via `watchfiles` (no restart needed).

It's entirely optional — the pipeline runs fine without it; skip the service if
you don't need a browser UI.

## GPU (optional)

Not required — the default `llm` service is CPU-only. If you have a CUDA or Metal
box, add an `llm-gpu` service (see the commented note in `docker-compose.yml`)
built from a GPU llama.cpp image, and point `LLAMACPP_URL` at it for the `l2`
service instead.

## More detail

Architecture, module rationale, dedup strategy, and the full roadmap (RSS/Twitter
collectors, Claude API escalation, admin panel) live in **[CLAUDE.md](./CLAUDE.md)**.
