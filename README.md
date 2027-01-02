# Treasury

銀行頁面提供單戶／多戶餘額審核、修改後審核及交割「已入帳」確認；沿用編輯金鑰，保留修改歷史。銀行名稱以本地色系與文字徽章辨識；交割確認可一併填寫銀行實際餘額，原子提交並取代同戶舊快照，不重複加款。操作與回復見 [帳戶對帳](docs/ACCOUNT-RECONCILIATION.md)。

銀行餘額區提供「各銀行餘額日期與更新狀態」：可分辨手動快照基準日、最近收信、存款對帳單期別與尚待解析／核對的原因。收信成功不會把舊餘額標成即時餘額，也不會將信用卡帳單當成存款資料。

個人自架、單機 SQLite 多資產帳本。每位使用者自行安裝並擁有自己的資料目錄；沒有共用伺服器或雲端帳號。支援通用手動登錄、標準 CSV／JSON、歸屬、批次、估值、備份及離線唯讀報表，另提供富邦台股唯讀查詢接入。

**禁止下單、改單、撤單及資金操作。** 報表不持有憑證、不觸發同步，也不能寫入帳本。

## 授權

原始碼採 [PolyForm Noncommercial 1.0.0](LICENSE)，允許條文所列的非商業用途；商業用途須另外向權利人取得授權。這是限制非商用的 source-available 專案，並非無商用限制的開源授權。散布時保留 [NOTICE](NOTICE)；外部券商 SDK 由使用者自行取得，依其各自條款使用，本倉庫不散布 SDK 二進位檔。

## 快速開始

Python 3.8 以上，離線功能不需要安裝第三方套件。

```bash
# 在解壓後的程式目錄執行
python3 treasury doctor --offline
python3 treasury init
python3 treasury record --file examples/synthetic.json --dry-run
# 以下是合成示範；勿匯入正式帳本
python3 treasury record --file examples/synthetic.json --commit
python3 treasury report --owner alice --as-of 2025-12-31
```

更安全的快速預覽：`python3 treasury demo` 永遠建立獨立臨時目錄，不使用正式帳本；輸出報表路徑，可直接離線開啟。

環境變數 `TREASURY_DATA_DIR` 或命令的 `--data-dir` 可以指定**原始碼目錄以外的絕對路徑**。所有命令使用同一路徑解析器；不設定時依 XDG 標準：

| 類型 | 預設目錄 | 內容 |
|---|---|---|
| 資料 | `~/.local/share/treasury` | `ledger.sqlite3`、匯入檔、附件、報表、備份 |
| 設定 | `~/.config/treasury` | 本機設定及憑證位置；設定範例目前僅供人工參考 |
| 狀態 | `~/.local/state/treasury` | 每本帳本的鎖、SDK 私有工作目錄 |

可設定 `XDG_DATA_HOME`、`XDG_CONFIG_HOME`、`XDG_STATE_HOME`。私人目錄須 0700、檔案須 0600。程式檢查符號連結，拒絕將私人資料放入程式樹。一般命令找不到資料庫即停止；**只有 `init` 建立空庫，重跑不覆寫**。更新或移除程式不會刪除外部使用者資料。

## 行情、分鐘 K 與績效

首頁持倉漲跌估算採持有標的行情中最近的交易日期，跨午夜仍保留；不同交易日期的報價不混算。頁面標示交易日，查詢時間以台北時間顯示為 `MM/DD HH:mm:ss`。

新增唯讀接收器、同源資料介面、每日快照、分鐘聚合、TWR 月績效與賣出後三方案比較。執行 `python3 treasury analytics demo` 在隔離臨時目錄預覽新版介面；實帳接入及資料口徑見 [行情與績效](docs/ANALYTICS.md)。schema 3 升級需先備份，再執行 `python3 treasury upgrade`，不刪除持倉或原有手動參考價。

## 瀏覽器前端

`python3 treasury serve --bind 127.0.0.1 --port 50003 --scope all` 提供指定範圍的唯讀報表。沒有報表時呈現空白狀態，不會建立帳本。遠端存取及常駐範本見 [部署文件](docs/DEPLOYMENT.md)。

## 登錄與核定

`record` 接受 JSON 物件／陣列或標準 CSV。先預覽，再以 `--commit` 明確提交；每筆都需穩定 ID，重送不重記，相同 ID 不同內容會保留原資料並標示衝突。更正使用 `correct` 保留沖銷與替代紀錄。

資產、帳戶登記人、出資人和經濟歸屬分開。未分配部分只在 `--scope unassigned` 或明確的 `--scope all` 中顯示；不能從帳戶登記人推論歸屬。`report --owner ID` 在伺服端／本機產生時裁切資料，HTML、CSV、JSON 都只有該範圍。

未上市股權以成本暫列；募資報價只作 scenario。必須同時核實、權利可比較且明確採用，才更新參考值。基金採 NAV；缺匯率、價格或歷史會列待補，不捏造完整累積損益。未建立負債資料時只稱總資產。

詳見 [資料登錄](docs/RECORDS.md)、[唯讀同步](docs/SYNC.md)、[復原與遷移](docs/RECOVERY.md)、[安全與發布](docs/SECURITY.md)、[部署範本](docs/DEPLOYMENT.md)、[驗證範圍](docs/VALIDATION.md)。

## 測試與發行

```bash
python3 scripts/test_offline.py
# 從允許清單建立乾淨發行目錄，輸出必須在原始碼樹外
python3 scripts/build_release.py /absolute/external/Treasury-release
```

測試全部使用自行建立的合成資料，不從私人帳本抽樣。公開倉庫不包含私人交接工單、帳本、輸出、日誌、截圖、憑證或 SDK。非 FIFO 自動成本配對、複雜計息／攤還尚未實作；富邦真實查詢與串流能力需取得授權後驗證；不提供交易或投資建議。

## v0.4 郵件與資產負債

新增玉山郵件唯讀接入、雙層去重、可重解析的郵件證據、持股限制、質押借款、私人債權與定期定額分析。首頁保留原有行情與績效，新增資產負債及 DCA 入口；未確認資料顯示「待確認」，不當成零。

既有 schema 4 執行 `python3 treasury finance upgrade --commit`，會先以 SQLite backup API 備份並在副本驗證。新裝使用 `treasury init` 建立 schema 5。v0.3 schema 3 先走 `treasury upgrade`。操作、欄位、排程與回滾見 [v0.4 使用說明](docs/V04.md)，HTTP 欄位見 [API](docs/API.md)。

Gmail 是選用依賴，不影響無網路、無 SDK 的初始化、手動登錄與報表。郵件輪詢預設只建立待核證據；不會把歷史通知再加到期初持股，不會呼叫券商下單或 Gmail 修改介面。所有真實 `.eml`、OAuth JSON、合約與借款人資料留在私有目錄，禁止加入發行包。

### 前端人工維護與 SQLite 結構

「管理」現在提供郵件候選編輯與資料維護入口，採本機編輯金鑰、儲存前預覽、追加歷史與自動備份。郵件更正不直接入帳；借款、擔保品、利率、債權及已發生收付款可在確認後登錄。自動券商同步仍是唯讀查詢。

- [使用與部署說明](docs/MAINTENANCE.md)
- [SQLite 資料流程、關聯與擴充方式](docs/DATABASE.md)
- [完整資料表／欄位／外鍵](docs/DATABASE-SCHEMA.md)

### 歷史成交與資產時間軸

富邦歷史查詢支援不重疊 30 日區間、斷點續查與去重，保存於私人歷史 SQLite，不重加期初庫存。資產明細新增每月成交圖表、逐筆數量／單價／費稅／總價、成本說明及庫存差異核對。已賣完的標的可從「歷史成交」頁查看。詳見 [歷史回補與成本算法](docs/HISTORY.md)。

個人財務開發版提供離線存款、薪資、信託核對與負債試算；採明確 schema 6 遷移與預覽／雜湊核准，不會自動啟用正式帳本。[操作、格式、驗收邊界及還原說明](docs/PERSONAL-FINANCE.md)。合成示範：`python3 scripts/demo_finance.py`。

員工信託新增原始 CP950／UTF-8 CSV 多檔預覽、去重、歷史匯撥核對與唯讀時間軸，詳見 [CTBC 手動匯入](docs/CTBC-TRUST.md)。預設歷史模式不增加現有持股；本開發版不自動部署或匯入正式帳本。

持倉來源切換、郵件歷史分類與信託獨立行情估值，參閱 [來源與估值說明](docs/source-selection.md)。

FIN 修訂 1.2：支援借新還舊候選／實際收付分離、維持率來源對照、無薪單淨薪核對及私人應收款。僅離線開發交付；[欄位、CSV、CLI 與回復](docs/FIN-REFINANCE.md)。合成示範：`python3 scripts/demo_refinance.py`。

銀行通知、月結與手動流水可先預覽，檢查資料覆蓋、缺月、來源配對及期初期末差額，再使用既有 FIN 核准流程。入口位於「資產與負債 → 銀行資料覆蓋」。參見 [銀行匯入與對帳](docs/BANK-COVERAGE.md)。PDF 尚未有實檔驗證的來源會明確列為缺件，不推測銀行餘額。

銀行餘額快照、富邦交割應收及唯讀郵件驗收見 [維護說明](docs/FIN04.md)。

資產頁分為銀行、股票、信託、美股與其他，可從私人設定新增分類。每日圖支援實際保存的股票市值觀測；歷史損益缺口不補零。設定與部署回滾見 [資產分類與市值觀測](docs/ASSET_CATEGORIES.md)。

左側新增「負債」入口，依信用卡、房貸、信貸、質押、其他查看既有負債，並連到原還款時間軸。信用卡未確認快照獨立列示，不重複加入已核餘額；不同幣別分開呈現，未登錄類別不視為零。

新增 NAS Git 加密備份與隔離還原驗證、每日快照排程、既有行情連線的分鐘保存，以及信用卡郵件去重與核對。部署、復原金鑰及真實樣本驗收限制見 [自動化維護](docs/AUTOMATION.md)。

銀行歷史轉寄信的保存、重解析、加密附件與資料來源管理，見 [FIN-05 維護說明](docs/FIN05.md)。管理頁沿用編輯金鑰；原始證據與解析候選不自動改變既有持股、銀行餘額或負債。

金融郵件五分鐘增量同步、三階段核對與通知版型維護，見 [BANK-SYNC](docs/BANK-SYNC.md)。

帳戶餘額可透過「帳戶對帳」人工月結：確認值優先、差額可留待查，並從新基準繼續推算。使用獨立私有覆核庫，正式帳務不改寫。操作、來源限制、API 與回復方法見 [帳戶對帳說明](docs/ACCOUNT-RECONCILIATION.md)。
