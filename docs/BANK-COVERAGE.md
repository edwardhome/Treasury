# 銀行資料覆蓋與對帳

銀行頁位於「資產與負債 → 銀行資料覆蓋」。各帳戶按歸屬、機構、產品、帳戶 ID、幣別分開。可見交易期別、收件時間、逐筆摘要、分類、配對原因、欄位可得性及對帳差額。通知只能提供部分流水；沒有餘額快照時不顯示推算餘額。中信信託及信用卡分流，簽章、連結、未解密 PDF 不當作流水。

## 本機流程

以已建立的 FIN 銀行帳戶為基礎。沒有完整帳戶對應時仍可預覽，但不能核准；不憑遮罩尾碼猜帳戶。以下路徑及 ID 都是佔位範例。

```sh
python3 treasury bank preview --owner OWNER --account BANK --institution 玉山銀行 --file /private/notice.eml
python3 treasury bank coverage --owner OWNER
python3 treasury bank stage --owner OWNER --account BANK --file /private/preview.json --reviewed
python3 treasury fin approve --batch BATCH_ID --content-hash CONTENT_HASH
```

`preview` 不修改 SQLite，只將預覽與原文存入私人 `imports/bank-preview`，權限 0700/0600。`stage` 在既有 FIN 副本預演，使用版本、24 小時到期時間及內容摘要核准；尚未入帳。核准後才在同一 SQLite 交易中寫入。原文與正規化資料列入 documents 備份清單。命令均沿用帳本鎖。

同封含多個遮罩帳戶時禁止整封套用單一帳戶。先用 `--masked-account 'MASK'` 選定原始遮罩，再以 `--account BANK` 明確指定已確認的正式帳戶；來源列序與原文保持可追溯。遮罩只用於選擇樣本，不當作正式帳戶識別。

人工更正原始內容應保留新來源。已核流水衝突不覆寫；核准後沿用 FIN 沖銷與替代機制，存在下游關聯時先處理依賴。請勿用刪表或直接修改 SQL 的方式調平。

## 郵件唯讀查詢

```sh
/path/to/gmail-venv/bin/python treasury bank poll --owner OWNER --account BANK --sender verified-bank@example.test --forwarder approved-forwarder@example.test
```

寄件者必須由實際樣本核實後設定，範例位址不可直接使用。沿用既有唯讀 OAuth 與 Token 更新，先查目標主旨 metadata，僅下載符合明確寄件者／轉寄者清單的正文。原信驗證使用 Gmail Authentication-Results；轉寄內文仍需人工核對。此命令只產生預覽，不標已讀、不移除信、不新增轉寄規則，也不核准入帳。可反覆執行，以來源 ID 更新預覽。

本版不新增背景排程；現有證券郵件排程與設定不動。專用信箱查詢時間、候選與解析封數會顯示於銀行頁。主信箱線索另驗，封數不是交易筆數。郵件本文範圍有大小、MIME 部件及分頁上限，不自動追連結。

## 正規化 JSON / CSV

JSON envelope 允許 `source_type`（notification/statement/manual）、`institution`、`product`、`period`（YYYY-MM）、`received_at`、`opening`、`closing`、`complete`、`rows`。金額使用字串，不能用浮點數。CSV 是逐筆 rows，不能假設包含完整月結。

逐列欄位：`date`、`direction`（in/out）、`currency`、`amount`、`summary`；可選 `counterparty`、`balance`、`interest`、`fee`、`masked_account`。收件日不作交易日或帳單月份。完整月結需由明細核算期初＋轉入－轉出；有差額即阻擋核准。只有期末餘額的月結可建立月末快照，`details_complete=false`、可用餘額仍為未知。

`--resolutions /private/decisions.json` 可處理逐列待核，以預覽中的 `row_key` 為鍵，每項提供：

- `link_event_id`：人工確認已存在的同戶、同日、同方向、同金額流水。保留來源關聯，不重加現金。
- `distinct_id`：確定是另一筆合法交易，明確要求保留；不以金額強行去重。
- `classification`：unclassified、financing、salary、internal_transfer、card_payment、investment_settlement。
- 本人互轉必填 `transfer_id`；繳卡費必填 `card_id`；交割必填既有股票事件的 `related_event_id`。相同交易不得重複配對。

融資淨入款只記 deposit 與 financing_unallocated，不自行增減負債本金或產生收入，不推估利息差額。已核現況本金與歷史流水分開；早於餘額快照的現金事件不重加現在餘額。繳卡費清償卡帳而不重算消費；本人互轉使用在途分類；明確核准的薪資只認列一次，與既有薪資流水可關聯。

## 儲存與回復

沿用 schema 6，無 DDL 遷移。新增 `fin_events.kind`：`bank_source`（證據）、`bank_observation`（來源列與已核事件關聯）、`bank_cash`（現金與分類對應分錄）。沿用 fin_batches、fin_approvals、fin_evidence、fin_entries、fin_snapshots、documents。來源列不產生第二筆現金。股數、成本、質押及信託表不變。

部署前使用 `treasury backup --name NAME`。本輪只有程式部署及私有預覽，不核准真實交易；可回復前版程式並重新產生報表。若日後已核准新銀行事件，應保留新版讀取能力；需要完整回復時先在隔離資料目錄用既有 restore 流程驗證資料庫與附件，不能覆寫目前帳本。

## 驗證

```sh
python3 scripts/test_offline.py
python3 scripts/demo_bank.py
python3 scripts/verify_fin02_restore.py --source /private/ledger.sqlite3
```

`tests/test_fin03.py` 的 B01–B07 使用全合成資料，覆蓋 MIME 雙格式、轉寄、頁尾誤辨識、亂序重播、同額多筆、跨戶隔離、現況餘額、差額、卡費／薪資／互轉／交割及私人原文歸檔。真實玉山通知版型、已核寄件者、銀行 PDF 與帳戶對應，必須取得實檔另驗；合成測試不能代表已驗真實銀行格式。其他銀行目前提供缺件盤點與通用手動輸入，沒有宣稱自動解析 PDF。

銀行餘額與缺件清單只呈現存款相關來源。只有信用卡郵件的金融機構不會因此建立存款帳戶卡片，也不列為缺少銀行餘額；信用卡郵件、解析與 CARD 帳務照常保留。已有存款快照的銀行仍可顯示同機構信用卡郵件數，兩種產品分開計算。


### 私人帳戶用途標註

`$TREASURY_DATA_DIR/imports/bank-profiles.json`（未設定時為 XDG 資料目錄下的同一路徑）可保存使用者確認的用途，檔案權限 0600、目錄 0700。此檔與帳本、郵件一樣為私人資料，不提交 Git；既有加密備份會一併保存 imports。修改前備份原檔，回復原檔即可撤回標註，不需資料庫遷移。

格式為 `{"version":1,"profiles":[...]}`。每列包含 `owner_id`、`institution`、`usage`；可選 `note`。`usage` 支援 `active`、`card_payment`、`inactive`、`unused`、`card_only`。機構摘要列不帶 `account_key`；若標註既有個別帳戶，使用 `/v1/bank-review` 回傳的 `id` 作為 `account_key`，並可加上 `settlement_broker` 名稱。請使用一致機構名稱，避免同一機構分裂顯示。

銀行頁面顯示用途分組與交割戶標籤。這是用途說明，不會建立新金融帳戶、把「通常為零」當成已確認零元、改寫成本或啟動轉帳配對。餘額仍由既有人工確認／來源核對流程維護。資料依歸屬範圍篩選，隱私模式隱藏用途名冊；郵件來源覆蓋狀態與帳戶使用狀態分開。
