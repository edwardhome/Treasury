# 資產分類與市值觀測

資產頁預設銀行、股票、信託、美股、其他。銀行呈現私人餘額快照及基準日；信託沿用獨立估值，不加入首頁總額。美股依 instrument.market 判斷（例如 NASDAQ、NYSE），不以美元幣別猜測市場。缺價格或匯率時保留缺值。

## 新增或調整分類

本機 `$XDG_CONFIG_HOME/treasury/asset-categories.json`（預設 `~/.config/treasury/asset-categories.json`）可設定顯示名稱、排列順序及標的歸類。目錄 0700、檔案 0600，勿提交至 Git。設定不存在時使用預設五類；修改後網頁重新整理即可。靜態匯出需重新產生報表。

```json
{
  "categories": [
    {"id":"bank","label":"銀行","view":"bank"},
    {"id":"stocks","label":"股票","view":"holdings"},
    {"id":"trust","label":"信託","view":"trust"},
    {"id":"us","label":"美股","view":"holdings"},
    {"id":"other","label":"其他","view":"holdings"},
    {"id":"property","label":"不動產","view":"holdings"}
  ],
  "instrument_overrides": {"synthetic-property-id":"property"}
}
```

新增分類最多至 20 類，ID 使用小寫英文、數字與連字號，新增類別的 view 固定為 holdings。保留五個預設 ID 與 view，可改顯示名稱或順序。instrument_overrides 使用帳本的內部 instrument_id，不是股票代號。分類只影響呈現，不更動交易、股數、成本、歸屬或總額，也不能把一般持股移入銀行／信託資料視圖。空類別顯示尚未登錄，未知估值不補零。此版以設定檔維護分類。

## 每日圖為何可能空白

當日投資損益需要可比較的期初與期末資產及期間金流。只有持股和即時價格並不能補出歷史損益。缺少現金、歷史持股、費稅或快照覆蓋時，保留缺口。

每日頁增加「股票市值（觀測）」。既有唯讀行情工作成功查詢後，在 SQLite analytical_inputs 保存 kind=portfolio_observation；每範圍每分鐘至多一筆，每日展示最新觀測。時間以實際保存時間為準，另保留行情交易日。沿用行情工作的原查詢頻率，不新增券商呼叫或調整服務設定。

觀測不產生持股、現金或損益事件，不替代正式收盤快照；市值增加可能來自買入，不能解讀為投資獲利。`observed_daily` 的 daily_pnl、total_value 固定為 null。缺價格保留未計價數，全部缺價格時市值為 null。不同歸屬範圍資料分離。資料庫鎖忙時保留既有歷史並延後保存，不中斷行情顯示。

## 部署與回滾

使用既有 `treasury backup --name ...` 留下一致 SQLite 與附件備份，再更新程式、產生報表並重啟 Treasury 網頁與行情工作。無 schema 遷移，沿用既有 analytical_inputs。回滾程式及重新產生報表即可停用新呈現；已存觀測不影響帳本持倉。若還原整本資料庫，必須先隔離演練並確認不會丟失部署後其他正常新增資料。正式每日收盤排程與歷史完整性需另行驗證，不能因觀測已保存就宣稱每日績效完整。
