# 備份、還原、遷移

備份使用 SQLite backup API，不複製開啟中的主檔或 WAL。每個備份目錄包含 ledger.sqlite3、私有附件與 manifest.json，記錄資料庫／附件摘要、表格筆數和同一基準日的投影。設定、密鑰與 SDK 日誌不進備份。

```bash
python3 treasury backup --name before-update
python3 treasury restore --bundle /private/data/backups/before-update --data-dir /absolute/new-restored-data
```

還原拒絕已有資料庫的目錄。先在隔離候選檔驗證 integrity_check、外鍵、各表筆數、附件與報表數字，再切換成 ledger.sqlite3。路徑逸出、摘要錯誤或投影不一致都停止。保留至少一份獨立可恢復副本；遠端只可接收本機加密後的副本，自動加密傳輸與 NAS Git 復原演練見 [自動化維護](AUTOMATION.md)。

v0.2 遷移：

```bash
python3 treasury migrate --legacy-db /private/legacy/ledger.sqlite --data-dir /absolute/new-data
```

或明確對既有外部 ledger.sqlite3 的 schema 2 做原地升級。遷移先建立一致備份，於副本套用 migrations/003_multi_asset.sql，再比較原表筆數及已知帳戶／代號股數與成本；成功才以原子切換發布，失敗保留原庫。

舊版沒有可靠批次原始取得日或經濟歸屬，不猜測：保留所有舊成交／事件表，建立「遷移日待核期初」，取得日留空，經濟歸屬全為未確認。無法確認的股數只保留異常清單。需要使用者核實原始資料與歸屬，才可作完整損益解讀。此為標示清楚的期初，不是假造歷史交易。

程式與私人資料分離；升級或刪除程式不會刪除帳本。schema 3 不得交給舊程式直接寫入。回退時將原版備份還原到另一個私人目錄，不做破壞式降版。
