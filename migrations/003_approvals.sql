CREATE TABLE IF NOT EXISTS approval_controls (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS approval_requests (
 id TEXT PRIMARY KEY, thread_id TEXT NOT NULL UNIQUE, conversation_id TEXT NOT NULL REFERENCES vc_threads(id),
 correlation_id TEXT NOT NULL, position INTEGER NOT NULL, customer TEXT NOT NULL,
 order_id TEXT NOT NULL REFERENCES vc_orders(id), transaction_type TEXT NOT NULL,
 priority TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
 version INTEGER NOT NULL CHECK(version>0), status TEXT NOT NULL, execution_status TEXT NOT NULL,
 assigned TEXT, body TEXT NOT NULL, UNIQUE(correlation_id,position)
);
CREATE INDEX IF NOT EXISTS approval_queue ON approval_requests(status,priority,created_at);
CREATE INDEX IF NOT EXISTS approval_owner ON approval_requests(customer,conversation_id);
CREATE INDEX IF NOT EXISTS approval_order ON approval_requests(order_id);
CREATE INDEX IF NOT EXISTS approval_assignee ON approval_requests(assigned,status);
CREATE TABLE IF NOT EXISTS approval_decisions (
 request_id TEXT REFERENCES approval_requests(id), version INTEGER NOT NULL, decision TEXT NOT NULL,
 reviewer TEXT NOT NULL, decided_at TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(request_id,version)
);
CREATE TABLE IF NOT EXISTS approval_status_history (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES approval_requests(id), version INTEGER NOT NULL,
 previous TEXT NOT NULL, status TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS customer_confirmations (
 request_id TEXT REFERENCES approval_requests(id), version INTEGER NOT NULL, customer TEXT NOT NULL,
 accepted INTEGER NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(request_id,version)
);
CREATE TABLE IF NOT EXISTS transaction_executions (
 idempotency_key TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL REFERENCES approval_requests(id),
 version INTEGER NOT NULL, reference TEXT UNIQUE NOT NULL, result TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory_reservations (
 request_id TEXT PRIMARY KEY REFERENCES approval_requests(id), sku TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0)
);
CREATE INDEX IF NOT EXISTS reserved_variant ON inventory_reservations(sku);
CREATE TABLE IF NOT EXISTS audit_events (
 id TEXT PRIMARY KEY, event TEXT NOT NULL, at TEXT NOT NULL, actor_type TEXT NOT NULL, actor_id TEXT NOT NULL,
 correlation_id TEXT, thread_id TEXT, request_id TEXT REFERENCES approval_requests(id), order_id TEXT,
 transaction_id TEXT, previous TEXT, status TEXT, policy_version INTEGER, metadata TEXT NOT NULL, error_code TEXT
);
CREATE INDEX IF NOT EXISTS audit_case ON audit_events(request_id,at);
CREATE INDEX IF NOT EXISTS audit_trace ON audit_events(correlation_id,at);
CREATE TABLE IF NOT EXISTS notification_events (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES approval_requests(id), version INTEGER NOT NULL,
 channel TEXT NOT NULL, event TEXT NOT NULL, message TEXT NOT NULL, at TEXT NOT NULL,
 UNIQUE(request_id,version,channel,event)
);
CREATE TABLE IF NOT EXISTS approval_outbox (
 request_id TEXT PRIMARY KEY REFERENCES approval_requests(id), generation INTEGER NOT NULL,
 processed INTEGER NOT NULL DEFAULT 0, lease_until TEXT, owner TEXT
);

