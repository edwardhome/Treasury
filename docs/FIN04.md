# 銀行餘額與交割款

銀行頁 `/#banks` 顯示私人餘額快照預覽、信用卡未出帳觀測及券商交割款。首頁另顯示待交割應收。金額不齊時仍保留總現金與淨資產的缺口，不用零補齊。

## 富邦查詢

只呼叫 `sdk.accounting.query_settlement(account, "3d")`，固定查詢已選定帳戶。日期、幣別、日彙總費稅、正負淨額取自券商；空白日保持空值。每輪沿用既有行情服務，不新增交易權限或改服務設定。交割失敗單獨回報，保留最後佐證。

同一帳戶、成交日及幣別為一組，`analytical_inputs.kind=broker_settlement` 存不可變版本，修訂以 supersedes 串聯。對既有同日逐筆應收只替換計價依據，不再賣股、不將彙總費稅分攤到各成交。歷史成交 ID 只作佐證。期初以前的交割資料以可信期初日開始影響估值，不聲稱能重建更早資產曲線。

銀行實際入帳使用 `settlement_receipt`，包含 scope、account_id（券商）、bank_account_id、bank_event_id、group_key、source_date、due_date、effective_at、amount、currency、verified。先有正式 FIN 銀行流水再建立連結；驗證歸屬、幣別、入帳日、存款分錄及金額。相同銀行流水不可重複配對；支援拆筆、延遲、銀行先到，差額保持待核。連結本身不建立存款、收入、交易或費稅。交割日期不會自動結清。

官方欄位：[Query Settlement](https://www.fbs.com.tw/TradeAPI/docs/trading/library/python/accountManagement/QuerySettlement/)。

## 餘額預覽

私有 `imports/balance-preview.json` 的 observations 保留 observation_id、scope_key、owner_id、account_id、institution、label、date、time（未知為 null）、currency、balance_kind、product、amount、source、revision、verified。product 可為 bank、emoney、candidate、points；點數不計台幣，候選項獨立列情境。aggregate_parents 指出涵蓋它的彙總 scope_key，彙總與子戶不重複相加。

零是有效觀測，未知為 null。身份依帳戶或觀測範圍、幣別、時間、種類、來源及修訂號；原檔保留在私人備份。以新版 revision 修正，禁止用相同版本改值。時間未知不補午夜。歷史利息、流水不再加到快照，同日缺時間先列待核。

快照不自動成為正式現金。確認完整帳戶、本人歸屬及來源時間後，沿用 `fin prepare` / `fin approve` 的雜湊與版本核准；本輪預覽沒有轉入正式帳本。信用卡觀測同樣不直接新增卡債；逐筆覆蓋不明時差額是未知。

## 郵件驗收

`bank poll` 先查主旨與來源 metadata，再下載允許的來源；只 GET、無標記已讀。每日通知與綜合對帳單分流，收件端核原信寄件者／主旨。巢狀 MIME 上限 10 層、100 個部件、5 MiB；純文字／HTML 不重算。原信 Message-ID（雜湊）或內容識別去重，內容衝突保持待核。

`python scripts/audit_bank_mail.py --folder /absolute/private/mail --owner OWNER --expected COUNT` 讀取私有 manifest.json（items: id、received_at）與對應 .eml，只產生預覽及驗收報告。重跑會報 new_previews=0。原始信件保留；相同原信在舊版抽驗與轉寄批次只顯示一次。

PDF 即使宣告 application/octet-stream 仍依檔頭檢查。解密密碼僅讀私有 `$XDG_CONFIG_HOME/treasury/gmail/bank-pdf-password`（0600）；不使用其他憑證猜測。可選 pypdf 未安裝時明確報 unavailable。檔頭、解密、銀行欄位解析分開呈現；解密成功不代表欄位已驗證。未收到新信前，自動轉寄端到端仍待測。

## 遷移、回復與實機限制

SQLite schema 維持 6，沿用 analytical_inputs，不建第二本正式帳。部署前用 `treasury backup` 建一致副本，包含附件清單。新類型需與本版程式一起部署；不可只降版程式後讓舊程式忽略應收。停止 Treasury 寫入後，在隔離目錄還原備份，比對外鍵、事件數、持股、FIN 報表；確認後才切換。若備份後有新流水，先保留完整新庫，逐筆重播，避免回復遺失。

銀行帳戶、快照時點、同日先後、信用卡重疊及 PDF 密碼／欄位仍需實際佐證。報表維持範圍過濾與隱私遮罩；私人工單與驗收數據不納入發行包。

另附 `docs/deployment/treasury-bank-preview.service` / `.timer`，每五分鐘只產生預覽；本次不自動啟用。先在私有 `bank-preview.env` 設 TREASURY_OWNER 與已核實的 TREASURY_BANK_FORWARDER，檔案 0600，再由本機管理服務。此範本不更改 Gmail 轉寄設定、券商服務或交易權限。

### 首頁納入使用者確認的餘額快照

使用者確認後，私有 balance-preview.json 可設 `include_in_overview: true`。首頁顯示銀行／郵局、電支與未計入的 LINE 候選，以及快照基準日；「總資產（含銀行快照）」以已計價持有資產＋待交割應收＋銀行與電支快照計算。點數、候選及交割後存款試算不重複加總。已有正式總額或已追蹤現金時不再疊加快照，避免重複計價。

這是使用者選定的總覽呈現範圍，`display_total_assets` 與正式 `total_assets`、可用現金、損益完整性分開；不把快照改成銀行流水，不回寫績效曲線。資料有缺值、歸屬不符或日期晚於報表時，不產生這個加總。`/v1/portfolio` 與靜態報表共用同一個十進位計算方式。
