# 架設計畫

## 1. 目標

在 Synology DSM 上提供一個「像 CloudSync 一樣」的圖形介面，讓使用者挑選 NAS 上的任意資料夾，
單向備份到 Drime Cloud，並可還原。

### 設計前提

1. **Drime 不保存 mtime、不提供 hash** — 增量判斷必須由本地的 manifest 負責，這是整個設計的核心約束
2. **rclone 官方有 `drime` backend**（v1.73+）— 不重新發明上傳流程
3. **SPK 不能依賴第三方 Python 套件** — 全部用標準函式庫
4. **一個 SPK 要能同時跑在 x86_64 與 arm64** — 內建兩份 rclone，執行期選擇

---

## 2. 元件圖

```
┌──────────────────────────────────────────────────────────────────┐
│  DSM 套件中心                                                    │
│    ↓ 啟動 / 停止                                                 │
│  start-stop-status (shell)                                       │
│    ↓ 啟動                                                       │
│  ┌────────────────────────────────────────────────────────────┐  │
│  │  app/main.py                                               │  │
│  │    ├─ Runner      ── 執行工作（多執行緒，每工作最多一個）  │  │
│  │    ├─ Scheduler   ── 每 30 秒檢查到期的排程               │  │
│  │    └─ HTTP Server ── ThreadingHTTPServer :5055            │  │
│  │         └─ Web UI（app/web/）                             │  │
│  └────────────────────────────────────────────────────────────┘  │
│       │                          │                             │
│       │ SQLite                  │ subprocess                  │
│       ▼                          ▼                             │
│  var/state.sqlite3          bin/rclone-linux-{amd64,arm64}      │
│  ├─ jobs   (工作設定)            │                             │
│  ├─ files  (manifest)            │                             │
│  └─ runs   (執行紀錄 + 日誌)      │                             │
│                                     ▼                           │
│                            Drime Cloud API                      │
│                            ├─ metadata (MongoDB)                │
│                            └─ blobs (S3 預簽名 URL 直傳)        │
└──────────────────────────────────────────────────────────────────┘
```

---

## 3. 資料流：一次備份

```
1. scanner.scan(local_path, filters)
      → 產生本地檔案清單 (rel_path, size, mtime)

2. rclone lsjson --recursive remote:<target>
      → 產生遠端檔案清單 (rel_path, size)

3. planner.build(scan, manifest, remote_files, duplicate_policy)
      → upload / replace / skip / removed 四組決策

4a. upload 組 → rclone copy    --files-from-raw <清單> --no-check-dest
4b. replace 組 → rclone delete --files-from-raw <清單>   （先刪）
              → rclone copy  --files-from-raw <清單>   （後傳）
4c. renamed 組 → rclone copyto <新名稱>                  （先傳）
              → rclone delete --files-from-raw <清單>   （後刪）

5. manifest 更新（size / mtime / status）
6. mode=mirror 時，刪除遠端多餘檔案
```

### 為什麼 replace 組要先刪後傳

- Drime 不允許同名兩份，所以新檔必須先清掉舊的
- rclone 單獨跑 `copy` 會因為「大小相同」判定無須傳輸 → 這正是 manifest 要補的洞
- 先刪後傳的失敗風險：遠端舊檔進入 Drime 垃圾桶（30 天可復原），本地原檔不受影響
- renamed 組相反：先傳新名稱，確認成功才刪舊名稱，兩者都不會有資料遺失的時間窗口

### 為什麼用 `--files-from-raw`

預設 `--files-from` 會把每一行當成 glob 樣本解讀，檔名裡的 `*`、`?`、`[` 會被展開。
`--files-from-raw` 視為字面路徑，避免 NAS 上真實存在的特殊檔名造成誤傳。

> **注意**：自 rclone 1.66 起，`--files-from-raw` 是**要吃檔名參數**的 stringArray 旗標，
> 不是舊版的 boolean。寫成 `--files-from 清單 --files-from-raw` 會讓 rclone 把後面的旗標
> 當成檔名去開啟，報 `failed to reload "filter" options`。
> 正確寫法是 `--files-from-raw 清單`。

### 為什麼加 `--no-check-dest`

Drime 沒有 hash 也沒有 mtime，rclone 只能比對大小，於是「大小沒變的已修改檔案」會被跳過。
`--no-check-dest` 的語意正是「不看目的地，一律複製」，把傳輸權交回 planner 決定。

### lsjson 的輸出格式

`rclone lsjson` 輸出的是 **JSON 陣列**（舊版才是每行一個物件）。
`RcloneEngine.list_files()` 兩種格式都接受，避免解析結果變成空字串——
那會讓「重複檔名判斷」完全失效。

---

## 4. Manifest 設計

```sql
CREATE TABLE files (
    job_id          INTEGER NOT NULL,
    rel_path        TEXT    NOT NULL,   -- 相對於工作根目錄
    remote_path     TEXT    NOT NULL,   -- 遠端實際名稱（重新命名策略時會不同）
    size            INTEGER NOT NULL,
    mtime           REAL    NOT NULL,
    status          TEXT    NOT NULL,   -- uploaded | failed
    drime_hash      TEXT,               -- 保留欄位，Drime 目前不提供
    last_synced_at  REAL,
    PRIMARY KEY (job_id, rel_path)
);
```

- 以 `job_id` 分區：每個工作有獨立的 manifest，切換目標資料夾不會互相干擾
- `mtime` 比對容許 1 秒誤差：不同檔案系統的 mtime 精度不同
- `status='failed'` 的項目下次會重試，不會被當成「已完成」跳過
- manifest 遺失的後果：所有檔案會被視為新檔重新上傳（遠端同名檔依 duplicate_policy 處理），
  不會造成資料遺失

---

## 5. 安全

| 項目 | 做法 |
|---|---|
| Drime token | 存於 `var/config.json`，權限 0600；Web API 只回傳遮罩後的值 |
| rclone token | 寫入 `var/rclone/rclone.conf`（0600），同時透過 `RCLONE_DRIME_ACCESS_TOKEN` 環境變數注入 |
| Web UI 密碼 | PBKDF2-HMAC-SHA256、120000 輪、隨機 salt |
| Session | 記憶體內儲存、不落盤、HttpOnly + SameSite=Strict cookie |
| 日誌 | 不記錄 token 本體；Web API 需登入才能讀取 |
| 執行身份 | 以 root 執行，才能讀取所有共用資料夾（與官方 CloudSync / Hyper Backup 一致） |

### 已知的安全取捨

- 服務預設綁 `0.0.0.0:5055`，區網內可直接連線。對外暴露請走 DSM 反向代理 + 憑證 + 存取控制
- `INITIAL_PASSWORD.txt` 在改完密碼後應手動刪除（檔案權限已設 0600）

---

## 6. SPK 結構

```
DrimeSync-1.0.0-0001.spk        (gzip tar)
├── INFO                        metadata（DSM 讀的第一個 entry）
├── scripts/
│   ├── preinst                 檢查 DSM 7.x 與 Python 3.8+
│   ├── postinst                建 var 目錄、chmod rclone
│   ├── postcheck               回報啟動狀態
│   ├── start-stop-status       start / stop / restart / status
│   ├── prestop / postuninst    清理；只有使用者勾「刪除資料」才刪 var
│   └── upgrade
└── package.tgz                 解壓到 /var/packages/DrimeSync/target
    ├── app/…
    └── bin/rclone-linux-amd64
        bin/rclone-linux-arm64
```

安裝後的檔案位置：

```
/var/packages/DrimeSync/
├── target/app/…        程式碼（唯讀）
├── target/bin/…        rclone 執行檔
└── var/                可寫狀態（config.json、state.sqlite3、logs/、rclone/）
```

`var/` 在解除安裝時預設保留，勾選「刪除資料」才會清除。

---

## 7. 為什麼不採用其他方案

| 方案 | 不採用的原因 |
|---|---|
| 直接用 rclone + DSM 工作排程器 | 沒有圖形介面，使用者要自己寫參數；且 rclone 單獨無法處理「同大小但內容改變」 |
| Docker 容器 | 需要 Container Manager，DS1513+/DS220+ 等低階機型沒有；且使用者已選擇套件中心安裝 |
| 自己實作 Drime 上傳 API | Drime 官方未公開上傳 API 的穩定契約；官方 rclone backend 已有版本控管 |
| PHP + Web Station | 多一個套件相依，Web Station 的生命週期與權限設定增加安裝失敗率 |
| 雙向同步 | 使用者選擇單向備份；雙向需要處理同名衝突與刪除語意，複雜度與風險高很多 |
