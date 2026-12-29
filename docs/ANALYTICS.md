# 本機行情與績效

此模組只讀取券商資料，寫入自己的 SQLite；不提供交易或資金操作。靜態報表完全離線可用。HTTP 入口只讀取已發布的指定範圍，不開啟資料庫或呼叫券商。

## 離線驗證

```sh
python3 scripts/test_offline.py
python3 treasury analytics demo
```

第二個命令一律建立臨時帳本，輸出九檔虛構股票、31 天快照、全交易日分鐘資料、月績效，以及另一個獨立的賣出比較示範。兩個示範帳本不混合加總。回放使用 `analytics replay --file events.json --dry-run`，確認後 `--commit`。JSON 格式：`initial` 為 PortfolioEngine 的持倉、參考價、現金及前收；`events` 為帶時區的 quote/fill/cash/settle/connection/clock；`end` 為回放結束時間。全部回放應在新建臨時帳本執行。

## 接入順序

1. 在原始碼之外建立資料目錄。舊 schema 3 執行 `treasury upgrade`；先用 backup API 留一致副本與附件清單，在候選庫檢查完整性、外鍵、各表筆數及原有持倉／成本／報表，再原子切換。失敗不換庫。schema 4 不重複 upgrade。
2. `analytics import --file inputs.json --dry-run` 檢查交易日曆、現金、估值及完整性聲明；確認後 `--commit`。沒有交易日曆，不猜工作日為交易日。不將到期日當成交割完成。
3. `analytics policy --account ACCOUNT --start YYYY-MM-DD --baseline-confirmed --cost-method fifo --commit` 明確設定切換日和成本配對方法。預設 explicit：未映射賣出保留成交事實並列待核，不自動減持股。此版本的自動賣出入帳需要明確選擇 FIFO；其他成本法應手動核對。可選 `--owner OWNER`，不從登記人推論歸屬。已有政策不得悄悄修改。
4. 實帳授權及憑證齊備後，依 SYNC.md 設置 query-only 權限標記。另需 `MARKET_QUERY_CONFIRMED`，內容 `market-data-only`，模式 0600。這些標記不能替代券商端實際權限檢查。
5. 先人工核對單日成交與庫存，再執行 `analytics receive --account ACCOUNT --credentials-dir /absolute/private/credentials --allow-live --market --commit`。未取得真實查詢授權前勿啟用排程。接收器預先註冊成交回報、登入後回補、10 分鐘輪詢、斷線重連補查，所有來源用同一成交鍵。SDK 不支援回報或跨通路未驗時，應列為待驗，不推論手機成交一定有回報。

查詢鍵：帳戶、日期、股票、買賣、委託號、成交序號。零股與分批分開保留；同鍵異價列待核。報價不能產生成交。未取得費稅或淨收付的成交保留暫估，日損益不得宣稱完整。SDK 輸出及異常文字經邊界處理，不列印登入回應、憑證或完整帳號。

## 輸入與更正

`analytics import` 接受 JSON 陣列，每筆有 `record_id`、`kind`、`effective_at`（含時區），財務資料可指定 `scope`（all 或明確 owner）；市場資料共用。重送穩定 ID 不重複，同 ID 異值拒絕。修正使用新 ID 和 `supersedes`，保留舊版。

| kind | 主要欄位 |
|---|---|
| calendar | is_open、source、exchange |
| coverage | cash_complete、fees_complete、holdings_complete，均需明確布林值 |
| cash | category: opening/deposit/withdrawal/dividend/interest/internal/adjustment；amount 為有正負號的十進位字串；currency |
| settlement | amount（應收正、應付負）、fees_known、可選 settled_at；due_date 不是結清證據 |
| market_daily | symbol、day、open/high/low/close/change、adjusted:false、source；參考價 close-change，不用開盤價 |
| benchmark_daily | benchmark: TAIEX_PRICE/TAIEX_TR/0050_TR、basis: price/total_return、value、source、currency |
| corporate_action | symbol、action: split/dividend、ratio 或 per_share、paid_at |
| flow_valuation | before、after、flow、cash_id；after-before 必須等於 flow |
| performance_endpoint | value、quality、official_close |

金額、數量、比例用 Decimal。行情參考價、成交與估值保留來源。API 新報價不刪除先前的手動參考價。缺匯率不把原幣硬加到台幣；未上市情境報價不計入實際總額。

## 日結、分鐘與月績效

`analytics snapshot --as-of YYYY-MM-DD --scope all` 產生當日快照；已有不同輸入需 `--reason`。`analytics backfill --start ... --end ... --scope all` 依當日事件與行情重建，標為推算；不能覆蓋已核實快照。`analytics close --as-of ...` 使用本機資料完成日結與報表。分析輸入更正會依來源版本重建受影響的既有快照；手動事件更正後可執行 `analytics rebuild`。在重建之前，月績效和新版報表會將失效資料標待補，不沿用舊值。重新 `report` 發布更新後的頁面。接收器在 18:30 台北時間日結、18:40 結束；非交易日不登入。18:30 備援日結工作與接收器用同一鎖，拿不到鎖就停止，不開第二個寫入程序。

總資產＝持股＋其他資產＋現金＋應收−應付。當日損益＝總資產−前日快照−當日外部淨入金。缺現金、費稅或行情則標待補／暫估；入金不是獲利，交割不重複產生損益。現金標的與獨立現金日記帳重疊時停止宣稱完整總額。

分鐘棒由接收器每筆有效組合估值聚合，不用個股最高價相加，也不靠瀏覽器計時。分鐘左閉右開，13:30 收盤撮合歸 13:29。連線正常無新事件可延用；斷線留缺口；兩分鐘緩衝內遲到事件重播並版本化，緩衝外標 incomplete，不捏造過去高低。重啟遺失尚未收棒事件時列 restart_incomplete。非一般交易時段獨立保存，不混入一般盤圖。只保存分鐘聚合，原始 ticks 留在有限記憶體緩衝。

月績效以金流時點前後估值做 TWR 分段鏈結，採相同日期與幣別的基準。缺含息序列不以價格指數替代。未結束月份以共同截止日列 MTD；部分月份不算勝率。平手算入分母。最大回撤目前明確以已知月末端點計算，並非完整日內最大回撤；XIRR 缺完整投資人金流時顯示待補。

上市櫃與排除 0050 是獨立範圍。需要明確歸屬的現金、跨界金流及估值端點，使用 `portfolio_range: listed` 或 `exclude_0050` 的 cash/flow_valuation/performance_endpoint 匯入；不會以刪掉股票列的方式偽造子組合績效。`all` 預設使用日快照。子範圍資料不會重複加入整本現金。

## 賣出後追蹤

`analytics compare --file case.json --dry-run`，確認後 `--commit`。案例連結已知費稅的實際賣出 `event_id` 與配置 `quantity`，不得超配。每筆指定 `available_at` 和實際 destinations（paid、paid_at、可選經核定 reference）。未分配去向列待核；不把全部賣款自動推論為現金。基準指定 benchmark、buy_fee_rate、minimum_buy_fee，含零費率也需明確輸入。

續抱只算已賣出數量；拆股和股息按日期處理，股息由應收轉現金只算一次。0050 使用可動用後第一個可成交日收盤、整數單位、買費與餘款；預定日缺價格則列缺口，不偷偷換日。改規則需 revision_reason，停止／封存需 end。三方案與差額只寫比較表，絕不修改實際持倉或總資產。

## 唯讀契約

既有私有入口提供：`GET /v1/live`、`GET /v1/stream`（SSE，最多每秒一筆）、`GET /v1/intraday?date=YYYY-MM-DD`、`GET /v1/performance/monthly`。scope 由啟動命令指定，客戶端不能改範圍、指定上游或觸發同步。JSON 金額為十進位字串；缺值 null 加原因。SSE 連線會定期結束讓客戶端重連；客戶端先讀最新快照，拒絕倒退版本。`live_api` 只在 HTTP 使用；file:// 不發請求。

讀取檔以 0600 原子替換，禁止共用快取、跨範圍符號連結、任意路徑與非讀取方法。Web 不是公開多人服務：必須放在原本受控、只允許本人訪問的私有入口；不自行開公網端口。

## SDK 依據與待驗

對接官方 [成交回報](https://www.fbs.com.tw/TradeAPI/docs/trading/guide/report_example/)、[行情訂閱](https://www.fbs.com.tw/TradeAPI/docs/market-data/websocket-api/getting-started/)、[trades 格式](https://www.fbs.com.tw/TradeAPI/docs/market-data/websocket-api/market-data-channels/trades/)、[日 K](https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/historical/candles/) 與 [金鑰權限](https://www.fbs.com.tw/TradeAPI/docs/trading/api-key-apply/)。離線 mock 不等於實帳成功。真實權限、憑證登入、手機／API 跨通路成交、限流、長時連線及券商費稅資料仍須獨立驗收。

## 全部帳戶行情與成交更新

`python3 scripts/query_portfolio.py --credentials-dir /absolute/private/credentials --allow-live --watch`

首頁與資產頁使用 `/v1/portfolio` 的同一份計算結果：股數、成本、帳戶來自事件帳本；富邦行情套用到所有帳戶的台股，包括富邦庫存沒有、由其他券商或手動登錄的股票。基金、未上市及其他資產保留原有估值方式。富邦庫存放在管理頁供核對，不另加進首頁總額。

行情只採實際 lastTrade 或 closePrice/closeTime，不使用包含試撮的 lastPrice。所有金額以 Decimal 計算；API 行情不改寫原手動參考價，缺行情時保留原估值並標待補。每檔明細保留行情時間與估值來源。其他券商仍可經既有 CLI／CSV 登錄，下一輪即納入共同組合。

`--account ACCOUNT` 可在帳戶與期初已核定後啟用富邦成交更新，重用既有成交鍵與事件入帳模組，最近七日重查。只更新該富邦帳戶；其他帳戶股數不變。切換日前成交不再次入帳，避免重複計算期初。FIFO 必須以 account policy 明確設定；費稅、成本或批次不完整時保留待核。庫存差異不會自動偽造成買賣。行情更新與成交查詢狀態分開，成交查詢被拒絕時不宣稱同步成功。

期初對應屬本機帳本作業，須先備份並在副本驗證；改分類保留沖銷與替代事件。券商均價乘股數只作參考成本，不推論原始取得日期、完整歷史費稅或經濟歸屬。跨券商合計持股須先確認是否已含券商庫存。

當前缺可信前日快照、現金、費稅或交易覆蓋時，首頁顯示「當日持倉漲跌（估算）」：目前上市櫃股數乘當日價差。這不是完整投資損益，也不是已實現收益；完整資料具備後才顯示核算的當日投資損益。首頁總額與下方持股來自同一份資料，不將兩種數據另行相加。

服務在週一至週五 09:00–13:40 約每分鐘查詢，其餘時段約每 15 分鐘查詢；這是輪詢時段設定，不是交易日曆，非交易日仍顯示實際最後成交時間。瀏覽器每 30 秒讀本機結果，不呼叫券商、不寫帳；file:// 不發請求。`/v1/portfolio` 與券商核對 `/v1/broker` 只供 all 範圍，其他歸屬範圍拒絕存取。帳本 CSV／JSON 匯出保留原登錄估值，與 HTTP 即時估值有明確標示。

部署範本：`docs/deployment/treasury-quotes.service`，依實際位置與帳戶調整。啟用成交更新時，查詢程序需寫入私人資料目錄，但 Web 仍只讀發布檔、不接觸憑證或資料庫。只讀模式不傳入 `--account`。沒有管理員權限時可由使用者 crontab 每分鐘執行同一命令加 `--scheduled`（不加 `--watch`）；不要與常駐服務同時啟用。程序鎖防止重疊。

需獨立實機驗證：成交查詢權限、跨通路成交、盤中持續更新、重連與跨日。不得為取得成交資料執行交易或資金操作。
