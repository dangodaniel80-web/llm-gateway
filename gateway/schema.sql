PRAGMA journal_mode = WAL;
PRAGMA user_version = 2;  -- 2 adds the counters table (amendment B1); version 1 files gain it on the next start

CREATE TABLE IF NOT EXISTS requests (
  request_id         TEXT PRIMARY KEY,
  ts_utc             TEXT    NOT NULL,                 -- ISO 8601 UTC, request start
  mode               TEXT    NOT NULL CHECK (mode IN ('mock','real')),
  run_id             TEXT,
  scenario           TEXT,
  client_id          TEXT,
  model_alias        TEXT,                             -- NULL if the request carried no model
  tier_served        TEXT    CHECK (tier_served IN ('T1','T2','T3')),  -- NULL when nothing served
  upstream_model     TEXT,
  http_status        INTEGER NOT NULL,
  success            INTEGER NOT NULL CHECK (success IN (0,1)),
  intentional_reject INTEGER NOT NULL DEFAULT 0 CHECK (intentional_reject IN (0,1)),
  error_class        TEXT,                             -- model|path|account|caller|local|rate_limited
  attempts_json      TEXT,                             -- [{"tier":"T1","outcome":"error_503","ms":412,"reached_network":1}]
  attempt_count      INTEGER NOT NULL DEFAULT 0,
  first_attempt_ok   INTEGER CHECK (first_attempt_ok IN (0,1)),  -- NULL if routed around or rejected
  upstream_calls     INTEGER NOT NULL DEFAULT 0,       -- T1/T2 attempts that returned HTTP 200, minus cache HITs (A10)
  failover_reason    TEXT,
  routed_around      INTEGER NOT NULL DEFAULT 0 CHECK (routed_around IN (0,1)),
  route_reason       TEXT,                             -- breaker_path|breaker_account|quota_cap|quota_rpm|budget|guard_error
  total_ms           INTEGER,
  serving_attempt_ms INTEGER,
  failover_ms        INTEGER,
  t3_cold            INTEGER CHECK (t3_cold IN (0,1)),
  cache_status       TEXT    NOT NULL DEFAULT 'NA'
                     CHECK (cache_status IN ('HIT','MISS','SKIP','NA','UNKNOWN')),
  prompt_tokens      INTEGER,
  completion_tokens  INTEGER,
  cost_actual_usd    REAL    NOT NULL DEFAULT 0,       -- 0 by definition (free models, Ollama)
  cost_hyp_usd       REAL    NOT NULL DEFAULT 0,       -- hypothetical, reference price
  quota_used_after   INTEGER,
  breaker_state      TEXT,                             -- e.g. 'path=closed,account=open'
  prompt_hash        TEXT,                             -- SHA-256 of the prompt, never the text
  cf_log_id          TEXT,                             -- cf-aig-log-id when visible
  log_version        INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_requests_run    ON requests (run_id, scenario);
CREATE INDEX IF NOT EXISTS idx_requests_ts     ON requests (ts_utc);
CREATE INDEX IF NOT EXISTS idx_requests_prompt ON requests (prompt_hash);

CREATE TABLE IF NOT EXISTS quota_state (
  day_utc        TEXT PRIMARY KEY,                     -- 'YYYY-MM-DD'
  upstream_calls INTEGER NOT NULL DEFAULT 0,
  hyp_spend_usd  REAL    NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS counters (                    -- NFR-5: errors the gateway absorbed, per run
  run_id TEXT    NOT NULL,                               -- '' when the error cannot be tied to a run
  name   TEXT    NOT NULL CHECK (name IN ('policy_errors','log_errors')),
  value  INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (run_id, name)
);
