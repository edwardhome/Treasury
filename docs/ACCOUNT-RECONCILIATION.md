# 帳戶餘額對帳

首頁「已涵蓋帳戶小計」連到 `#account-reconciliation`。使用既有編輯金鑰解鎖。此功能保存人工基準與差額，**不寫入正式帳務、不操作銀行、不發送券商交易**。現有資產與負債報表保留；新小計只呈現已人工確認的現金與欠款範圍，不等於全資產淨值。

## 每月操作

1. 依銀行 App 的帳面餘額填寫各戶實際數字與台灣時間。空白跳過；明填 `0` 才是確定零。可用餘額、未出帳卡款與貸款本金分別建立，不混在帳面存款。舊截圖只提供帳戶候選，不自動建立確認值。
2. 可先暫存，重新整理後再解鎖即可取回。Enter 可前往下一個金額欄位。
3. 選取要確認的帳戶，按「預覽選取帳戶」。檢視每戶差額、調整淨額、待查數量與來源待核。
4. 「確認這批餘額」立即建立新基準。大額差異可先校正並待查，不阻止其他帳戶。小額結案按各戶判斷，不以跨戶正負互抵；小額批次只收錄已平或小額差異，期初與大額不混入。
5. 點開歷史查看前後基準、流水、初始與剩餘差額。修訂重新填值與原因，撤銷也須原因；原版本永久保留。修訂不改 cutoff，要改時間先撤銷再另建時點。
6. 中斷數月可直接確認今天的實際餘額；系統保留跨期差額，不均攤成各月支出。

差額提醒預設 TWD 絕對額：0 已平、至 50 小額、至 500 提醒、至 3,000 建議查帳、更高優先待查。比例、連續同向期數、近三期小額絕對值累計可在頁尾設定，空白停用。比例分母為零時不判比例。提醒不阻擋人工校正。

## 來源與計算

範圍為所有人、帳戶、幣別、餘額種類。第一版僅 TWD。欠款以正數表示。總戶與分戶同群組只計總戶；可用與未出帳額是獨立參考，不與帳面／完整卡債相加。

推算 = 最新有效人工確認值 + `(基準時間, 截止時間]` 的有效異動。使用入帳時間；只有日期時，與任一邊界同日的流水列待核。接收郵件時間不當入帳時間。首筆確認沒有差額，也不產生收入。後補流水重算它所在的歷史區間；後續人工餘額固定不漂移。跨零反向或歧義保留待核。

「對帳調整」只解釋區間差額，與正式收入、支出、投資報酬分開，絕不再加到新餘額。不會自動將調整轉列正式費用；正式分類仍循原帳務覆核流程。避免把同一差額與後來的真實交易重複列支。

正式 FIN 分錄優先；郵件需明確帳戶；有交易識別時跨來源合併，沒有時沿用原信與列識別作暫估。原信、轉寄、日報及月單沿用既有 CARD／銀行去重。不同識別的同額交易保留；同日同額但缺識別、或與正式分錄疑似重疊的候選待核，不能只因金額相同就合併。授權不當已入帳卡債，取消與退款分開。交割只讀既有 FIN 入帳分錄，不能因預定交割日已到就增加銀行現金。銀行同日餘額衝突不覆寫人工基準。

頁尾「銀行郵件對應帳戶」可依銀行與遮罩帳號選一次對應；規則留在私有覆核庫，可供後續同銀行、同產品、同遮罩通知使用。務必確認遮罩不會對應多個帳戶。空遮罩不自動對應；銀行、證券、電支分開。來源失敗保留最近的已確認基準與既存來源，顯示過期狀態；API 失敗時前端保留上次畫面，不補零。

台新無卡提款有獨立證據處理：設定、失敗與過期不扣款，成功須有唯一帳戶、交易參考及有效期間匹配。此版僅完成合成格式驗證，真實配對樣本仍待驗。薪轉與貸款本金／利息缺明細時不推測。信託仍走 CSV，不併入現金對帳。

## 私有儲存與回復

- 正式 `ledger.sqlite3` 維持唯讀，版本不變。
- 首次使用暫存／確認／設定時，才建立 `reviews/reconciliation.sqlite3`（0600），目錄 0700。
- 專用 `migrations/reconciliation_001.sql` 僅給覆核庫使用，禁止對正式帳本執行。
- 表：`reconciliation_accounts` 帳戶範圍、`reconciliation_versions` 不可覆寫確認鏈、`reconciliation_requests` 冪等結果、`reconciliation_draft` 暫存、`reconciliation_policy` 政策、`reconciliation_bindings` 郵件帳戶對應、`reconciliation_meta` 樂觀版本。
- 每次修改既有覆核庫前，用 SQLite backup API 保存一致副本到私人 `backups/reconciliation-*.sqlite3`。正式庫不受影響；請將該覆核庫一併納入個人備份與容量管理。
- 批次以單一 SQLite 交易提交。相同冪等鍵、相同內容重送回傳原結果；改內容拒絕。確認版本包含有效來源內容，預覽後有變動要重新預覽。寫入時持有既有帳務與郵件鎖。

在專案目錄驗證或還原到**新的隔離路徑**：

```sh
PYTHONPATH=src python3 -m treasury.reconciliation_store verify /private/backup.sqlite3
PYTHONPATH=src python3 -m treasury.reconciliation_store copy /private/backup.sqlite3 /private/isolated/reconciliation.sqlite3
```

目的目錄先設 0700；已存在的檔案不覆寫。檢查版本數、帳戶數與 integrity 後，可在隔離資料目錄啟動測試。若要回復正式覆核狀態，先停止 Treasury 網頁、備份目前覆核庫，將驗證好的副本放回 `reviews/reconciliation.sqlite3`，再啟動 Treasury。不要替換正式 `ledger.sqlite3`，不需停止其他服務。回退程式版本可停用新入口，保留覆核庫與版本歷史。

## API

- `GET /v1/account-balances`：依報表歸屬範圍回傳小計與新鮮度；不含憑證或原信。
- `GET /v1/account-reconciliation`：編輯金鑰授權後，取得帳戶、基準、草稿、歷史與覆蓋統計。
- `POST /v1/account-reconciliation`，`action=preview`、`rows`：純預覽，回傳 token、戶數、差額與警示。
- `PUT /v1/account-reconciliation`：`confirm`（rows、token）、`draft`（rows、version）、`account`、`policy`、`bind`。全部寫入動作須有唯一 request_id；設定類須帶 version。
- 確認 row：account_key、cutoff（含時區 ISO）、actual（十進位字串）、action（hold/close）、note；修訂加 revise，撤銷加 revoke=true。實際欄位不接受浮點 JSON 值。
- 修改要求同源 Origin、Bearer 金鑰、JSON，沿用既有請求大小限制。金鑰只留分頁記憶體。

## 驗證

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p test_reconciliation.py -v
PYTHONPATH=src python3 -m unittest discover -s tests
```

合成驗收包含開帳、小額結案、兩段遲到支出、全部正負門檻、空白與真零、日期順序、跨月、修訂撤銷、帳戶隔離、CARD／自有轉帳、同額不同筆、ATM 缺件、版本衝突、重送、隔離回復及正式庫內容不變。真實來源覆蓋需在私人環境實測；公開庫不放個人帳號、實際餘額、原信或私人驗收工單。
