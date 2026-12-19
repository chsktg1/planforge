CREATE TABLE IF NOT EXISTS plans (
    id              BIGSERIAL PRIMARY KEY,
    name            TEXT NOT NULL,
    horizon_minutes INTEGER NOT NULL CHECK (horizon_minutes > 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resources (
    plan_id  BIGINT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    key      TEXT NOT NULL,
    name     TEXT NOT NULL,
    capacity INTEGER NOT NULL CHECK (capacity > 0),
    PRIMARY KEY (plan_id, key)
);

CREATE TABLE IF NOT EXISTS tasks (
    plan_id      BIGINT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    key          TEXT NOT NULL,
    name         TEXT NOT NULL,
    duration     INTEGER NOT NULL CHECK (duration > 0),
    resource_key TEXT NOT NULL,
    demand       INTEGER NOT NULL DEFAULT 1 CHECK (demand > 0),
    release_min  INTEGER NOT NULL DEFAULT 0 CHECK (release_min >= 0),
    deadline_min INTEGER,
    PRIMARY KEY (plan_id, key),
    FOREIGN KEY (plan_id, resource_key) REFERENCES resources(plan_id, key)
);

CREATE TABLE IF NOT EXISTS predecessors (
    plan_id  BIGINT NOT NULL,
    task_key TEXT NOT NULL,
    pred_key TEXT NOT NULL,
    PRIMARY KEY (plan_id, task_key, pred_key),
    FOREIGN KEY (plan_id, task_key) REFERENCES tasks(plan_id, key) ON DELETE CASCADE,
    FOREIGN KEY (plan_id, pred_key) REFERENCES tasks(plan_id, key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS downtime (
    id           BIGSERIAL PRIMARY KEY,
    plan_id      BIGINT NOT NULL,
    resource_key TEXT NOT NULL,
    start_min    INTEGER NOT NULL CHECK (start_min >= 0),
    end_min      INTEGER NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    CHECK (end_min > start_min),
    FOREIGN KEY (plan_id, resource_key) REFERENCES resources(plan_id, key) ON DELETE CASCADE
);

-- Every solve/replan attempt is a run, including infeasible ones, so the
-- history of what was tried (and why it failed) is auditable. A replan
-- points at the run it revised and records the disruptions it reacted to.
CREATE TABLE IF NOT EXISTS runs (
    id            BIGSERIAL PRIMARY KEY,
    plan_id       BIGINT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('solve', 'replan')),
    status        TEXT NOT NULL CHECK (status IN ('optimal', 'feasible', 'infeasible', 'unknown')),
    makespan      INTEGER,
    conflicts     JSONB NOT NULL DEFAULT '[]',
    disruptions   JSONB NOT NULL DEFAULT '[]',
    parent_run_id BIGINT REFERENCES runs(id),
    solver        TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS entries (
    run_id    BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_key  TEXT NOT NULL,
    start_min INTEGER NOT NULL,
    end_min   INTEGER NOT NULL,
    PRIMARY KEY (run_id, task_key)
);
