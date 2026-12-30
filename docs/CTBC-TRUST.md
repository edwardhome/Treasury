# 員工持股信託 CSV：手動下載、批次核對

使用 `ctbc.employee_trust.csv.v1`，全程離線。CSV、預覽輸出與核准批次都是私人資料，應放帳本外部私有目錄；不放原始碼或公開工單。本功能不登入銀行，不讀取會話，不操作券商。報表維持唯讀。

## 格式與成本

直接讀原始 CP950，亦接受 UTF-8 BOM／UTF-8，嚴格解碼。依章節與雙列表頭辨識，保留行號、區間起訖、提存別、來源單價精度、年度及原金額。合計和領回合計續列只供核對。錯表頭、缺列、額外欄位、錯序、壞字或小計不合會阻止整批提交。無檔尾 TWD 說明且無幣別欄時不猜幣別。

購股以來源「購股金額」作成本；單價乘股數只是差異檢查。區間報表不能當成逐日成交。若建立新批次，原取得日保留空值，另存區間；入帳迄日只表示本批資料生效日。全零收入費用列僅留證據。完整帳號不進事件或網頁，只保留私有對照鍵，原檔在私人附件封存。

## CLI

先按 [個人財務說明](PERSONAL-FINANCE.md) 在隔離帳本建立 owner 與 trust account、明確執行 `fin upgrade`。以下變數均應指向原始碼外的絕對路徑。初始化不能覆寫既有帳本。

```bash
# 只讀預覽，多個檔案可以任意排序。未給查詢範圍就只報首末交易日。
python3 treasury fin ctbc-preview --data-dir "$FIN_DATA" \
  --owner demo-owner --account demo-trust --mode history \
  --files "$PRIVATE_IMPORT/quarter-one.csv" "$PRIVATE_IMPORT/quarter-two.csv"

# 建立待核批次與封存證據，尚未正式入帳。
python3 treasury fin ctbc-prepare --data-dir "$FIN_DATA" \
  --owner demo-owner --account demo-trust --mode history \
  --files "$PRIVATE_IMPORT/quarter-one.csv" "$PRIVATE_IMPORT/quarter-two.csv"

# 人工確認預覽後，使用結果中 approval 的值。
python3 treasury fin approve --data-dir "$FIN_DATA" \
  --batch "$BATCH_ID" --content-hash "$CONTENT_HASH"
```

單檔可提供 `--query-start 2030-01-01 --query-end 2030-03-31`。每段不超過三個月。多檔不同區間用 `--envelopes "$PRIVATE_ENVELOPES"` 取代 `--files`，JSON 陣列每筆含 `path`（絕對檔案路徑）、`source_id`、`query_start`、`query_end`、`acquired_at`（取得時間，可空）。沒有查詢範圍不可由檔名推定。空白日不等於缺交易，只有明確核准覆蓋區間才視為完整。

`--mapping "$PRIVATE_MAPPING"` 可選設定：

| 欄位 | 用途 |
|---|---|
| cadence | monthly 或 quarterly；不觸發背景下載 |
| coverage_confirmed | 是否人工核實所填查詢區間完整 |
| opening | 按幣別記 date、cash、quantity、verified、history_complete；日期為已包含當日異動的期末錨點 |
| fee_source | trust_cash 或 external；缺漏保留待核，不憑負領回額猜來源 |
| company_rights | vested、conditional 或 unknown |
| symbols | 來源標的名稱對應既有 instrument_id 與 symbol |
| payroll_links | 按月份指定 payroll_id 與 amount，可多筆、跨月薪單，合計須等於本人自提 |
| overlap_checked | 已人工核對本批與期初庫存沒有重疊 |
| transfer_links | 以預覽 destination_key 對應既有 incoming_event_id、account_id、symbol |

## 兩種用途與限制

- `history` 為預設：核准後保存來源觀測與證據，不另加股票、現金或收益。適用已有券商／手動庫存的歷史補充。
- `after_cutover --cutover YYYY-MM-DD`：截點以前只留歷史，其後才編譯新提撥／購股。必須有已核期初、薪扣連結、標的對照、公司權益與重疊核對。跨截點的成交區間待核。已用歷史模式收錄的資料不能再改模式加一次股票，需另做帳本對帳。
- 領回可用日期、目標帳戶、標的及數量，將公自提兩筆連結同一筆**既有**券商入庫；只補關聯，不新增庫存。未匹配保留在途，轉出成本沒有批次依據時仍待核。混合賣出與領回的費用不猜分攤。
- 本版自動過帳只涵蓋已核提撥與購股。截點後的賣出／領回正式批次分攤、非零收入費用仍需既有手動流程核對，批次會阻擋並列原因；歷史參考解析不受影響。不能把解析完成當成費用或移倉已正式入帳。
- 手續費和相同負領回額按同一筆費用核對。即使已知費用金額，未知扣款來源仍不扣現金。`external` 只表示未由信託現金扣，銀行實際支出仍須另有證據。
- 期間提撥減購股差額不是現金餘額；股數淨變動也不是目前庫存。期初錨點後才加計變動；跨錨點的區間、缺期初或途中負餘額都待核。異幣別不合併加總，分別建立帳戶批次。

## 去重、原子性與復原

專戶＋固定解析格式＋章節＋標的＋起迄日＋提存別＋年度＋可用交易識別碼形成事件鍵，內容另比對股數、金額、單價及匯撥日期。檔名或下載來源標籤變動、排序、重複月季檔不重登；檔內真正相同多筆保留次數，跨檔次數或同鍵內容不同則整批待核。重送合併逐筆來源行號證據。

共用 schema 6 的 fin_events/fin_evidence/fin_batches/fin_entries，不另建第二本帳或另佔遷移序號。預覽先在 SQLite backup API 的記憶體副本驗證；正式核准校驗內容雜湊、版本、24 小時期限，單一寫入鎖＋原子交易。失敗不留下半筆事實。私人附件封存可早於核准，未核准的附件不代表已過帳。

使用既有 `backup`／`restore` 備份清單包含 documents/finance 原檔。只有 SQLite 備份不包含附件，不能視為完整還原。schema 回退及隔離還原見 [個人財務](PERSONAL-FINANCE.md)。CTBC 已連結觀測不允許通用沖銷破壞鏈結；同鍵修訂先阻擋，待人工確認修訂與相關批次再處理。

## 報表與下載器邊界

「個人財務 → 員工持股」顯示上次匯入、最近交易、已核覆蓋期間、缺期、下次建議下載，以及逐月公自提、購股和匯撥時間軸。過期待補檔不報 API 故障。未知數值顯示待確認，隱私按鈕遮蔽金額、股數、標的與帳戶別名；選定歸屬外的資料不進匯出。

未來下載器僅交付 envelope 和本機原檔，沒有資料庫寫入權限。本版沒有網銀登入、OTP、會話交接或排程下載。

合成範本：[ctbc-trust.csv](../examples/ctbc-trust.csv)。執行 `python3 scripts/demo_finance.py` 可產生隔離示範報表。`python3 scripts/test_offline.py` 驗證既有帳本與 F11–F14；測試全為虛構資料。CARD 真實通知／月帳單去重（F15）仍待對應解析器及去識別樣本，不宣稱通過。

## 正式使用的顯示邊界

「資產」以兩個入口分開目前持倉與信託歷史。歷史模式不寫 asset_events、lots、allocations 或 fin_entries，不影響現有成本、持股與損益。歷史頁集中列出期初、股數、費用來源、完整期間、公司權益及券商入庫對應待核。只匯歷史資料時，首頁顯示歷史入口，不生成沒有銀行／負債資料支持的財務指標。
