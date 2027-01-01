-- Private review sidecar only. Never apply to ledger.sqlite3.
CREATE TABLE reconciliation_meta (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL);
INSERT INTO reconciliation_meta VALUES(1,0);
CREATE TABLE reconciliation_accounts (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE reconciliation_versions (seq INTEGER PRIMARY KEY, confirmation_id TEXT NOT NULL, payload TEXT NOT NULL);
CREATE INDEX reconciliation_chain ON reconciliation_versions(confirmation_id,seq);
CREATE TABLE reconciliation_requests (request_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE reconciliation_draft (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);
CREATE TABLE reconciliation_policy (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);
PRAGMA user_version=1;
CREATE TABLE reconciliation_bindings (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
