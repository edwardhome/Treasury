# SQLite 逐表結構

由空白合成帳本及公開建表程式產生，不包含個人紀錄。正式帳本 schema version 5。JSON payload 的業務欄位以對應模型、解析器及維護 schema 為準。

## 正式帳本 ledger.sqlite3

### account_policies

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| account_id | TEXT | 1 |  |  |
| start_day | TEXT |  | 是 |  |
| owner_id | TEXT |  |  |  |
| cost_method | TEXT |  | 是 |  |
| baseline_confirmed | INTEGER |  | 是 |  |
| cash_complete | INTEGER |  | 是 |  |
| created_at | TEXT |  | 是 |  |

外鍵：`owner_id` → `parties.party_id`。

外鍵：`account_id` → `accounts.account_id`。

### accounts

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| account_id | TEXT | 1 |  |  |
| broker | TEXT |  | 是 |  |
| alias | TEXT |  | 是 |  |
| identity_hash | TEXT |  |  |  |
| created_at | TEXT |  | 是 |  |
| registrant_id | TEXT |  |  |  |
| custodian | TEXT |  |  |  |

外鍵：`registrant_id` → `parties.party_id`。

### allocations

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| allocation_id | TEXT | 1 |  |  |
| lot_id | TEXT |  | 是 |  |
| owner_id | TEXT |  | 是 |  |
| quantity | TEXT |  | 是 |  |
| locked_quantity | TEXT |  | 是 | '0' |
| effective_date | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |

外鍵：`owner_id` → `parties.(主鍵)`。

外鍵：`lot_id` → `lots.(主鍵)`。

### analytical_inputs

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| kind | TEXT |  | 是 |  |
| effective_at | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| account_id | TEXT |  |  |  |
| payload | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |

外鍵：`account_id` → `accounts.account_id`。

### asset_events

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| event_id | TEXT | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| instrument_id | TEXT |  | 是 |  |
| lot_id | TEXT |  |  |  |
| kind | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |
| quantity | TEXT |  |  |  |
| amount | TEXT |  |  |  |
| currency | TEXT |  | 是 |  |
| fee | TEXT |  |  |  |
| tax | TEXT |  |  |  |
| source_id | TEXT |  | 是 |  |
| external_id | TEXT |  | 是 |  |
| transfer_id | TEXT |  |  |  |
| related_event_id | TEXT |  |  |  |
| owner_id | TEXT |  |  |  |
| cash_account_id | TEXT |  |  |  |
| net_confirmed | INTEGER |  | 是 | 0 |

外鍵：`cash_account_id` → `accounts.(主鍵)`。

外鍵：`owner_id` → `parties.(主鍵)`。

外鍵：`related_event_id` → `asset_events.(主鍵)`。

外鍵：`source_id` → `sources.(主鍵)`。

外鍵：`lot_id` → `lots.(主鍵)`。

外鍵：`instrument_id` → `instruments.(主鍵)`。

外鍵：`account_id` → `accounts.(主鍵)`。

### benchmark_intraday

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| benchmark | TEXT | 1 | 是 |  |
| day | TEXT | 2 | 是 |  |
| minute | TEXT | 3 | 是 |  |
| payload | TEXT |  | 是 |  |

### comparison_cases

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| case_id | TEXT | 1 | 是 |  |
| revision | INTEGER | 2 | 是 |  |
| scope | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### comparison_links

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| case_id | TEXT | 1 | 是 |  |
| revision | INTEGER | 2 | 是 |  |
| event_id | TEXT | 3 | 是 |  |
| quantity | TEXT |  | 是 |  |

外鍵：`event_id` → `asset_events.event_id`。

### comparison_points

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| case_id | TEXT | 1 | 是 |  |
| revision | INTEGER | 2 | 是 |  |
| day | TEXT | 3 | 是 |  |
| plan | TEXT | 4 | 是 |  |
| payload | TEXT |  | 是 |  |

### daily_snapshot_items

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| snapshot_id | INTEGER | 1 | 是 |  |
| item_index | INTEGER | 2 | 是 |  |
| payload | TEXT |  | 是 |  |

外鍵：`snapshot_id` → `daily_snapshots.snapshot_id`。

### daily_snapshots

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| snapshot_id | INTEGER | 1 |  |  |
| scope | TEXT |  | 是 |  |
| day | TEXT |  | 是 |  |
| currency | TEXT |  | 是 |  |
| revision | INTEGER |  | 是 |  |
| active | INTEGER |  | 是 |  |
| input_hash | TEXT |  | 是 |  |
| quality | TEXT |  | 是 |  |
| reason | TEXT |  |  |  |
| payload | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |

### documents

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| document_id | TEXT | 1 |  |  |
| relative_path | TEXT |  | 是 |  |
| sha256 | TEXT |  | 是 |  |
| event_id | TEXT |  |  |  |
| recorded_at | TEXT |  | 是 |  |

外鍵：`event_id` → `asset_events.(主鍵)`。

### email_messages

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| message_id | TEXT | 1 |  |  |
| sha256 | TEXT |  | 是 |  |
| parser_version | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| received_at | TEXT |  | 是 |  |

### email_observations

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| message_id | TEXT | 1 | 是 |  |
| observation_id | TEXT | 2 | 是 |  |
| payload | TEXT |  | 是 |  |

外鍵：`message_id` → `email_messages.(主鍵)`。

### email_revisions

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| id | INTEGER | 1 |  |  |
| message_id | TEXT |  | 是 |  |
| sha256 | TEXT |  | 是 |  |
| parser_version | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |

### email_transactions

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| transaction_id | TEXT | 1 |  |  |
| payload | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| event_id | TEXT |  |  |  |
| event_fingerprint | TEXT |  |  |  |
| updated_at | TEXT |  | 是 |  |

外鍵：`event_id` → `asset_events.(主鍵)`。

### event_conflicts

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| conflict_id | TEXT | 1 |  |  |
| event_id | TEXT |  | 是 |  |
| category | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### fill_receipts

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| fill_id | INTEGER | 1 |  |  |
| event_time | TEXT |  |  |  |
| received_at | TEXT |  | 是 |  |
| channel | TEXT |  | 是 |  |
| booked | INTEGER |  | 是 | 0 |
| reason | TEXT |  |  |  |

外鍵：`fill_id` → `fills.id`。

### fills

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| id | INTEGER | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| day | TEXT |  | 是 |  |
| symbol | TEXT |  | 是 |  |
| side | TEXT |  | 是 |  |
| order_no | TEXT |  | 是 |  |
| filled_no | TEXT |  | 是 |  |
| shares | INTEGER |  | 是 |  |
| price | TEXT |  | 是 |  |
| fee | TEXT |  |  |  |
| tax | TEXT |  |  |  |
| net | TEXT |  |  |  |
| source | TEXT |  | 是 |  |
| run_id | TEXT |  |  |  |
| settlement_day | TEXT |  |  |  |
| source_hash | TEXT |  |  |  |
| source_row | INTEGER |  |  |  |

外鍵：`run_id` → `sync_runs.(主鍵)`。

外鍵：`account_id` → `accounts.(主鍵)`。

### finance_settings

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### fx_rates

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| rate_id | TEXT | 1 |  |  |
| base_currency | TEXT |  | 是 |  |
| quote_currency | TEXT |  | 是 |  |
| rate | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |
| source_id | TEXT |  | 是 |  |
| verification | TEXT |  | 是 |  |

外鍵：`source_id` → `sources.(主鍵)`。

### holding_states

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| lot_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

外鍵：`lot_id` → `lots.(主鍵)`。

外鍵：`account_id` → `accounts.(主鍵)`。

### instruments

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| instrument_id | TEXT | 1 |  |  |
| name | TEXT |  | 是 |  |
| asset_class | TEXT |  | 是 |  |
| currency | TEXT |  | 是 |  |
| unit | TEXT |  | 是 |  |
| market | TEXT |  |  |  |
| symbol | TEXT |  |  |  |
| share_class | TEXT |  |  |  |
| liquidatable | INTEGER |  | 是 | 0 |
| stale_after_days | INTEGER |  | 是 | 30 |

### intraday_revisions

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| scope | TEXT | 1 | 是 |  |
| minute | TEXT | 2 | 是 |  |
| series | TEXT | 3 | 是 |  |
| revision | INTEGER | 4 | 是 |  |
| payload | TEXT |  | 是 |  |

### ledger_events

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| id | INTEGER | 1 |  |  |
| event_id | TEXT |  | 是 |  |
| account_id | TEXT |  | 是 |  |
| day | TEXT |  | 是 |  |
| symbol | TEXT |  | 是 |  |
| kind | TEXT |  | 是 |  |
| shares | INTEGER |  | 是 |  |
| total_cost | TEXT |  |  |  |
| amount | TEXT |  |  |  |
| transfer_id | TEXT |  |  |  |
| source | TEXT |  | 是 |  |
| source_hash | TEXT |  |  |  |
| source_row | INTEGER |  |  |  |
| cutoff | TEXT |  | 是 | 'end_of_day' |

外鍵：`account_id` → `accounts.(主鍵)`。

### legacy_quarantine

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| id | INTEGER | 1 |  |  |
| source_table | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| source_path | TEXT |  | 是 |  |
| imported_at | TEXT |  | 是 |  |

### loan_interest_history

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| contract_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### loan_payments

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| contract_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### lots

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| lot_id | TEXT | 1 |  |  |
| instrument_id | TEXT |  | 是 |  |
| acquired_on | TEXT |  |  |  |
| original_quantity | TEXT |  | 是 |  |
| original_cost | TEXT |  |  |  |
| currency | TEXT |  | 是 |  |
| funder_id | TEXT |  |  |  |
| locked_quantity | TEXT |  | 是 | '0' |
| lock_until | TEXT |  |  |  |
| lock_condition | TEXT |  |  |  |
| history_complete | INTEGER |  | 是 | 0 |
| needs_review | INTEGER |  | 是 | 0 |
| created_at | TEXT |  | 是 |  |

外鍵：`funder_id` → `parties.(主鍵)`。

外鍵：`instrument_id` → `instruments.(主鍵)`。

### parties

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| party_id | TEXT | 1 |  |  |
| name | TEXT |  | 是 |  |
| kind | TEXT |  | 是 |  |

### performance_monthly

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| scope | TEXT | 1 | 是 |  |
| month | TEXT | 2 | 是 |  |
| revision | INTEGER | 3 | 是 |  |
| payload | TEXT |  | 是 |  |

### pledge_collateral

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| contract_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### pledge_contracts

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| contract_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### portfolio_intraday

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| scope | TEXT | 1 | 是 |  |
| currency | TEXT | 2 | 是 |  |
| day | TEXT | 3 | 是 |  |
| session | TEXT | 4 | 是 |  |
| minute | TEXT | 5 | 是 |  |
| series | TEXT | 6 | 是 |  |
| revision | INTEGER |  | 是 |  |
| payload | TEXT |  | 是 |  |

### position_rows

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| snapshot_id | INTEGER | 1 | 是 |  |
| symbol | TEXT | 2 | 是 |  |
| kind | TEXT | 3 | 是 |  |
| shares | INTEGER |  | 是 |  |

外鍵：`snapshot_id` → `position_snapshots.(主鍵)`。

### position_snapshots

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| snapshot_id | INTEGER | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| broker_day | TEXT |  | 是 |  |
| fetched_at | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| reason | TEXT |  | 是 |  |
| run_id | TEXT |  |  |  |
| baseline_fill_ids | TEXT |  | 是 |  |
| baseline_event_ids | TEXT |  | 是 |  |

外鍵：`run_id` → `sync_runs.(主鍵)`。

外鍵：`account_id` → `accounts.(主鍵)`。

### recalculation_queue

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| scope | TEXT | 1 | 是 |  |
| from_day | TEXT | 2 | 是 |  |
| reason | TEXT | 3 | 是 |  |

### receivable_payments

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| claim_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### receivables

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| claim_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| scope | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |

### receiver_quarantine

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| id | INTEGER | 1 |  |  |
| account_id | TEXT |  |  |  |
| category | TEXT |  | 是 |  |
| received_at | TEXT |  | 是 |  |

### reconciliation

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| id | INTEGER | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| symbol | TEXT |  | 是 |  |
| basis | TEXT |  | 是 |  |
| expected_shares | INTEGER |  |  |  |
| actual_shares | INTEGER |  |  |  |
| difference | INTEGER |  |  |  |
| reason | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| snapshot_id | INTEGER |  |  |  |
| created_at | TEXT |  | 是 |  |

外鍵：`snapshot_id` → `position_snapshots.(主鍵)`。

外鍵：`account_id` → `accounts.(主鍵)`。

### reviews

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| review_id | TEXT | 1 |  |  |
| account_id | TEXT |  |  |  |
| lot_id | TEXT |  |  |  |
| event_id | TEXT |  |  |  |
| category | TEXT |  | 是 |  |
| status | TEXT |  | 是 | 'pending' |
| created_at | TEXT |  | 是 |  |

### runtime_state

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| scope | TEXT | 1 |  |  |
| revision | INTEGER |  | 是 |  |
| payload | TEXT |  | 是 |  |

### schema_migrations

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| version | INTEGER | 1 |  |  |
| applied_at | TEXT |  | 是 |  |

### source_health

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| source_id | TEXT | 1 |  |  |
| checked_at | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |

### sources

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| source_id | TEXT | 1 |  |  |
| kind | TEXT |  | 是 |  |
| label | TEXT |  | 是 |  |

### sync_runs

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| run_id | TEXT | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| start_day | TEXT |  | 是 |  |
| end_day | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| started_at | TEXT |  | 是 |  |
| finished_at | TEXT |  |  |  |
| row_count | INTEGER |  | 是 | 0 |
| error_class | TEXT |  |  |  |
| window_plan | TEXT |  | 是 | '[]' |

外鍵：`account_id` → `accounts.(主鍵)`。

### valuations

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| valuation_id | TEXT | 1 |  |  |
| instrument_id | TEXT |  | 是 |  |
| effective_date | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |
| price | TEXT |  | 是 |  |
| currency | TEXT |  | 是 |  |
| method | TEXT |  | 是 |  |
| source_id | TEXT |  | 是 |  |
| verification | TEXT |  | 是 |  |
| comparable | INTEGER |  | 是 | 0 |
| adopted | INTEGER |  | 是 | 0 |
| share_class | TEXT |  |  |  |

外鍵：`source_id` → `sources.(主鍵)`。

外鍵：`instrument_id` → `instruments.(主鍵)`。

### windows

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| window_id | INTEGER | 1 |  |  |
| run_id | TEXT |  | 是 |  |
| account_id | TEXT |  | 是 |  |
| start_day | TEXT |  | 是 |  |
| end_day | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| row_count | INTEGER |  | 是 | 0 |
| error_class | TEXT |  |  |  |
| fetched_at | TEXT |  | 是 |  |

外鍵：`account_id` → `accounts.(主鍵)`。

外鍵：`run_id` → `sync_runs.(主鍵)`。

## 人工核對庫 reviews/reviews.sqlite3

### maintenance_notes

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| record_id | TEXT | 1 |  |  |
| payload | TEXT |  | 是 |  |

### review_history

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| revision | INTEGER | 1 |  |  |
| transaction_id | TEXT |  | 是 |  |
| source_version | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| values_json | TEXT |  | 是 |  |
| note | TEXT |  | 是 |  |
| created_at | TEXT |  | 是 |  |


## 歷史成交庫 history/history.sqlite3

版本 1；歷史成交只供證據與核對，不直接改正式持倉。

### history_accounts

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| account_id | TEXT | 1 |  |  |
| identity_hash | TEXT |  | 是 |  |

### history_runs

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| account_id | TEXT | 1 |  |  |
| start_day | TEXT |  | 是 |  |
| end_day | TEXT |  | 是 |  |
| status | TEXT |  | 是 |  |
| updated_at | TEXT |  | 是 |  |

### history_trades

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| trade_id | TEXT | 1 |  |  |
| account_id | TEXT |  | 是 |  |
| day | TEXT |  | 是 |  |
| symbol | TEXT |  | 是 |  |
| payload | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |

### history_variants

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| trade_id | TEXT | 1 | 是 |  |
| sha256 | TEXT | 2 | 是 |  |
| payload | TEXT |  | 是 |  |
| recorded_at | TEXT |  | 是 |  |

### history_windows

| 欄位 | SQLite 型別 | 主鍵序位 | NOT NULL | 預設 |
|---|---|---|---|---|
| account_id | TEXT | 1 | 是 |  |
| start_day | TEXT | 2 | 是 |  |
| end_day | TEXT | 3 | 是 |  |
| status | TEXT |  | 是 |  |
| row_count | INTEGER |  | 是 |  |
| error | TEXT |  |  |  |
| checked_at | TEXT |  | 是 |  |


## 選用 schema 6：共用個人財務分錄

`006_personal_finance.sql` 以同庫新增 fin_accounts、fin_batches、fin_events、fin_entries、fin_evidence、fin_event_evidence、fin_approvals、fin_snapshots、fin_meta。關聯為 accounts → fin_accounts；batches → events → entries；events ↔ evidence；batch → approval。既有股票、持倉、費稅、每日快照及績效表不改。fin_entries 的 amount 為精確十進位字串，借正貸負；每筆同幣別總和零。核心資料與衍生快照保留版本，不覆寫歷史。

FIN-03 沿用 schema 6：`bank_source` 與 `bank_observation` 是 fin_events 的非金流證據；`bank_cash` 經共用 FIN 核准後產生 deposit／分類對應分錄。原始附件仍登錄 documents。私人 preview 檔在 `imports/bank-preview`，沒有核准不進正式事件。詳見 [銀行資料覆蓋](BANK-COVERAGE.md)。
