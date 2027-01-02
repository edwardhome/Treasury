# Treasury 私有唯讀 API

既有端口與存取範圍維持不變；只接受 GET/HEAD，寫入方法回 405。財務資料不能由 URL 切換所有者。所有數字以十進位字串提供，缺值 null；時間在 API 保留時區與精度，頁面統一台北時間 `MM/DD HH:mm:ss`。

## GET /v1/portfolio

僅 scope=all 可讀取這份全帳戶匯總，其他範圍回 404。回應仍為 `{scope,status,as_of,revision,report}`。原有 `analytics.unified`、`holdings`、`holdings_by_account`、`daily`、`intraday`、`performance`、`comparisons` 保留。

v0.4 新增：

- `report.assets[].holding_states`：選定範圍內的 AVAILABLE/PLEDGED/LOCKED/TRUST/IN_TRANSIT 數量、保管機構。未知機構為 null。
- `report.analytics.finance`：`total_assets`、`priced_assets`、`total_liabilities`、`confirmed_liabilities`、`unverified_contracts`、`net_assets`、`liquidatable_assets`、`annual_funding_cost`、`receivable_annual_received`。
- `finance.contracts[]`：本金、應計／實付／應付利息、擔保價值、維持率、追繳參考價、利率版本、到期日、距到期天數、下跌情境。`verified:false` 表示參考資料，不是已確認負債。
- `finance.receivables[]`：借款人代稱、未償面額、保守估值、減損比例、應收及實收利息、逾期、來源與費用。
- `report.analytics.dca`：已解析 DCA 的本金曲線、每月投入、股數、均價、費用、成功率、分類占比、XIRR、含息報酬與缺資料原因。`unverified_count` 非零時仍需人工核實。
- `report.analytics.sources[]`：來源 ID、最後檢查時間、ok/review/error；不含郵件正文、地址或 Token。

`unified.price_day` 是持有標的行情中的最近交易日期；不同日期報價不混算單日漲跌。`unified.price_change_estimate` 使用目前持股數量，因此標示「最近一個交易日持倉漲跌（估算）」，並非完整已交割投資損益。

## 其餘介面

`/v1/broker` 仍為富邦核對快照；`/v1/live`、`/v1/stream`、`/v1/intraday?date=YYYY-MM-DD`、`/v1/performance/monthly` 保留。不新增瀏覽器直接連 Gmail 或券商的路徑。HTTP 服務不開啟 SQLite、不處理憑證、不觸發同步。財務寫入只經本機 CLI。

來源核實與詳細欄位說明見 [v0.4](V04.md)。郵件 Message ID、原始 MIME 與 OAuth 狀態只留在本機，不出現在以上 API。

## 多介面監聽

`treasury serve --bind 0.0.0.0 --port 50003 --scope all` 可同時從主機的區網、私有 VPN 與 loopback 位址連入。0.0.0.0 是監聽設定，瀏覽器使用主機實際 IP。Host 必須符合該連線的本機目的位址與端口；拒絕任意網域與錯誤端口。預設仍為 127.0.0.1，程式不修改路由、防火牆或 VPN。

## 人工維護 API

此區取代「所有 HTTP 入口一律唯讀」的舊限制。既有報表 GET 保持唯讀；只有以下兩個本機維護端點可寫入，沒有任何券商交易呼叫。

所有請求需 `Authorization: Bearer <editor.key>`、合法 Host，且僅 `all` 範圍。寫入另需相同來源的 Origin、`Content-Type: application/json`、Content-Length，最多 16 KiB。沒有 CORS 跨站開放。金鑰由本機 `scripts/setup_editor.py` 建立，不出現在 HTML、查詢參數或日誌。

| 方法及路徑 | 行為 |
|---|---|
| `GET /v1/email/reviews` | 取得候選原始欄位、人工覆核值、版本、狀態與歷史 |
| `PUT /v1/email/reviews` | 儲存 `id, source_version, revision, values, status, note`。status 為 draft/reviewed/excluded；values 必須含完整表單欄位。正式帳本寫入數固定為 0 |
| `GET /v1/maintenance` | 回傳表單 schema、既有版本、可選帳戶／批次、資料版本 |
| `POST /v1/maintenance` | 記憶體副本預覽，無帳本寫入 |
| `PUT /v1/maintenance` | 再驗證版本，備份後追加財務版本並重新發布；核對備註僅寫人工維護庫 |

維護 POST/PUT 格式為 `version, kind, base_id, values, effective_date, note, request_id`；request_id 是 32 字元 UUID hex，kind 及 values 使用 GET 回傳的 schema。空白數值傳 null，布林值傳 JSON boolean。修改後必須重新預覽。409 表示來源或版本變動，需重新載入後核對；400 表示欄位不符合規則，輸入不應清空。已入帳候選禁止直接修改。保存成功但發布失敗時回 `saved:true, published:false`，不可誤認未儲存而再次新增。

`GET /healthz` 現在回 `read_only:false, broker_read_only:true`，區分本機帳務維護與券商唯讀操作。獨立靜態 HTML 匯出本身仍不能寫帳。

## 歷史成交時間軸

`GET /v1/history`：僅 `all` 範圍，接受合法 Host，無查詢參數，不接受 POST／PUT。回傳 `rows`（去重逐筆成交）、`coverage`（區間／回補狀態）、`reconciliation`（成交淨股數／帳本／券商庫存）、`accounts`（內部帳戶別名及券商）、`position_writes:0`。

此端點只讀本機 SQLite 與券商快照，不發出券商查詢。原有 `/v1/portfolio`、`/v1/broker` 仍只讀發布檔案。成交 `amount` 是價金，`total` 是已知實付／實收總價；缺費稅或淨額則 `total:null`。`status:conflict`／`unsupported_type` 的紀錄不列入現股成交淨股數核對。其他歸屬範圍回 404，避免跨範圍洩漏。

## 個人財務開發介面

本版無新增銀行網路或 HTTP 寫入端點。`treasury fin upgrade|prepare|approve|summary|history|candidates|restore` 提供本機操作；`report.analytics.personal_finance` 是核准資料的歸屬過濾唯讀模型，前端 `#personal-finance` 顯示。`summary --scenario` 僅計算情境，不寫分錄。欄位與命令見 [個人財務文件](PERSONAL-FINANCE.md)。

### 個人財務：手動信託來源

離線報表 `personal_finance.owners[].ctbc_trust[]` 提供來源別名、last_import、last_transaction、verified_through、status、covered、gaps、suggested、summary、timeline。`summary.balances` 的 cash_change/net_quantity_change 是期間變動，calculated_cash/calculated_quantity 可為 null，balance_verified 固定為 false，不能充當銀行核實餘額。時間軸區分 purchase/sale/transfer，保留交易區間與來源單價，轉出成本未知為 null。完整帳號和來源原文不輸出，其他 owner 資料仍由既有 scope 過濾。

沒有新增 HTTP 寫入或下載端點。批次建立與雜湊核准使用 [本機 CLI](CTBC-TRUST.md)，沿用共用 FIN 寫入鎖與原子性。

## FIN 修訂 1.2

`personal_finance.owners[]` 增加 `financing[]` 與 `receivables[]`，仍由既有 owner/scope 過濾，不新增 HTTP 寫入端點。

- financing：relationship_id、label、currency、verified_principal、verified_as_of、estimated_principal（替代情境，禁止相加）、unknown_loans、observed_ratio/observed_at、computed_ratio/price_at/quantity/price/principal_basis/basis_status、threshold、timeline、scenarios。
- timeline：date、kind、debt_id、new_debt_id。核准、合約到期、用途確認、實際換約及結清分開，不含銀行原始識別與憑證。
- receivables：匿名 alias、candidate_amount、advanced、principal、interest_received、fees、conservative_value、funding_relationship、maturity、status。未證實數值為 null；用途不抵銷借款。
- payroll.status 可為「已核淨薪、應發待補」，gross/self_contribution 保留 null；已配對的換約及私人還款不顯示為薪資。
- debt_timeline.releases 排除借新還舊的舊貸；未知新到期使整體清償日維持未定。

事件與精確欄位契約見 [換約與應收款](FIN-REFINANCE.md)。

已確認本金匯入後，`finance.confirmed_principal` 與 `fin_loans` 共用 FIN 本金錨點；明確 legacy_contract_id 對應的舊借款參考不再加總或列為未歸屬。`observed_maintenance_ratio/observed_maintenance_at` 保存券商觀測口徑。未核費息不假定為零，總負債及淨資產仍依完整性判定。

FIN-03：`GET /v1/banks` 回傳目前歸屬範圍的銀行覆蓋資料。`accounts` 含最後交易日、已核餘額基準、月份與缺月、欄位可得性、原始摘要、分類及配對原因、對帳差額。不同幣別及帳戶分列；僅全帳本範圍帶專用信箱盤點狀態。私人預覽不代表入帳。`bank preview/stage/poll/coverage` 與核准方式見 [銀行資料覆蓋](BANK-COVERAGE.md)。沒有新增 HTTP 寫入端點。

### 銀行快照與交割款

`GET /v1/banks` 新增 `balance_preview`（私人待核觀測、候選範圍試算、卡費觀測）及 `settlements`（券商淨額、到期日、費稅、已配對／剩餘款、狀態）。依 viewer 歸屬範圍篩選，不把其他人的預覽嵌入回應。`GET /v1/portfolio` 的 `report.analytics.settlements` 顯示同一應收；`settlement_sync` 的錯誤不等於應收歸零。

所有預覽均 `posted=false`。已核銀行流水連結才可減少待交割，不提供 HTTP 下單或資金操作。完整欄位與回復方式見 [FIN04](FIN04.md)。

### Asset categories and observed daily values

`GET /v1/portfolio` adds `report.analytics.asset_categories` with id, label, view, count, priced_subtotal (nullable) and unpriced_count. Holdings include asset_category; scoped asset lots include instrument market. Private category assignment configuration is never embedded.

`report.analytics.observed_daily` contains day, as_of, price_day, stock_value (nullable), priced_assets (nullable), unpriced_count and quality=observed. These are actual saved market value observations, not official closes or investment performance. daily_pnl and total_value are null. Existing daily snapshots remain unchanged. Top-level observation_sync reports save status; deferred persistence does not invalidate a successful market query.

### Liability navigation

`report.analytics.liabilities` is a read-only projection of existing approved personal-finance debts, card journal balances and unmatched legacy pledge contracts. It contains `items`, five `categories` (card, mortgage, personal, pledge, other), per-currency `totals` and separate `card_observations`. Known principal/card balances are summed once per currency; missing amounts remain null. Unconfirmed card observations are never added to the total. Legacy placeholder rows are replaced by their detailed contract rather than counted twice. Existing source scope filtering is preserved.

A contract may supply `liability_category`; otherwise card journal IDs, legacy pledge links and recognizable Chinese loan labels determine the display category. Unrecognized loans appear under other. This does not change any journal entries or liability calculations used by the existing overview. The liability sidebar links to the existing repayment timeline and maintenance page.


### 自動化與信用卡核對

全帳本 `/v1/portfolio` 的 `report.analytics.automation` 提供 backup、daily、market、card-email 狀態，包含 status、checked_at 及工作特定的品質／連線／驗證結果。其他歸屬範圍不嵌入這些全帳本狀態。

`report.analytics.card_email` 提供查詢時間、郵件／交易／待核數、auto_post 及最多一百筆核對摘要，包含卡末碼、日期、金額、幣別、類型及 reconciliation；不回傳原信、完整卡號或 OAuth。帳單、繳款郵件不寫第二次費用或銀行異動。

既有 `/v1/live`、`/v1/intraday?date=YYYY-MM-DD` 供首頁盤中資產 K 線更新。缺少現金或前日基準時 daily_pnl/total_value 為 null，可切換 stock_value。行情連線正常不代表休市期間有新 K 線；資料缺口保留。


### 負債前端維護與淨資產

已認證的 `/v1/maintenance` 新增 `kind=liability`。GET 回傳目前餘額及 liability_history；POST 僅在記憶體副本預覽，PUT 經版本檢查、自動備份後追加 FIN 事件。穩定 request_id 保護重送，歸屬、幣別及原始識別不可變，未來日期／早於目前基準的餘額拒絕。信用卡快照不產生現金分錄；結清不自動模擬付款。

`report.analytics.finance` 新增 display_total_liabilities、display_net_assets、display_net_basis；使用與首頁總資產一致的快照口徑。僅負債範圍確認且所有已登錄本金可計算時顯示，其他情況為 null。既有正式 total_liabilities/net_assets 及績效完整性判斷維持獨立。負債 items 增加 maintenance_id，僅全帳本已認證入口可據此維護。

### FIN-05 郵件來源管理

`GET /v1/bank-history` 需既有 Bearer 編輯金鑰且範圍為 all。回傳分銀行統計與解析候選，沒有原始正文、寄件地址或 Message-ID。無帳戶核實時餘額為 null。

`POST /v1/bank-history` 沿用同來源 Origin 檢查。`{"action":"scan"}` 啟動可續跑的唯讀掃描；`{"action":"reparse","bank":"esun"}` 重解析保存來源。工作重入回 409。`action=review` 必填 source_id、content_hash、decision（reviewed/excluded）、note；來源版本不符回 409，只保存來源核對歷史，ledger_writes=0。網頁不能直接寫正式流水。

`action=preview` 加上 source_id、content_hash、owner_id、account_id 與選填 masked_account，在正式庫的唯讀連線比對既有流水。回傳 decisions / pending / issues，ledger_writes=0。僅接受銀行存款來源，信用卡候選須循 CARD 核對流程；不可把同尾碼當成已確認完整帳戶。

交割報表提供 `as_of`、`bank_verification_count`，群組提供 `bank_verification_due`。交割日期已過且尚有未核銷額時顯示「交割日已過，銀行入帳待核」，不因日期或目前查詢不再回傳該筆就增加存款或清除應收。`settlement_sync.returned_amount_rows` 是本輪有金額的回傳列數；最近 API 查詢時間與個別金額佐證時間分開呈現。

金融郵件增量同步設定、帳戶對應與三階段核對欄位，見 [BANK-SYNC](BANK-SYNC.md)。所有金融證據操作仍須既有編輯授權，不自動入帳。

### 行情日期與電支顯示範圍

`analytics.unified.price_day` 是持有標的最新已取得的交易日；休市或跨午夜不產生「資料待補」。個別標的落後此日期時放在 `market_notices`（symbol、price_day、reason），且不同交易日的漲跌不混算。真正缺價、缺成本、歸屬或批次待核仍保留原警示。沒有待補項目時首頁隱藏待補按鈕。

私人 `imports/balance-preview.json` 可設 `include_emoney: false`，將 product=emoney 排除銀行明細、快照總額與待核計數；原始 observations 保留不刪除。預設維持既有包含電支行為。銀行存款、候選與點數的既有分類規則不變，缺少銀行餘額仍不補零。此設定只影響快照呈現，不修改正式帳務與績效。

股票列表僅顯示持有股數及已記錄受限股數，不顯示帳本推算的「可用股數」。受限數量不是券商即時可委託量，也不能反推出已借出股數。

私人餘額快照可用 `user_confirmed: true` 表示本人已確認銀行歸屬及金額，需搭配 product=bank、ownership=self 與已知 amount。此狀態不等於已核對完整帳號、時間或對帳單；verified 保持獨立，日期不得改成確認日期。更新沿用 scope_key/source 並增加 revision，取最新版一次計入，不新增存款流水。沒有候選項目時不顯示候選卡片或排除候選的文字。

### 各銀行餘額日期與更新狀態

銀行快照的 `freshness` 提供銀行分組、各筆快照金額／基準日／來源、最近收信時間、最近存款對帳期別、存款／信用卡帳單與通知數，以及尚未更新餘額的原因。`last_successful_sync` 是整個金融信箱最近成功掃描時間，不是餘額更新日；失敗掃描不覆蓋此時間。收到信用卡帳單不代表已收到存款對帳單，解密成功不代表已擷取餘額。

此唯讀摘要來自已保存來源，不觸發 Gmail 查詢或正式帳務寫入。首頁銀行區可展開查看，銀行資料覆蓋頁預設展開；未取得餘額或日期時保留缺值。私人歸屬匯出僅顯示該範圍快照，不讀取或嵌入全信箱統計、原信主旨、Message-ID 或帳號。既有匯入預覽與核對流程不變。

## 帳戶餘額對帳

`GET /v1/account-balances` 提供已涵蓋範圍的確認／推算現金、欠款、淨額與缺基準清單。
`/v1/account-reconciliation` 使用既有編輯金鑰與同源保護，支援讀取、預覽、草稿、批次確認、修訂／撤銷、政策及郵件帳戶對應。
確認需帶預覽 token 與冪等 request_id；每次操作回傳 `formal_ledger_writes: 0`。
完整欄位與儲存／回復說明見 [帳戶對帳](ACCOUNT-RECONCILIATION.md)。

### 銀行快速審核

`GET /v1/bank-review`（all 範圍、編輯金鑰）回傳 `balances`、`settlements`、`token`、`version`。
`PUT /v1/bank-review` 共用同源 Origin、Bearer、JSON 與請求大小限制：

- `action: bank_approve`、`accounts: [{id, actual?}]`：省略 actual 代表本人確認 GET 顯示值；actual 必須為十進位字串，空值不接受。時間使用伺服器現在時間。
- `action: bank_settlement`、`group_key`、`status: received|pending`：確認／撤回人工交割狀態。核銷報表待交割淨額，不建立銀行交易。可加 `balance_update: {account_key, actual}` 同時提交目前實際銀行餘額（十進位字串），以新基準取代舊值。兩者原子提交、同歸屬同幣別檢查，重送不重加；已連動的同版本款項不重複提交。GET 會提供銀行 institution、可選 bank_choices 及保守的 suggested 試算，須本人核實。
- 兩者都須 `token` 與 `request_id`；重送相同內容回傳原結果，來源已變回傳 409。回傳 `formal_ledger_writes: 0`。

核對後重新 GET `/v1/banks`、`/v1/portfolio` 即可取得銀行餘額及總資產。新確認寫入私有覆核庫 schema 2，正式帳本無遷移；讀取、發布報表及部署不會替使用者確認。
