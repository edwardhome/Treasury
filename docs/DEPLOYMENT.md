# 本機部署範本

將乾淨發行目錄安裝到 `~/.local/opt/treasury`。Python 3.8 以上；離線操作不需要 pip 安裝。先用 `python3 treasury demo` 檢查報表，再用 `init` 明確建立自己的空帳。資料存於原始碼以外的 XDG 私有目錄。升級只替換程式；不刪除 XDG 資料。

`deployment/treasury-report.service`、`.timer` 是可選的 systemd 使用者服務範本，沒有自動安裝或啟用。服務只產生本機報表，不同步券商、不開啟監聽埠。預設 `--scope all` 產生私有全帳戶報表；要交給特定人，先改成 `--owner 已建立的人員ID`。報表和其下載檔都須視為私人資料。

確認路徑、歸屬與環境後，使用者可自行將兩個檔案放入 `~/.config/systemd/user/`，再執行 `systemctl --user daemon-reload` 及 `systemctl --user enable --now treasury-report.timer`。若使用自訂 XDG 或 TREASURY_DATA_DIR，需在服務的 Environment 明確設定絕對路徑。未初始化或路徑無效，服務失敗停止，不會建立第二本空帳。

唯讀同步保持明確的本機 CLI 操作，詳見 SYNC.md。遠端備份傳輸尚未實作；部署不應改動既有網路服務。

## 瀏覽器前端（選用）

```bash
python3 treasury serve --bind 127.0.0.1 --port 50003 --scope all
```

另開瀏覽器至 `http://127.0.0.1:50003/`。前端只提供指定歸屬已發布的 index.html、JSON 和三份 CSV；不開啟 SQLite，不登入券商，拒絕寫入請求及目錄瀏覽。沒有報表時顯示「尚未發布報表」，不建立空帳、不顯示合成持倉。由本機執行同一範圍的 `report` 後，重新整理即可看到新的發布版本。

若只要顯示某人，將 `--scope all` 改為 `--owner 已建立的人員ID`；不能透過網址改變範圍。服務啟動前先確認該 port 未占用。程式預設只綁本機位址，也接受明確的區域網路或 Tailscale IPv4；拒絕 0.0.0.0 和公網位址。瀏覽器須使用與綁定位址相同的 IP 和 port（Host 檢查）。

`deployment/treasury-web.service` 是使用者服務範本。修改安裝路徑、綁定位址、port 和歸屬後才能啟用。使用者服務在登入後啟動；未登入也需常駐時，須由管理員允許 lingering，或另建立以一般使用者身分執行的系統服務。

前端沒有獨立帳密；綁定區域網路時，能連線到該位址的人也能看見所選報表。私人遠端使用建議綁現有 Tailscale 位址，存取範圍取決於既有網路存取規則；本程式不改防火牆、Tailscale 或反向代理。不要直接對外公開。

## 0.4 升級與停用範本

`treasury upgrade` 僅接受 schema 3。取得寫入鎖、必要時完成 WAL checkpoint、保留一致備份和附件清單、在候選庫比對後才切換 schema 4。先於隔離副本演練，並保留升級前版本用於備份還原。回復時停掉所有寫入者，把升級前 bundle 還原到新資料目錄，核對後再切回；不直接把舊庫覆寫正在使用的新庫。

更新程式後用原有 scope 重新 `report`。靜態頁立即生效；啟用新增 /v1 介面需要重新啟動原本的唯讀 Web 服務。沿用原先私有位址及 50003，不需新增遠端監聽埠。其他服務不需變更。

`treasury-receiver.*` 與 `treasury-close.*` 為停用範本，不會隨安裝自動啟用。先完成查詢權限、切換日、期初、交易日曆和實帳核對，再依使用者明確指示啟用。接收器持有每本帳本的單一寫入鎖；18:30 自己完成日結，備援日結遇鎖會停止，不並行寫入。接收器當日停止後才能使用其他寫入命令。Web 永遠不取寫入鎖、不碰 SQLite。詳見 ANALYTICS.md。
