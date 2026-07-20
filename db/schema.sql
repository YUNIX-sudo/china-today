-- China Today — Postgres schema. Single source of truth for the pipeline.
-- Applied on first boot (docker-entrypoint-initdb.d) or via migration.

CREATE TABLE IF NOT EXISTS posts (
    id            BIGSERIAL PRIMARY KEY,

    source        TEXT        NOT NULL,   -- telegram | twitter | rss
    source_ref    TEXT        NOT NULL,   -- channel / handle / feed id
    external_id   TEXT        NOT NULL,   -- message id / tweet id / guid
    url           TEXT,
    text          TEXT        NOT NULL,
    has_media     BOOLEAN     NOT NULL DEFAULT FALSE,

    published_at  TIMESTAMPTZ,
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- dedup
    content_hash  TEXT,                   -- SHA-256 of normalized text
    simhash       BIGINT,                 -- 64-bit SimHash, stored signed

    -- pipeline state
    status        TEXT        NOT NULL DEFAULT 'collected',
    priority      TEXT        NOT NULL DEFAULT 'normal',
    l1_reason     TEXT,

    -- L2 (LLM) result
    is_relevant       BOOLEAN,
    importance_score  SMALLINT,
    reasoning         TEXT,
    summary           TEXT,

    -- one row per unique message from a source
    CONSTRAINT posts_source_external_uniq UNIQUE (source, external_id)
);

-- exact-dedup lookups
CREATE INDEX IF NOT EXISTS posts_content_hash_idx ON posts (content_hash);
-- near-dedup window scan
CREATE INDEX IF NOT EXISTS posts_collected_at_idx ON posts (collected_at);
-- status dashboards / worker recovery
CREATE INDEX IF NOT EXISTS posts_status_idx ON posts (status);
