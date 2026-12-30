# 持倉來源與獨立信託估值

持倉以已確認來源的期初加後續事件重建。更換期初來源時，在 finance_settings 新增有生效日的 holding_source_policy，不刪舊事件，也不建立虛構賣出。retired_lots 僅允許未分配歸屬且只有期初／移倉的舊批次；有實際交易的批次須另行對帳。新事件不能寫入已停用批次。停用整個批次包含雙邊移倉；來源切換日前的報表保留原視角。

accepted_lots 提供來源標籤與 observed_on，僅解除已完成的來源確認提示，不會補齊歷史、費稅或成本。成本缺值仍為 null；使用者補充成本須明確標註。所有私人來源選擇、郵件識別與成本只存外部 SQLite。來源切換日不計投資損益；既有快照依來源版本重新產生。

email_history_before 將未入帳且早於切換日的郵件列為歷史參考，不再要求逐筆核准入帳。原始可信度、衝突原因與編輯歷史保留；切換日以後的異常依舊待核，不繞過驗證。GET /v1/email/reviews 回傳 approval_required、historical_count；每筆附 reference_only。

信託來源的 market_positions 位於 /v1/portfolio 的 report.analytics.personal_finance.owners[].ctbc_trust[]，不加入首頁資產或損益。trust_market_symbols 以帳戶及 CSV 標的名稱明確對應 instrument_id；背景行情包含此對應。未知對應、不同幣別、未來價格或負淨股數不計價。每筆保留行情時間、日期及更新狀態。

推算股數 = CSV 購入 − 賣出 − 已領回，按本人／公司分列。沒有已核期初及完整期間時，明示「假設期初為零」，balance_verified 維持 false。resignation_scenario 僅為剩餘公司股數乘行情的全數收回情境；actual_resignation_loss 為 null，實際條款、現金、稅費不可假設。CSV 重疊匯入仍走既有去重流程。

部署前用 SQLite backup API 與附件清單備份，在隔離還原庫演練。來源修訂使用單一交易並驗證持股、歸屬及舊事件完整性；失敗回滾。復原至切換前應停止 Treasury 寫入服務，隔離還原並比對後再切回，不能直接覆蓋使用中的 SQLite。資料庫 schema 維持 6，無結構遷移。

信託主卡合併公司及自提股數，優先列最新行情與市值。另列 CSV 公司＋自提累計購股金額、本人每月及累計實際提撥。累計購股成本含已領回部位，不作剩餘持股成本計算損益。提撥與購股差額保留為帳上資金；缺期初時標示零期初推算，扣款來源未知的費用另註，不假設退款。歷史顯示可合併同日同標的兩種資金來源，原始分錄與去重識別保留。
