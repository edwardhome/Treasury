# 富邦台股唯讀同步

外部 SDK 是選裝項目，缺少時 init、record、report、backup 均可離線使用。使用者自行從官方來源安裝 `requirements-sdk.txt`；本專案不附 SDK。基本同步介面只允許 apikey_login、filled_history、inventories、logout。獨立持倉與行情查詢面板另使用未實現餘額和行情查詢，見 ANALYTICS.md。

憑證以本機安全檔案提供，目錄 0700、檔案 0600、同一執行使用者持有：FB_ID、FB_KEY、FB_CERT（內含證書絕對路徑）、FB_PASS、FB_ACCOUNT、FB_BRANCH、IDENTITY_SALT，以及 QUERY_ONLY_CONFIRMED。最後一個必須為 `accounting-and-history-only`，只能在人工確認必要查詢權限能與交易權限隔離後填入。請參照 adapters/fubon.py 的明確格式；不要貼到 shell 命令列、Git 或日誌。

先建立 broker=fubon 的帳戶別名。登入必須精確且唯一匹配分公司與帳號，回應列也檢查歸屬。實帳 dry-run 仍可能登入與查詢，但不寫入帳本；憑證缺失快速失敗，沒有互動式密碼提示。

```bash
python3 treasury sync --account account-alias --credentials-dir /absolute/private/credentials --allow-live --start 2025-12-01 --end 2025-12-01 --dry-run
# 單日逐筆核對成功並確認權限後，使用者才決定提交與擴大日期範圍
python3 treasury sync --account account-alias --credentials-dir /absolute/private/credentials --allow-live --start 2025-12-01 --end 2025-12-30 --commit
python3 treasury reconcile --account account-alias
```

保留原有 30 日視窗、最近 7 日重查、缺口補跑、有限重試、跨戶去重、衝突保留、可信快照、程序鎖及失敗記錄。空回應不代表歷史已完整。回補歷史不建立過去庫存。股數使用 today_qty；非零 odd 欄位未核實口徑時阻擋，只有人工核實頂層已含零股後，才能設定 INVENTORY_QTY_MODE=`top-level-includes-odd`。

查詢成交保存在 fills，報表另列「台股成交查詢紀錄」與「券商庫存核對」。不會猜測原始成本批次或經濟歸屬。建立／核實批次後，用 `link-fill` 將實際成交連入通用事件；同一來源只連一次。券商快照僅供核對，不能和資產再加總。這個明確配對步驟保留未知歷史，避免錯誤 FIFO 或從帳號猜歸屬。

```bash
python3 treasury link-fill --fill-id 1 --lot verified-lot --owner owner-id --dry-run
python3 treasury link-fill --fill-id 1 --lot verified-lot --owner owner-id --commit
```

實帳授權、單日／30 日人工核對、歷史深度與 SDK 原生日誌內容須在使用者本機另外驗證。SDK 可能在工作目錄生成日誌，程式將工作目錄設在私有 XDG state；隔離權限不等於已證明日誌內容不含個資。
