-- Supplier-facing residual reports for an approved factor run.
CREATE TABLE suppliers (
    id uuid PRIMARY KEY,
    code text NOT NULL UNIQUE CHECK (char_length(code) BETWEEN 2 AND 40),
    name text NOT NULL CHECK (char_length(name) BETWEEN 2 AND 120),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- A dispatch groups the residual statistics of one approved run for one
-- supplier. The report identity is the approved run; retries never insert a new
-- row (see the request-key uniqueness below), so posting order is the original.
CREATE TABLE supplier_dispatches (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    supplier_id uuid NOT NULL REFERENCES suppliers(id),
    created_by uuid NOT NULL REFERENCES users(id),
    request_key text NOT NULL,
    -- Snapshot of the ranges and residuals as actually sent.
    groups jsonb NOT NULL CHECK (jsonb_typeof(groups) = 'array'),
    group_count integer NOT NULL CHECK (group_count >= 1),
    sheet_total integer NOT NULL CHECK (sheet_total >= 1),
    plan_status text NOT NULL CHECK (plan_status IN ('fresh','repartition')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (supplier_id, request_key)
);

-- The same report/supplier pair may be posted repeatedly; each accepted post
-- becomes its own ledger entry, ordered by entry time, and read-back follows
-- that order. The request key makes retries idempotent rather than new sends.
CREATE INDEX supplier_dispatches_ledger
    ON supplier_dispatches (run_id, supplier_id, created_at, id);
CREATE INDEX suppliers_recent ON suppliers (created_at DESC, id DESC);
