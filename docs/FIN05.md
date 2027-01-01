# 銀行歷史郵件與來源管理

沿用 Gmail read-only 與 FIN 帳務引擎。本模組只保存證據及候選，不修改 Gmail、不開啟銀行連結、不自動過帳，不把歷史通知再加到現有餘額。公開測試全部為合成資料。

## 掃描與重新解析

```sh
/path/to/gmail-venv/bin/python scripts/bank_history.py scan
/path/to/gmail-venv/bin/python scripts/bank_history.py reparse --bank esun
/path/to/gmail-venv/bin/python scripts/bank_history.py status --year 2030
```

使用既有 `~/.config/treasury/gmail` Token；不調整 OAuth scope。建議 Gmail 環境位於 `~/.local/lib/treasury/gmail-venv`，避免第三方套件混入私人帳本目錄。掃描查詢無外層日期或寄件者限制，先查財務主旨及 EML 候選標頭，再讀相關正文。巢狀原信寄件者、主旨、日期與 Message-ID 保存在私有來源索引；手動轉寄來源保留待核，不將內文宣稱的寄件者視為身分驗證。

上限：單信 25 MiB、單附件 10 MiB、解碼總量 40 MiB、150 個 MIME 部件、10 層遞迴、最多 100 頁 Gmail 清單。超限、讀取失敗或截斷明確列示；不繼續猜測。壓縮包只保存，不解壓、不執行。PDF 使用隔離本機子行程，限制 CPU、記憶體、100 頁及文字容量；沒有 pypdf 則標記缺套件。

Gmail 速率限制停止該輪並保留進度，下次從尚未取得的來源接續。沒有完整掃描成功不能宣稱收齊。原始外層收件封數、去重原信份數、解析候選列數不同；轉寄與補寄不應直接按總封數算交易。

## 私人資料與密碼

原信、附件及索引在 `$TREASURY_DATA_DIR/imports/bank-history`（0700/0600），使用 SHA-256 檔名，不採用郵件附件提供的路徑。索引保留原信識別、內容摘要、Gmail ID、parser_version、狀態與核對紀錄。每次以臨時檔案原子替換。備份沿用 NAS 加密備份對 imports 的收集；不存入程式 Git。

PDF 密碼從本機 `~/.config/treasury/gmail/pdf-BANK.password` 讀取，BANK 是銀行代碼；可回退既有 `bank-pdf-password`。檔案 0600，不猜密碼、不從其他憑證推導。密碼經子行程 stdin 傳遞，不放參數、輸出或日誌。可解密只表示附件可讀，不代表欄位版型驗證成功。純連結帳單另列，需本人取得實體檔案。

## 解析器與資料口徑

`adapters/banks` 各銀行獨立模組，提供 detect / parse / validate / normalize / parser_version。新增銀行只登錄 registry，不改核心帳務。台新、台北富邦、玉山、永豐、匯豐、星展、LINE Bank 提供來源辨識；中信、郵政、樂天保留擴充點。實際欄位支援以驗收結果為準，archive_only 不等於已成功解析。

來源狀態為 confirmed / provisional / pending / missing / conflict。歷史日期取實際交易或月結期間；原信寄出月份另列，絕不以轉寄收件月當交易月份。月份有通知不等於完整月結。帳戶餘額只採有日期、幣別及已確認完整帳戶對應的明確觀測，不從殘缺流水倒推。

原信 Message-ID 相同而內容不同保留兩份衝突。附件摘要共用保存。相同銀行、帳戶、交易識別及事件類型才可關聯重複候選，異值保留衝突。同日同額無唯一識別只列可能重疊，不能合併。授權通知不等於正式請款；月結與即時通知不各記一次費用。

正式入帳沿用 `treasury bank preview/stage` 與 `treasury fin approve`。完整帳戶、歸屬、分類與既有交易關聯須明確指定；不要直接把來源索引轉成資產或負債。帳戶互轉、ATM、交割、卡費及貸款本金不能當成一般收入／費用。無足夠資訊先待分類。

## 網頁

「管理 → 資料來源與同步狀態」顯示各銀行收件、原信、已解析、待解析、重複、PDF、純連結、失敗及月份覆蓋。沿用編輯金鑰，支援重新掃描、指定銀行重解析、候選預覽與核對註記。核對註記只確認證據，不代表自動正式入帳。原文、帳號與 Message-ID 不透過此 API 匯出。使用原有深色介面及手機排版。

## 預測基礎

`forecast_inputs.py` 定義未來十二個月預測的版本化輸入，包含薪資、獎金、貸款、質押、卡費、定期定額、保險、稅、股息、生活支出、重大支出與應收。每筆有 owner_id、scenario_id、來源、日期、幣別、金額（可未知）、方向、頻率及可信度。私人 `imports/forecast-inputs.json` 保存版本；目前不產生預測 UI、不把預估利息當實收。

```sh
python3 scripts/forecast_inputs.py --owner OWNER --scenario base --file /private/planning.json
python3 scripts/forecast_inputs.py --owner OWNER --scenario base
```

## 遷移與回復

正式 SQLite schema 維持 6，無 DDL、無正式財務事件寫入。新增的是外部私人證據索引與預測資料檔。部署前使用既有 SQLite backup API 及 NAS 加密備份，核對既有 asset_events / fin_events / fin_entries。

回復程式時停用本輪銀行歷史工作，回復前一版並只重啟 Treasury web；原始證據可保留。來源索引可從備份恢復，或由保留原信重新解析；禁止以舊 SQLite 覆蓋已有新交易的正式帳本。核對記錄與原信一起備份。其他服務及券商權限不改。

測試：`python3 scripts/test_offline.py`。包含原信與轉寄重播、同額不同筆、原信衝突、MIME／Big5／HTML、不可信腳本、限制、解析失敗隔離、授權與核對無帳務寫入。實機接收數與格式驗證報告留在私人交付目錄，不提交 Git。

`docs/deployment/treasury-bank-history.service` / `.timer` 為獨立每日唯讀排程範本；先調整本機安裝路徑，再啟用。網頁的手動掃描不依賴 systemd。此排程與既有股票／信用卡服務分開，不會呼叫正式入帳。
