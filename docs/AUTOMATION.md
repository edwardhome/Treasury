# 自動備份、行情保存與信用卡郵件

只查詢券商及 Gmail，不提供下單或銀行資金操作，不重匯歷史持股。沿用現有資料表，本版沒有結構遷移。

## 排程

| 工作 | 預設台北時間 | 入口 |
|---|---|---|
| 每日快照 | 每日 18:45，關機後補跑最近一次 | `scripts/close_treasury.py` |
| NAS 加密備份 | 每日 20:00，最多延遲兩分鐘 | `scripts/backup_treasury.py` |
| 信用卡郵件 | 開機後三分鐘，每五分鐘 | `scripts/card_email_poll.py` |
| 分鐘行情 | 既有行情常駐服務，正常交易時段保存 | `scripts/query_portfolio.py --watch` |

「管理 → 背景工作」顯示最後執行時間及結果；信用卡在「負債 → 信用卡」。缺件、失敗、休市等待分別標示。

`docs/deployment` 提供 user systemd 範本，程式預設 `%h/.local/opt/treasury`。安裝到 user unit 目錄後執行 `systemctl --user daemon-reload`，再 `enable --now treasury-backup.timer treasury-close.timer treasury-card-email.timer`。系統級服務須在私人部署副本指定 User、家目錄及程式路徑，不能原樣以 root 執行。Gmail 環境放 `%h/.local/lib/treasury/gmail-venv`，不放帳本目錄。

重用原有券商登入，**不要同時啟用舊 `treasury-receiver`**。共用短時間資料庫寫入鎖，備份上傳不持鎖。排程遇到暫時失敗每分鐘重試，十五分鐘最多啟動三次，避免重試風暴；仍失敗會在管理頁顯示。分鐘接收不處理成交入帳，既有成交去重及期初切換規則維持。

## NAS Git 與還原

使用獨立非公開 bare Git repository，不能指向程式碼 GitHub。服務使用者須能透過既有 SSH alias `nas` 登入。私人 `~/.config/treasury/backup.json`：

```json
{"remote":"nas:/private/path/Treasury-private-backups.git","keep_local":7}
```

獨立隨機密碼放 `~/.config/treasury/backup.key`，目錄 0700、檔案 0600。另在獨立裝置保管復原金鑰；遺失金鑰不能還原。需 Git、GnuPG、SSH。金鑰不寫入命令參數、日誌或 Git。

每次使用 SQLite backup API 一致副本，另以 backup API 保存歷史成交、人工核對及帳戶對帳資料庫（含 `reviews/reconciliation.sqlite3`），收集附件清單、匯入證據與允許的私人設定，再以 GPG AES256 加密。私人暫存明文完成後清除。OAuth Token、券商憑證、備份金鑰不封裝。每份先隔離解密，驗證 SQLite、帳本投影及私人檔案摘要，再推送並核對 NAS commit。

NAS Git 僅包含 `snapshot.tar.gz.gpg` 與不含帳務的 `backup-info.json`。成功後本機保留七份自動密文，不刪既有手動備份；NAS Git 保留全部歷史。密文差異不易壓縮，容量隨每日完整備份增加，需定期查看容量。這不是防刪除保管；需要時另由 NAS 管理者安排快照或離線副本。

```bash
python3 scripts/backup_treasury.py --verify-remote
```

上述命令重新 clone NAS 最新備份，先核對密文摘要，再解密並隔離還原驗證，不覆蓋正式庫；結果包含 NAS commit 與備份建立時間。災難復原時先在私人目錄 clone NAS，再以 `gpg --output bundle.tar.gz --decrypt snapshot.tar.gz.gpg` 透過互動提示輸入金鑰；安全解開後依 [還原流程](RECOVERY.md) 將 `bundle` 還原到全新目錄，`auxiliary/history`、`auxiliary/reviews` 分別複製回資料目錄的 `history`、`reviews`；`imports`、`config` 另複製回私人位置並保持權限。重建 OAuth／券商憑證、核對報表後才切換正式資料，禁止直接覆蓋仍有新交易的帳本。

## 每日與分鐘口徑

每日只採用券商快取中日期相符且 `is_close=true` 的行情，新增版本估值。實際收盤證據只能證明當天有交易，不能推論其他日期休市。重跑相同資料不增持股或重複快照。缺價格、現金、金流或前日基準仍保存 partial，不宣稱完整每日損益或月報酬。

分鐘 K 是帳本股票持股乘上實際成交行情的資產開高低收，不是個股 K 線；不從每分鐘 REST 最後價偽造盤中極值。試撮、過期及重複事件排除，中斷留缺口。持股變動重建基準並標示重啟分鐘不完整，避免再次套用成交。現金不完整時可看股票市值，總資產及當日損益系列保持缺值。外幣持股暫不混入台幣分鐘估值。

盤後可驗證認證及訂閱，但實際盤中資料須等待交易時段。舊有未保存的分鐘極值不能補造，新版從部署後收到的行情開始累積。

## 信用卡 Email

使用現有 Gmail 唯讀 OAuth，不修改郵件或標記已讀。先查最近 30 天符合信用卡主旨的 metadata，再依私人寄件／轉寄清單決定是否讀正文。每輪最多五頁；截斷記入狀態。來源不符不下載正文。

私人 `card-email.json` 初始設定：

```json
{"senders":[],"forwarders":[],"verified_templates":[],"card_map":{},"auto_post":false}
```

`labelled-card-v1` 接受標示卡號末四碼、幣別、日期、交易序號與金額的純文字／HTML；巢狀原信可保留證據。不是已驗證所有銀行格式，附件與未驗證轉寄仍待核。驗證真實郵件後才加入來源及 `verified_templates`，並設定 `card_map["sender:last4"]` 的 `owner_id`、`card_id`、已確認 `cutover` 日期及 `verified=true`。只有明確 `auto_post=true` 才會自動登錄本機卡債。

Gmail ID、原信 Message-ID／內容摘要及交易識別分層去重。授權僅證據，後續同筆入帳才登錄一次；不同交易序號的同額消費分開。同鍵異額／改日期列衝突。切換日以前已由期初涵蓋，不再入帳。

帳單只核對，不產生第二次消費；繳款郵件也不直接減銀行餘額或卡債。既有銀行實際扣款才提供配對候選，避免雙扣。差額與期間覆蓋不足留待核，不自動補差額。原文及去重狀態在私人 `imports/card-email`，不經 HTTP 匯出。

缺真實樣本時維持核對模式。正式自動入帳仍需驗證銀行格式、卡片對應、期初覆蓋、帳單週期與繳款配對。

## 回滾

停止本輪新增的三個 timer/service，保留原有玉山、行情、網頁及其他服務。程式回到前版後只重啟 Treasury 行情／網頁。無結構遷移，估值、快照及郵件證據可保留；不要為回滾程式把正式帳本覆蓋成舊備份。

## 備份失敗診斷

`backup-status.json` 與服務日誌會記錄 `diagnostic`：固定的程式／操作階段、退出碼、signal、耗時、逾時秒數、錯誤輸出長度與固定原因分類。可區分 DNS、連線拒絕／中斷、認證、主機金鑰、權限、磁碟／配額、分支分歧、遠端解包、程序遭終止及記憶體不足。

**不記錄原始 stdout/stderr、命令參數、環境變數、URL、路徑或金鑰內容。** 無法辨識的錯誤只標 `unclassified_process_failure`，不直接回寫可能含敏感資料的文字。歷史失敗若原先未記錄詳細輸出，無法事後還原原因。

重試由既有備份服務執行；成功後再執行 `--verify-remote`，確認真正從 NAS 下載的備份可以隔離還原。驗證成功時會保留 `remote_verified`、`remote_restored`、`integrity`、`projection_identical` 與輔助資料庫數量；不代表可省略異地保管解密金鑰。
