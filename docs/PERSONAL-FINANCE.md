# 個人財務：存款、薪資、信託、負債

此功能以 schema 6 增量擴充現有 SQLite，預設 `init` 仍建立既有 schema 5；須明確執行 `fin upgrade` 才啟用新入帳。開發交付不會自動遷移正式帳本、啟動服務、修改銀行、OAuth 或券商設定。

## 安裝與離線演練

零外部套件、無銀行或券商 SDK 依賴：

```bash
python3 scripts/test_offline.py
python3 scripts/demo_finance.py
```

第二個命令總是建立新的私人臨時目錄，輸出合成報表和 CSV 路徑，不接受正式資料目錄。用瀏覽器開啟輸出的 HTML，進入 `#personal-finance`。所有截圖使用這份合成資料。

以使用者自己建立的隔離帳本操作（請把變數換成實際絕對路徑）：

```bash
python3 treasury init --data-dir "$FIN_DATA"
# 先用既有 record 命令登錄 party 與 instrument。CSV 範例使用 demo-owner/demo-instrument。
python3 treasury record --data-dir "$FIN_DATA" --file "$OWNER_JSON" --dry-run
python3 treasury record --data-dir "$FIN_DATA" --file "$OWNER_JSON" --commit
python3 treasury fin upgrade --data-dir "$FIN_DATA"
python3 treasury fin prepare --data-dir "$FIN_DATA" --file examples/finance.csv
# 檢查 preview 每筆借貸與內容後，填入回傳的精確值：
python3 treasury fin approve --data-dir "$FIN_DATA" --batch BATCH_ID --content-hash HASH
python3 treasury fin summary --data-dir "$FIN_DATA" --owner demo-owner --as-of 2030-01-15
python3 treasury report --data-dir "$FIN_DATA" --owner demo-owner --as-of 2030-01-15
```

`OWNER_JSON` 的最小內容：

```json
[{"entity":"party","party_id":"demo-owner","name":"示範使用者"},{"entity":"instrument","instrument_id":"demo-instrument","name":"示範員工股","asset_class":"listed_stock","currency":"TWD","unit":"股","symbol":"DEMO","liquidatable":true}]
```

公開 `examples/finance.csv` 是合成範本，三欄為 `kind,event_id,payload`；payload 是 JSON。可從本機表單產生相同 JSON 陣列，不需 CSV。日期與金額都明確提供；金額用十進位字串，禁止浮點數。不得將薪資單、完整銀行帳號或實際財務樣本放到原始碼樹。

## 共用入帳契約與 CARD 邊界

共用現有 `accounts`、`parties`、私人路徑與 `FileLock(paths.lock)`；新 `fin_*` 表全在同一個 `ledger.sqlite3`。沒有第二本財務資料庫。既有股票同步依然使用既有流程，FIN 不呼叫券商交易或同步函式。

| 物件 | 功能 |
|---|---|
| fin_accounts | 同一 accounts 的所有人、機構、用途、幣別、權益、帳戶模式；銀行／信託／券商使用不同 ID |
| fin_batches | 預覽內容、雜湊、基準版本、24 小時有效期、狀態；尚未正式入帳 |
| fin_evidence / fin_event_evidence | 證據及多對多關聯；訊息與附件位置、來源參照或檔案雜湊識別重送 |
| fin_events / fin_entries | 核准事實及借貸分錄；借方正、貸方負，同一事件同幣別合計必須為零 |
| fin_approvals | 核准批次及內容雜湊、時間、版本 |
| fin_snapshots | 各所有人／日期的衍生快照，保留每版與前版內容 |
| fin_meta | 全域核准版本；預覽後有人入帳，必須重新預覽 |

CARD 實作尚未併入，使用合成測試替身固定共用介面。保留 migration 006 給本功能；後續 CARD 必須接相同 `prepare/approve`，使用下一個遷移編號，不能再建立另一組存款或信用卡總帳。所有 CLI 寫入排入同一檔案鎖；鎖忙會明確失敗重試，不繞過鎖。

`fin candidates` 可列出批次狀態、雜湊與到期；`fin history --owner OWNER --as-of YYYY-MM-DD` 提供內部事件 ID 與基本金額，供人工 duplicate_of／replaces 對應，不輸出銀行交易識別碼或原始文件。

匯入原檔以內容雜湊存到私人 documents/finance，連同 documents 清單由既有 backup/restore 一起保存，不記入日誌或前端。

`prepare` 在 SQLite 記憶體副本編譯全部候選，成功後只保存候選。`approve` 以 BEGIN IMMEDIATE 驗證內容雜湊、24 小時期限、基準版本，再次編譯，原子提交分錄與核准歷程。中途失敗全部回滾。已提交批次重跑不重記。修改已準備批次或舊核准不能偷偷過帳。

重送分兩層：證據位置／雜湊，以及 `account_id + bank_id`。有銀行唯一識別的相同內容合併證據；同鍵內容衝突停止。缺 ID 時，同帳戶同方向同額且三天內的紀錄要求人工處理：確認另一筆用 `distinct_confirmed:true`；確認同一筆用 `duplicate_of` 指定既有事件。兩者同樣必須預覽核准，不默默刪掉同額交易。

更正用新事件 `replaces: OLD_EVENT_ID`，原事件不刪除，產生反向分錄及新分錄；回補從原／新事件最早日期重建既有衍生快照。已被薪轉配對、付款分攤或批次移轉依賴的來源，禁止直接更正造成斷鏈，須先解除依賴；本版尚未提供連鎖沖銷自動工具。帳戶模式、別名與用途使用 `account_update`，所有人及幣別不能暗改。

## 存款與薪資

- `account` 必填 owner_id、account_id、ownership（self/family/custody/unknown）；account_type 為 bank/trust/broker/card/receivable。銀行模式 transactions/monthly/pocket/disabled。報表只把本人且非停用銀行帳戶計入本人小計。信託與券商不當存款缺漏戶。
- `deposit_snapshot` 是有日期已核觀測，不是收支。帳面餘額取最新已核餘額，加上該日之後的銀行入帳異動。同截止點以「上個錨點＋期間金流」核對新餘額，不自動補差額。
- `available` 可為 null，保留觀測日期，不把帳面餘額冒充銀行可用額。跨幣別分開顯示。`details_complete:false` 保留明細不完整標記。
- `reserve` 以 reserve_id 保存版本，只取最新狀態；paid:true 不預留。availability_deducted:true 表示銀行已扣留，不重扣；null 表示待核，不能宣稱可動用總額完整。
- `bank_in`、`salary_receipt` 先記待辨識入款。`bank_out` 先記待分攤付款。朋友往來不自動列收入或支出。
- `payroll` 輸入 payroll_id、employer、period、bank_date、gross、net、self_contribution、deductions（保險及預扣分開）。核准後借應收薪資、信託在途、各扣項，貸薪資收入；公司提撥不混入實發。
- `salary_match` 明確指定 payroll_id、receipt_id、employer、amount。驗證帳戶、幣別、發薪單位及日期窗，支援多對多分批配對，不能超過實發或入款。只有薪轉時顯示「實領已知、應發待補」。
- 若淨薪先被手動認收入，`net_salary_reclass` 指定原事件，把原淨薪收入沖回待辨識入款，再做標準薪單配對；不重登存款。
- 代墊、借出本金等使用 receivable 科目或 `lend/principal_received`，利息獨立。全帳本內 `transfer_out/in` 同 transfer_id 跨日經在途款，手續費單列。
- `card_charge/card_payment` 共用 `card_id` 及選填 card_bucket（regular/installment/revolving），消費與繳款分開，不認兩次費用。金融卡用 expense。CARD 明細來源仍待後續接入。
- `investment_settlement` 必須連結既有 owner/currency 一致的 trade_event_id，一筆成交只核准一次交割連結，不新增股數或原批次。現有投資績效邊界不改。

## 員工信託

- `trust_contribution` 必須連結已核 payroll_id，總額不得超過本人自提，沖信託在途。
- `trust_entitlement` 依 entitlement_id 記 conditional/unknown/vested。只有 vested 認列一次員工福利；未達條件留備忘，不計入已取得權利成本。
- `trust_statement` 核對期初／期末現金、提撥、股息、買股、費用、轉出，以及期初／期末股數、買進、配股、賣出、轉出。任何差額停止核准。
- `trust_buy` 必須有成交證據、正股數、rights、原取得日及 overlap_checked。保留獨立權益批次；無成交通知不推算股數。funding 可逐項指定提撥／股息事件 ID 和實際使用額，核對合計價金與費用且不得超用，前端可追溯到薪資自提或公司福利；未提供則標來源待核。
- `trust_unlock` 只更動可動用數量，不認第二次福利。`trust_transfer_out/in` 共用 transfer_id，單邊維持在途。轉入需指定已存在的券商 lot，驗證標的、原取得日、歸屬、數量與單位成本一致，連結後信託視角扣除已入庫部分，不新增第二批股票。
- 新建已取得權利的信託批次，可明確指定 `stock_mode:create` 與既有 `instrument_id`。核准時在同一交易內透過既有 model 建立 lot、取得事件、歸屬與 TRUST 狀態；之後沿用既有報價、鎖定、快照及績效完整度規則。解鎖只更新狀態。轉入券商仍沿用同一 lot、成本及原取得日，由相同 transfer_id 成對移倉，不重建成本或認損益。
- 未指定 create 時僅保存證據；適用於既有手動／券商庫存待核對，不能直接併入總資產。既有庫存對應模式指定 existing_lot_id 並驗證原成本／取得日。證據視角與已入投資帳本的批次會標明區別，不能相加。績效資料不完整時仍顯示待補，不憑本功能宣稱完整投資報酬。

## 負債與試算

輸入順序：debt_contract → debt_balance（verified）→ debt_rate → debt_due → debt_payment，或 bank_out → debt_allocate。所有 amount/principal/interest/fees 用明確字串；缺本金或利率不猜。

- 本金從最新已核 snapshot 起算，只扣錨點後已確認本金分攤；收到應繳通知不減本金。付款一對多／多對一均驗證每期各分量上限。補分攤必須在 bank_date 保留原銀行扣款日，不再次扣現金；本金快照已涵蓋的付款不再扣減。
- 合約 method 支援 annuity/equal_principal/interest_only/custom/unknown；basis 支援 monthly/actual365/actual360；捨入 half_up/down/half_even，quantum 為 1 或 0.01。每月固定日以 anchor_day 保留月末／閏日，following 加上明確 holidays 才順延。
- rate 記錄 date、basis_date（effective/observed）、verified；不知道生效日時只從觀測日往後使用，不覆蓋舊利息。未來已公告變更用 known_on 記公告已知日，才會納入該基準日的未來利率路徑。按日利息逐日套已知利率。
- 銀行已知期別優先；自訂表缺期不自行外推。估算末期調整尾差，本金不得負。可能尾款會明列現金需求，不把尾款當每月釋出額。
- 應繳到期而未見付款標待確認；只有 delinquency_evidence 才顯示逾期。零本金仍是待結清，須 final_charges_verified、費息付清與 settlement_evidence 才接受 debt_close。refinance 必須連結舊貸結清與新合約。
- 無期限、未知條件與卡款未排程均使個人整體預計清償日為未定，另列已排程最晚末期。既有未歸屬質押另外警示；不能用某一人的模型宣稱全帳本已清償。
- 預計釋出額從結清次月起，按正常月付計算本年及未來 12 個月；轉貸扣新月付。只作預算比較，不寫收入／存款。

可選情境 JSON，例如：

```json
{"rate_delta":"0.005","prepayment":"5000","prepayment_date":"2030-02-15","prepayment_mode":"reduce","prepayment_fee":"50"}
```

```bash
python3 treasury fin summary --data-dir "$FIN_DATA" --owner demo-owner --as-of 2030-01-15 --scenario "$SCENARIO_JSON"
```

省略 scenario 為基準。prepayment_mode 可用 shorten 或 reduce。月計息下提前款不回沖本期利息，下一期起按新本金；按日模式按指定日減本金。前端另提供固定合成規則（本金 10%、費用零）的對照，畫面明列假設；任意金額／日期以本機試算指定。

## 補丁支援矩陣

| 來源／格式 | 狀態 | 啟用條件 |
|---|---|---|
| 人工 JSON、CSV | 已完成，僅手動 | manual-v1 白名單；預覽／雜湊核准 |
| 中信持股信託 CP950／UTF-8 CSV | 已完成手動解析、批次核准與歷史核對 | [格式、CLI、過帳限制](CTBC-TRUST.md) |
| CARD 共用帳務介面 | 合成替身驗證 | 實際 CARD 分支接入後整合測試 |
| 銀行通知、月結 EML | 尚待樣本，停用 | 去識別樣本、來源驗證與回歸測試 |
| 薪資／信託 PDF、XML | 尚待樣本，停用 | 最小授權樣本、欄位證據、獨立版本補丁 |
| 加密附件 | 尚待樣本，停用 | 本機解密流程；缺密碼留待處理 |
| Gmail 既有玉山證券 | 維持原功能 | 本功能不改 OAuth／讀信排程 |

`detect(envelope, document)` 和 `parse(document, context)` 為無網路、無資料庫的函式，回傳 candidates/evidence/warnings；未列入 PATCHES 或格式不符就拒絕。未實作的格式不偽裝解析成功，不自動點郵件連結。

## 遷移、備份、還原

`fin upgrade` 僅接受 schema 5；已為 6 時無變更。先用 SQLite backup API 保留一致備份，再於副本驗證既有表逐表雜湊、外鍵及 integrity_check，通過才對選定資料庫進行原子 DDL。正式操作仍需另行授權。本交付只在隔離副本驗證。

```bash
python3 treasury fin restore --file "$BACKUP_DB" --destination "$EMPTY_ISOLATED_DB"
```

還原目的檔不得存在；還原後以 SQLite 完整性及舊表雜湊比對。禁止覆蓋現有庫或從網路失效路徑自動建空庫。schema 5 的舊程式不能直接開 schema 6，回退需使用遷移前備份，在隔離目錄驗證後另行切換。

## 驗收範圍

`tests/test_fin01.py` 使用全合成資料涵蓋 F01–F10 的核心帳務契約；既有回歸測試仍需全數通過。實機郵件格式、銀行費息取整、信託條款及 CARD 真實來源未驗證；不得把離線測試宣稱為實帳驗收。信託新建及既有庫存連結均須明確人工選擇，見上方邊界。
