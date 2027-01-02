-- Private review sidecar only; append-only user acknowledgement of settlement.
CREATE TABLE reconciliation_settlements (seq INTEGER PRIMARY KEY, payload TEXT NOT NULL);
PRAGMA user_version=2;
