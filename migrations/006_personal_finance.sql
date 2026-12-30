-- Shared FIN/CARD journal. Existing holdings and performance tables are unchanged.
CREATE TABLE fin_meta(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL);
INSERT INTO fin_meta VALUES(1,0);
CREATE TABLE fin_accounts(account_id TEXT PRIMARY KEY REFERENCES accounts,owner_id TEXT NOT NULL REFERENCES parties,currency TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE fin_batches(batch_id TEXT PRIMARY KEY,content_hash TEXT NOT NULL,base_revision INTEGER NOT NULL,expires_at TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE fin_events(event_id TEXT PRIMARY KEY,kind TEXT NOT NULL,owner_id TEXT NOT NULL REFERENCES parties,event_date TEXT NOT NULL,bank_date TEXT NOT NULL,period TEXT NOT NULL,currency TEXT NOT NULL,identity_key TEXT UNIQUE,payload TEXT NOT NULL,batch_id TEXT NOT NULL REFERENCES fin_batches,reversal_of TEXT UNIQUE REFERENCES fin_events,created_at TEXT NOT NULL);
CREATE TABLE fin_evidence(evidence_id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,source TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE fin_event_evidence(event_id TEXT REFERENCES fin_events,evidence_id TEXT REFERENCES fin_evidence,PRIMARY KEY(event_id,evidence_id));
CREATE TABLE fin_entries(event_id TEXT NOT NULL REFERENCES fin_events,line_no INTEGER NOT NULL,account_id TEXT REFERENCES fin_accounts,category TEXT NOT NULL,amount TEXT NOT NULL,currency TEXT NOT NULL,PRIMARY KEY(event_id,line_no));
CREATE TABLE fin_approvals(batch_id TEXT PRIMARY KEY REFERENCES fin_batches,content_hash TEXT NOT NULL,approved_at TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE fin_snapshots(owner_id TEXT NOT NULL,day TEXT NOT NULL,revision INTEGER NOT NULL,payload TEXT NOT NULL,previous_payload TEXT,PRIMARY KEY(owner_id,day,revision));
CREATE INDEX fin_dates ON fin_events(owner_id,event_date,bank_date);
INSERT INTO schema_migrations VALUES(6,datetime('now'));
PRAGMA user_version=6;
