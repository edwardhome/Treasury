# 本機登錄格式

首版只用本機 CLI 或 CSV／JSON 寫入。標準 CSV 的每一列是一個 entity，欄位與 JSON 相同；布林值填 true／false 或 1／0，空白表示未提供。這不是任何券商原生檔案格式。

| entity | 必填欄位 | 主要選填欄位 |
|---|---|---|
| party | party_id, name | kind=person／organization |
| account | account_id, alias | broker=offline／fubon／esun, custodian, registrant_id |
| instrument | instrument_id, name, asset_class, currency, unit | market, symbol（字串）, share_class, liquidatable, stale_after_days |
| lot | lot_id, instrument_id, original_quantity | original_cost, acquired_on, funder_id, locked_quantity, lock_until, lock_condition, history_complete |
| event | event_id, account_id, instrument_id, lot_id, kind, effective_date | quantity, amount, fee, tax, currency, owner_id, source_id, external_id, transfer_id, cash_account_id, net_confirmed |
| allocation | allocation_id, lot_id, owner_id, quantity, effective_date | locked_quantity |
| valuation | valuation_id, instrument_id, effective_date, price, currency | method, verification, comparable, adopted, share_class, source_id |
| fx | rate_id, base_currency, quote_currency, rate, effective_date | verification, source_id |
| source | source_id, kind, label | — |

類別：listed_stock、fund、unlisted_equity、cash、deposit、private_debt、real_estate、other。金額與數量使用十進位字串，例如 "12.5"；代號 "0050" 不轉整數。數量與金額缺值不等於 0。

事件：opening、acquire、sell、planned、payment、dividend、interest、principal_return、transfer_in、transfer_out、adjustment、cash_deposit、cash_withdrawal、estimated_income。cash_payment／cash_income 是關聯現金腿，通常由程式建立。reversal 只能透過 correct 建立。

- `original_cost` 是原始批次的實際總成本。`amount` 依事件代表實際付款、實收金額或待核成交金額；賣出實收已扣費稅時明確填 `net_confirmed=true`，否則缺費稅不計確定已實現損益。
- 成交分批必須用不同穩定事件 ID；同 ID 改價量不能覆寫。不要用每次匯入新產生的隨機 ID 取代穩定來源 ID。
- 持倉由事件重建。`planned` 不算持有；`payment` 表示已付款待交割；之後 `acquire` 結清相應待交割單位，不再加一次待交割價值。
- 同一批次移倉使用同一 lot_id 與 transfer_id，等量 transfer_out／transfer_in，保留成本與原始取得日。不平衡時列在途，保留原持倉歸屬。部分移倉也必須雙邊等量。
- `allocation` 是該批次／該人的生效日起分配總量，不是額外買進。同一人可新增另一個 allocation_id 作日期版本。不可超配；登記人與出資人不會自動成為經濟歸屬人。
- 已分配單位的賣出或本金回收，明確提供 owner_id，使對應歸屬量減少。跨帳戶同一批次以批次歸屬比例呈現；不將帳戶總額與歸屬總額相加。
- `locked_quantity` 與 lock_until 控制鎖定；lock_condition 未清除前視為仍受條件限制。未上市股權預設不具可變現資格。
- `adjustment` 是股數調整，不當成買進，不增加原始成本。更正批次的原始事實時建立正確的新批次，再更正相應事件，避免重寫歷史。
- `cash_account_id` 必須指向同幣別且可明確辨識的現金批次。取得／付款會建立現金支出腿，收益／出售會建立現金收入腿；雙方用 related_event_id 關聯，不把出售當成外部入金。

估值 method：cost、market、nav、reference、manual。verification：unverified、scenario、verified。一般估值須 verified + comparable=true + adopted=true，且幣別／股份類別相同才採用（上市股票手動參考價例外見下方）；上市股票必須 market，基金必須 nav。價格按有效日取基準日以前的最新可用版本，原始記錄保留。`fx` 方向是 1 單位 base_currency = rate 單位 quote_currency；目前只採明確的直接方向，不自動跨幣推導。

```bash
python3 treasury record --file records.json --dry-run
python3 treasury record --file records.json --commit
python3 treasury correct --event original-event --file replacement.json --dry-run
python3 treasury correct --event original-event --file replacement.json --commit
python3 treasury attach --event event-id --file /private/document.pdf --document-id receipt-id --dry-run
python3 treasury attach --event event-id --file /private/document.pdf --document-id receipt-id --commit
python3 treasury report --owner owner-id --as-of 2025-12-31 --base-currency TWD
```

附件複製到私有 documents，記錄摘要與事件關係；報表不嵌入附件內容或私人絕對路徑。年度實收只加股息與利息，另列本金回收，預估收益不算實收。

上市股票另接受 `verification=user_supplied`：必須明確指定日期、manual 來源、market 方法、相同股別且 adopted=true。它代表使用者提供的手動參考價，不等同券商或即時行情核實；報表列待核、不據此認定可變現金額。後續行情使用新 valuation_id 新增版本，不覆寫原參考價。成本均價僅為展示，精確總成本與原始來源檔才是核對依據。
