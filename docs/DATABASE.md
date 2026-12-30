# SQLite 資料結構與維護

Treasury 是個人自架單機帳本，正式資料庫為 `$TREASURY_DATA_DIR/ledger.sqlite3`。未設定時使用 `$XDG_DATA_HOME/treasury/ledger.sqlite3`，再退回 `~/.local/share/treasury/ledger.sqlite3`。目前 `PRAGMA user_version = 5`；版本化 SQL 在 `migrations/`。資料不在原始碼或 Git 內。

人工郵件更正與核對備註另存同一私人資料根目錄的 `reviews/reviews.sqlite3`。它也是 SQLite，獨立於正式持倉，避免「修正候選」直接改帳。完整欄位、型別、主鍵與外鍵見 [逐表結構](DATABASE-SCHEMA.md)。

## 資料流程

```mermaid
flowchart TD
  F[富邦唯讀 API] --> S[庫存與成交來源紀錄]
  S --> E[正式事件與批次]
  S --> C[券商快照核對]
  G[Gmail 唯讀 API] --> M[email_messages 郵件證據]
  M --> O[email_observations 解析觀察]
  O --> T[email_transactions 交易候選與去重]
  T --> R[人工核對 reviews.sqlite3]
  T --> B[明確核實與入帳切換日檢查]
  B --> E
  U[前端資料維護] --> P[副本預覽與備份]
  P --> L[借款 債權 利率 收付款紀錄]
  E --> V[持倉重建與估值]
  L --> V
  V --> Q[私人報表 每日快照 績效]
```

前端把候選標記「人工核對完成」只寫人工核對庫，不會呼叫郵件入帳，也不會改寫 Gmail 原文、解析證據或富邦同步結果。需正式入帳時仍由本機明確指定帳戶、切換日並通過原有檢查。前端的核對結果目前不會自動覆蓋 DCA 分析來源；分析仍標示待核，直到後續明確的入帳／分析核定流程完成。

## 核心分層

| 分層 | 主要資料表 | 用途與維護原則 |
|---|---|---|
| 身分與帳戶 | `parties`, `accounts`, `account_policies` | 歸屬人、券商帳戶、同步切換日與成本政策；登記人不等於經濟歸屬人 |
| 標的與批次 | `instruments`, `lots`, `allocations` | 跨資產標的、原始取得日與成本、分配數量；不要直接改批次成本來修正歷史交易 |
| 正式帳本 | `asset_events`, `fills`, `ledger_events`, `sources` | 事件重建持倉；外部識別與穩定事件 ID 防重送。更正採沖銷／替代，不刪交易 |
| 券商同步與核對 | `sync_runs`, `windows`, `position_snapshots`, `position_rows`, `reconciliation`, `reviews` | 同步覆蓋、券商觀察庫存與差異；快照不能當新買進重加股數 |
| 估值與匯率 | `valuations`, `fx_rates` | 有效日期、版本與來源；以報表基準日或之前資料計算，缺值不當零 |
| 私人附件 | `documents` | 附件相對路徑及摘要，檔案另放私人附件目錄 |
| 分析與績效 | `analytical_inputs`, `daily_snapshots`, `daily_snapshot_items`, `portfolio_intraday`, `intraday_revisions`, `performance_monthly`, `comparison_cases`, `comparison_links`, `comparison_points` | 現金流、行情、每日快照及賣出後比較；分析結果不回寫持倉 |
| 郵件接入 | `email_messages`, `email_revisions`, `email_observations`, `email_transactions` | Message ID 去重、解析版本、原始交易識別、候選合併；正式明細優先 |
| 質押與限制 | `holding_states`, `pledge_contracts`, `pledge_collateral` | 持股狀態、借款與擔保品。質押變更不產生買賣損益 |
| 利息與還款 | `loan_interest_history`, `loan_payments` | 有效日利率與已發生還款記錄；登錄不是銀行付款指令 |
| 私人債權 | `receivables`, `receivable_payments` | 面額、減損、應收及實收分離；關聯既有資產／利息事件避免重計 |
| 完整性及健康 | `finance_settings`, `source_health`, `schema_migrations` | 完整性須人工確認，來源成功不代表帳務已全部核實 |
| 人工維護庫 | `review_history`, `maintenance_notes` | 追加修改歷史與待補充備註，保留原始值，衝突時拒絕覆寫 |

具體實際表名以逐表結構文件為準；部分舊同步表保留供相容與審計，不應作新功能的唯一資料來源。

## 關聯與識別

- `accounts.account_id` 對應事件、批次在帳戶中的持有位置及券商同步。`instruments.instrument_id` 是內部標的 ID，股票代碼只是欄位。
- `lots.lot_id` 保留原始取得資訊；事件以 `account_id + lot_id` 重建部位。跨帳戶移倉保留批次，以共同轉帳 ID 配對。
- `allocations.lot_id + owner_id` 表示經濟歸屬。全帳戶視角與歸屬視角不能相加。
- `email_messages.message_id` 對應 Gmail 郵件，`email_observations.observation_id` 對應解析觀察，`email_transactions.transaction_id` 對應去重後候選。候選可能被新證據標記 `superseded`；人工更正以候選 ID 和來源指紋連結。
- `contract_id`、`collateral_id`、`claim_id` 表示穩定業務實體，`record_id` 表示一次版本。契約條件與利率新增版本，還款紀錄是追加的實際收付事件。
- `scope` 是歸屬範圍。網頁維護僅開放目前單機的 `all` 管理入口，不能透過其他歸屬報表讀寫全部資料。

## 金額、缺值與日期

新帳本採十進位字串加 Python `Decimal` 做精確運算；部分早期同步表保留整數股數與字串金額。不要把 `TEXT` 金額轉成 SQLite 浮點 `REAL` 後相加。`NULL` 表示未知，不可補成 0。JSON `payload` 也含精確字串、布林核實旗標與來源資訊。

事件 `effective_date`、估值日期和契約生效日決定資料適用時間；`created_at`／`recorded_at` 是系統記錄時間。網頁時間格式只是顯示處理，資料庫仍保留完整時間。晚收到的歷史郵件不能因收信日改成當日買進。

## 如何擴充自動來源

1. 在 `adapters/` 新增查詢或轉換器，只輸出正規化紀錄，不直接修改持倉。
2. 定義穩定來源識別、交易識別、費稅精度及歷史覆蓋；缺值與同鍵不同價列待核。
3. 使用現有同步／事件寫入函式驗證、去重及計算。信件只作補充證據，避免同一交易同時從 API 與郵件入帳。
4. 用完全合成資料測試重跑、分批成交、更正、跨來源重複與期初切換。
5. 需要新表時新增版本化遷移；先以 SQLite backup API 建立一致副本，在副本驗證外鍵、事件數、股數、成本與報表，再正式切換。

## 日常維護

- 優先用「管理 → 資料維護」新增版本、預覽影響並保存。原始成交、持倉、成本修正仍走既有事件更正流程；核對備註不能代替成本調整。
- 不對運作中的 SQLite 只複製主檔；請使用 SQLite backup API，並備份 `reviews/`、附件及其清單。WAL／SHM 是運作狀態，勿放 Git。
- 檢查使用 `PRAGMA integrity_check`、`PRAGMA foreign_key_check` 與 `PRAGMA user_version`；先在隔離還原副本執行。
- 讀取資料庫使用唯讀連線。不要手動 `UPDATE`／`DELETE` 正式事件、郵件候選或已產生快照。
- 前端每次財務保存前建立 `backups/before-web-maintenance-*.sqlite3`。人工核對庫為追加歷史，可在表單重新採用舊值產生新版本，不刪除審計歷史。

## 歷史成交證據庫

`history/history.sqlite3` 是版本 1 的私人 SQLite，與 schema 5 正式帳本分開。五張表保存帳戶身分對應、去重成交、衝突版本、查詢區間及執行狀態；不改持倉事件。歷史回補與日常富邦成交以穩定識別合併，玉山郵件保留自己的券商來源。詳見 [回補、時間軸與成本](HISTORY.md)。
