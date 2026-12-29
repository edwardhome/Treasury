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
