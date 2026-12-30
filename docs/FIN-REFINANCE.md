# 換約、淨薪與私人應收款（FIN 修訂 1.2）

本交付為離線開發版，使用原有 SQLite、核准流程和報表。沒有啟用新銀行解析器、下載器、正式資料匯入或服務部署。來源只有人工輸入和既有已驗證介面；私人工作單及附錄不包含在發行包內。

## 可用功能

- 同一融資關係管理各期貸款、核准、換約用途與實際清償。核准與取消候選都沒有分錄。
- 最後已核本金與核准金額情境分列，不相加；合約到期不推定結清。
- 實際直抵、銀行分筆收付、部分清償、現金補足、已提列利息及來源更正。
- 既有擔保品限制僅引用，換約不新增持股或自動解押；券商維持率快照和行情試算分列。
- 到期全還／續借情境不寫帳；缺新到期、費息或門檻維持待確認。換約不產生月付釋出。
- 無薪單時可確認實際淨薪；同月多筆依銀行識別去重，不反推應發或重扣信託自提。
- 私人應收款使用匿名代稱；候選與已證實借出分開，本金回收不當收入，僅關聯借款用途、不抵銷負債。

## 事件欄位與預覽

沿用 `manual-v1` CSV 三欄 `kind,event_id,payload`，payload 為 JSON；金額必須是精確十進位字串。全部事件都有 `owner_id,date,currency`；實際收付的 date/bank_date 必須相同，來源分類另由來源文件保存。

| kind | 必要內容／行為 |
|---|---|
| financing_group | relationship_id、label、選填 collateral_id；後者是既有限制的本機參照，絕不建立新限制 |
| debt_contract | 原介面新增選填 relationship_id；每期貸款獨立 debt_id，條件未知用 method=unknown |
| loan_approval | relationship_id、debt_id、approval_id、approved_principal；可補 maturity、source_reference，只有候選 |
| refinance_intent | relationship_id、refinance_id、debt_id、new_debt_id、purpose_confirmed=true；選填 next_action_date，非正式應繳 |
| approval_cancel | relationship_id、approval_event_id；不沖銷任何實際撥款／付款 |
| debt_balance / debt_rate | 沿用本金錨點及利率歷程。利率公告已知日用 known_on；實際生效不明用 observed，禁止倒填歷史 |
| debt_interest_accrual | relationship_id、debt_id、accrual_id、amount、verified=true、source_reference |
| refinance_settlement | relationship_id、intent_id、settlement_id、old_principal_paid、new_principal、interest、fees、accrued_interest、net_cash、mode、verified=true、source_reference |
| maintenance_observation | relationship_id、ratio_percent、observed_at、source_reference；保留券商原始觀測，不被試算覆寫 |
| collateral_observation | relationship_id、collateral_id、quantity、source_reference；price 與 price_at 成對，threshold_percent 可缺 |
| net_salary_confirm | receipt_id、amount、verified=true、source_reference；引用有 bank_id 的 bank_in/salary_receipt，同銀行入帳日，僅重分類 |
| claim_candidate | claim_id、counterparty_alias，選填 proposed_amount、rate、impairment（0–1）、maturity、funding_relationship；無分錄 |
| claim_advance | candidate_id、transaction_id、principal、fees、account_id、verified=true、source_reference；實際借出 |
| claim_receipt | candidate_id、transaction_id、principal、interest、fees、account_id、verified=true、source_reference；不能超收本金 |
| finance_notice | notice_id、document_type、source_reference；type 為 link/daily_digest/statement/payment_notice/reminder。provisional_amount 僅候選；canonical_event_ids 可連到人工核准交易，不下載連結、不過帳 |

實際直抵用 `mode=direct`、`account_id`、`cash_evidence`。核對等式：

```
net_cash = new_principal - old_principal_paid - interest - fees
```

例如新貸 105,000、清舊本金 100,000、利息 1,400、費用 100，淨入 3,500。新貸不足時 net_cash 為負數，必須有額外扣款證據。已提列利息先沖 `interest_payable:<debt_id>`，剩下部分才是本次新增利息費用。

銀行分筆收付用 `mode=bank_flows` 和 `bank_flow_ids`，引用同銀行日期且未被分攤的 bank_in/bank_out。入款須等於新貸，出款須等於已清本金與費息；只清待分類／待分攤科目，不再生成淨現金。金額或日期無法核對先保留原流水，不強行配平。跨日實際收付目前先待分攤，不自行合成單日換約。

若有已登錄 `debt_due`，用 settlement.allocations 指定 `due_id,principal,interest,fees`。尾息、費用或未分攤應繳未清時，不能標結清。`debt_close` 仍需本金、應付費息清零及結清證據。更正會保留沖銷與替代；造成已結清貸款重新有餘額的更正會整批拒絕，須先處理相關結清證據。

同一換約 intent 只接受一筆實際 settlement；分次動用保留各筆 debt_draw／debt_payment，另建不同的換約事件，不共用識別碼。只取得當前已核餘額時先登 debt_balance；後補錨點日期以前的歷史不再加進目前本金。錨點視為該日結束餘額，當日內先後無法判斷時先核對來源。

淨薪先確認後，若日後取得薪單再做 payroll/salary_match，會將已認淨薪部分轉為薪單口徑，存款只入一次。詳細 HR 解析及排程本期未啟用。沒有薪單的信託來源仍待核，不從銀行淨薪再扣一次。

私人借還若 bank_in/out 已登錄，可用 `bank_flow_id` 引用、清暫記科目；不再次變動存款。未能拆分本金與利息的入款維持 bank_in 待分類，不減少債權。保守估值只有提供減損比例時才計算，缺值不是零。私人應收款在個人財務頁獨立呈現，本版本不將其再次加進既有投資資產總覽。

## 實際 CLI 用法

產生新合成帳本與報表（每次都是新的私人臨時目錄）：

```bash
python3 scripts/demo_refinance.py
```

最小 CSV 範本：`examples/refinance.csv`。先在隔離帳本建立 demo-owner；所有數值為合成，不能直接當正式帳務。

```bash
python3 treasury fin upgrade --data-dir "$FIN_DATA"
python3 treasury fin prepare --data-dir "$FIN_DATA" --file examples/refinance.csv
# 核對 preview 後使用回傳的 batch_id / content_hash：
python3 treasury fin approve --data-dir "$FIN_DATA" --batch BATCH_ID --content-hash HASH
python3 treasury fin summary --data-dir "$FIN_DATA" --owner demo-owner --as-of 2030-01-15
python3 treasury fin history --data-dir "$FIN_DATA" --owner demo-owner --as-of 2030-01-15
python3 treasury report --data-dir "$FIN_DATA" --owner demo-owner --as-of 2030-01-15
```

從空庫開始與 party 建立方法見 [個人財務](PERSONAL-FINANCE.md)。本次維護入口為 CLI/CSV；網頁為唯讀，沒有直接提交收付款的功能。

## SQLite 與回復

不新增資料表或第二本資料庫，延用 schema 6 的 fin_events.payload 與 fin_entries。候選事件雖可核准保存證據，但分錄為空；這不同於「核准實際過帳」。貸方負、借方正，每事件同幣別分錄合計為零。報表按 owner 過濾，不輸出銀行交易識別、來源原文及完整帳號。

- schema 5 → 6：原 `fin upgrade` 先 SQLite backup，再在副本驗證既有表、外鍵和完整性；已為 schema 6 不重跑 DDL。
- 新增事件種類屬程式能力升級。開始正式匯入前應保存升級前的一致備份；舊程式不理解新事件，不可只回退程式而保留新分錄。
- 回復必須先在隔離目的檔驗證，不覆寫正在使用的帳本；正式切換不在本次授權範圍。
- 原始附件仍由既有完整備份清單保存；下列演練只檢驗 SQLite 與報表一致，不代替附件備份。

```bash
python3 scripts/verify_fin02_restore.py --source "$FIN_DATA/ledger.sqlite3"
python3 treasury fin restore --file "$BEFORE_BACKUP" --destination "$EMPTY_ISOLATED_DB"
```

演練以唯讀方式開來源，用 SQLite backup API 製作臨時副本，驗證遷移、外鍵、integrity_check、逐表雜湊、還原後報表一致，結束移除臨時副本。此命令不對來源資料庫寫入。

## 補丁支援與缺件

| 來源 | 狀態 | 尚缺／限制 |
|---|---|---|
| 手動換約、淨薪、私人借還 CSV/JSON | 已完成，僅手動 | 正式收付、餘額、利息與到期證據由本人提供 |
| 中信信託原 CSV | 保留既有手動解析 | 專戶期初、餘額及權益條款仍按原流程核對 |
| 銀行連結信／彙整通知／卡片月結 | 共用帳務契約離線通過 | finance_notice 僅人工候選；真實 EML/PDF 解析尚待去識別樣本及 CARD 整合 |
| 銀行／薪資 PDF、XML、加密附件 | 尚待樣本，未啟用 | 不猜版型，不自動跟隨連結 |
| HR 薪資單及公司內網 | 本期延後 | 淨薪先由銀行收款核對 |
| 富邦、Gmail 玉山證券 | 原服務保持不動 | 本輪未重新登入或查詢實帳 |

合成驗收與實機驗證結果見 [FIN-02 驗收](FIN02-ACCEPTANCE.md)。
