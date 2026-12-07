# DrimeSync — Synology 上的 Drime 雲端備份套件

> Drime Cloud 是一個功能強大的雲端儲存平台，可讓您安全地儲存、管理和共用檔案。
> 我們的 API 提供對 Drime Cloud 所有功能的程式存取。
> 此專案是 Synology NAS 下的套件，提供你備份 NAS 下的檔案到 Drime。

把 NAS 上的資料夾單向備份到 [Drime Cloud](https://www.drime.cloud/)（歐盟代管的雲端儲存），
排程執行、支援篩選規則、支援還原，操作方式接近 DSM 官方的 CloudSync。

- 套件形式：`.spk`，由「套件中心」安裝，內建 Web 介面
- 傳輸引擎：內建 rclone（官方 `drime` backend，Tier 1）
- 支援架構：x86_64 / arm64 同一個 SPK，開機時自動選擇
- 執行相依：僅需 DSM 內建的 Python 3.8+，無第三方套件

---

## 為什麼需要這個套件

Drime 的 API 很好用（免費、不需申請、token 永久有效），但社群現有的整合方式多半要自己接命令列。
DrimeSync 把「挑資料夾 → 選目標 → 設排程 → 看進度 → 還原」整條流程收進 DSM 裡。

### 解決了 Drime 的一個關鍵限制

> **Drime 不保存檔案修改時間，也不提供內容雜湊值。**

官方 rclone backend 因此只能用「檔案大小」判斷檔案有沒有變過。這會造成一個很常見也很危險的
失誤：**一個文件被重新編輯、但長度剛好沒變（例如改了日期、一個字），同步時會被判定為「未異動」
而完全跳過**，雲端就留著舊版本。

DrimeSync 為此自建 **manifest（本地狀態庫）**，記錄每個檔案的 `size` + `mtime` + 上傳狀態：

| 情況 | rclone 單獨行為 | DrimeSync 行為 |
|---|---|---|
| 新檔案 | 上傳 | 上傳 |
| 檔案變大／變小 | 上傳 | 上傳 |
| **檔案內容改了但大小不變** | **跳過（漏掉）** | **重新上傳** |
| 檔案沒動 | 跳過 | 跳過 |

覆寫時採用「先刪遠端舊檔 → 再上傳新檔」的順序（Drime 不允許同名兩份），
刪除走 Drime 垃圾桶，30 天內可復原。

---

## 功能

| 功能 | 說明 |
|---|---|
| 備份工作 | 多個工作，每個工作綁定一個本機資料夾與一個 Drime 目標資料夾 |
| 目標資料夾 | 從 Drime workspace 資料夾樹直接挑選，也可以手動輸入路徑 |
| 排程 | 依分鐘間隔重複執行，或指定「服務啟動時執行一次」 |
| 篩選 | 包含／排除樣本（glob 語法）、最大／最小檔案大小、是否追蹤符號連結 |
| 重複檔名策略 | 覆蓋（預設）／略過／重新命名 |
| 同步模式 | `copy` 只複製不刪遠端（預設）／`mirror` 鏡像，遠端多餘檔案會刪掉 |
| 還原 | 從工作清單挑檔案還原回 NAS 任意資料夾 |
| 執行紀錄 | 每次執行完整日誌、傳輸量統計、錯誤訊息 |
| 停止／刪除 | 執行中的工作可按「停止」**立即中斷傳輸**（會真的終止 rclone 行程）；任何執行紀錄可按「刪除」移除 |
| 同步順序 | **先在 Drime 建立好完整資料夾結構，再開始上傳檔案**，遠端目錄樹會立刻成形 |
| 即時進度 | 每個檔案上傳完成都會即時寫入日誌（「上傳 123/16652：photos/img.jpg」），看得到現在跑到哪個檔案 |
| 排程取消 | 執行中可隨時中止 |
| 同時執行上限 | 預設同時只跑 **1 個**工作，其餘排入「已排隊」，前一個結束後自動接著跑（設定頁可調高） |

---

## 安裝

### 1. 建立 Drime API token

1. 登入 [app.drime.cloud](https://app.drime.cloud/)
2. 進入 **設定 → 開發者 → API access tokens**
3. 建立一個 token（權限選 All 或 Files/Folders + Write），**只顯示一次**，先複製下來

> Token 永久有效，除非你自己刪除。請把它當成密碼保管。

### 2. 安裝套件

1. 下載最新版的 SPK
   （[Releases 頁](https://github.com/jinfo9691/Synology_Drime/releases) → 選最新版本 → 下載 `.spk`；
   倉庫為 Private，網頁需先登入）
2. 把 `.spk` 放進 NAS（任何資料夾都行）
3. **套件中心 → 手動安裝 → 選擇檔案**

命令列下載（Private 倉庫需要 Personal Access Token）：

```bash
curl -L -H "Authorization: token <你的 PAT>" \
  -o DrimeSync-1.0.0-0010.spk \
  https://github.com/jinfo9691/Synology_Drime/releases/download/v1.0.0-0010/DrimeSync-1.0.0-0010.spk

# 下載後先自我檢查封裝格式
sha256sum DrimeSync-1.0.0-0010.spk
# 14e3355915cbf5040e8bcbac5566833f1ec2904fde5356e2687a6b18eba32093
```

> 為什麼 SPK 不放在 git 歷史裡？每個版本約 53 MB 且不可再壓縮，放進歷史會讓倉庫每發一版
> 就胖 53 MB，而且 git 歷史無法事後清掉。成品檔改以 **Release 附件**發布，附件不計入
> 倉庫大小，版本也不會被後續提交蓋掉。

> 若前幾次安裝失敗，套件中心可能留著狀態為「損毀」的 DrimeSync。請先把它**移除**
> （或用「修復」），再安裝新版，否則 DSM 會拒絕升級。

#### 升級既有版本（重要）

DSM 對「已安裝套件的升級」驗證很嚴格，從舊版升級時可能出現**和檔案內容無關**的奇怪錯誤
（例如「套件檔案格式不正確」）。可靠的做法是**先移除、再安裝**：

1. 套件中心 → 已安裝 → DrimeSync → **移除**
2. **不要勾選「刪除套件資料」** — 保留資料才能保住 manifest（增量比對依據）、Drime token
   與工作設定
3. 手動安裝新版的 `.spk`

> 若勾了「刪除套件資料」，manifest 會消失，下次執行會把全部檔案視為新檔重新上傳一次。

上傳前可以先自我檢查封裝格式：

```bash
python tools/check_spk.py build/DrimeSync-1.0.0-0010.spk
```

會印出檔案大小、SHA256，並確認它是 DSM 接受的純 tar 封裝（不是 gzip）。
3. 安裝完成後，用瀏覽器開啟 `http://<NAS-IP>:5055/`

首次啟動時會建立管理員帳號：**帳號 `admin`、密碼 `admin123`**，同時寫在套件的資料目錄
（一般是 `/var/packages/DrimeSync/var/INITIAL_PASSWORD.txt`；若該目錄對套件使用者不可寫，
會改用套件的家目錄，路徑會寫在 `/var/packages/DrimeSync/var/logs/stdout.log`）。

> 固定初始密碼只是為了讓第一次登入不用翻檔案。**登入後請立刻在 設定 → 帳號 改掉密碼**，
> 並刪掉 `INITIAL_PASSWORD.txt`。已經設定過密碼的安裝不會被這個值覆蓋。

登入後請立刻在 **設定 → 帳號** 改掉密碼，並刪掉那個 txt 檔。

### 3. 授權共用資料夾（必要）

DSM 7 不允許第三方套件以 root 執行，DrimeSync 依規定降權，改用 **系統內部使用者 `DrimeSync`**
執行（宣告在 `packaging/conf/privilege`）。因此要讀取的共用資料夾必須手動授權給這個使用者：

**控制台 → 共用資料夾 → 選資料夾 → 權限 → 權限下拉選單 → 系統內部使用者 → DrimeSync → 勾選讀取**

- 只備份（不還原）→ 勾「讀取」即可
- 需要還原回 NAS → 目標資料夾也要勾「讀取／寫入」
- 順便確認該資料夾已啟用 **Windows ACL**（舊資料夾：動作 → 轉換成 Windows ACL）

沒授權的話，Web 介面仍可開，但掃描該資料夾會出現權限不足。

### 4. 設定 Drime 連線

在 **設定 → Drime 連線** 貼上 token，按 **測試連線**。成功後會顯示你的帳號名稱與可用 workspace。

---

## 使用

新增備份工作時：

1. **本機資料夾** — 左側選 DSM 共用資料夾，右側可逐層瀏覽
2. **Drime 目標** — 選 workspace，再從資料夾樹挑目標位置（或直接輸入 `Backup/NAS` 這種路徑）
3. **篩選** — 例如排除 `*.tmp, @eaDir`
4. **排程** — 例如每 360 分鐘（6 小時）跑一次

選完按 **執行** 可以立刻跑一次，看 **執行紀錄** 裡的日誌。

### 執行紀錄：停止與刪除

「執行紀錄」頁（以及概況頁的最近執行紀錄）每一列右側都有動作按鈕：

| 按鈕 | 出現時機 | 行為 |
|---|---|---|
| **檢視** | 永遠 | 開啟該次執行的完整日誌 |
| **停止** | 狀態為「執行中」 | **立即中斷傳輸**：rclone 行程會被終止，不是等最後一個檔案傳完。已上傳的檔案會保留在 manifest 裡、不會重傳；沒上傳到的檔案算「尚未完成」，不算失敗 |
| **刪除** | 永遠 | 刪除這筆執行紀錄（連同它的日誌）。若該次執行還在跑，會先自動停止再刪除 |

停止後該次執行的狀態會變成「已取消」，日誌會留下一行 `已停止傳輸（已完成 N/M 個檔案）`。

按下「停止」後畫面**立刻**就會反應：

| 狀態 | 意義 |
|---|---|
| 執行中 | 傳輸進行中，可以按停止 |
| 停止中 | 已要求停止，傳輸正在收尾（橘色標籤） |
| 已取消 | 已完全停止 |

另外，**服務重啟後不會再出現停不掉的「執行中」**。套件重裝、NAS 重開機或服務被停止時，
當時正在傳輸的工作一定已經死了，所以服務啟動時會把這些殘留紀錄直接收掉，標成
「失敗（服務已重新啟動，該次執行未完成）」並補上實際耗時。按停止時如果該筆紀錄
背後本來就沒有工作在跑，也會立刻被關掉，不會永遠卡在「執行中」。

### 停止／解除安裝時，rclone 也會一起收掉

rclone 是服務帶起來的子行程。如果只是把服務殺掉，rclone 會變成孤兒行程**繼續在背景傳輸**，
套件都移除了還在偷偷上傳。因此三個 lifecycle 腳本都會收掉 rclone：

| 時機 | 腳本 | 做法 |
|---|---|---|
| 套件中心停止／移除前 | `scripts/prestop` | 先停服務，再掃 `/proc` 收掉屬於本套件的 rclone |
| 套件停止 | `scripts/start-stop-status stop` | 同上 |
| 解除安裝後 | `scripts/postuninst` | 收掉 rclone 後才清除資料目錄 |

rclone 是以套件使用者身分執行，套件使用者本來就有權力收掉它。腳本比對行程的
command line（`<套件>/bin/rclone-linux-*` 或本套件自己的 `rclone.conf`），**只殺自己的**，
其他套件的 rclone 不會被波及。腳本本身另外在服務收到 SIGTERM 時會先呼叫
`runner.shutdown()`，讓傳輸正常收尾。

`tools/check_stop_scripts.sh` 可以在 WSL / Linux 上驗證這段邏輯：會實際拉起一個假的 rclone
行程，確認解除安裝後它被收掉，而別的套件的 rclone 完好無損。

### 同時執行多個工作

NAS 同時跑太多備份會互相搶頻寬、磁碟 IO 與狀態資料庫，實測會出現 `database is locked`
或 rclone 設定互相干擾。因此 DrimeSync 預設**同時只執行一個工作**：

1. 在「備份工作」按 **執行** → 若已有工作在跑，這筆會進入 **已排隊**
2. 前一個工作結束 → 排隊的工作自動開始，狀態變成「執行中」
3. 排隊中的工作可以按 **取消排隊** 直接取消

要同時跑多個，到 **設定 → 傳輸 → 同時執行的工作數** 調高（1～5）。

底下這些修正讓「同時執行」本身也變安全，即使把上限調高也不會互相踩到：

| 原本的問題 | 現在的作法 |
|---|---|
| 所有工作共用同一個 `rclone.conf`，後啟動的工作會覆蓋掉前一個的 remote 定義 | **每個工作一份自己的設定檔**（`rclone-<job id>.conf`） |
| manifest 每寫一個檔案就開一次交易（上萬次 fsync），長時間佔住寫入鎖 | **每 200 個檔案一個交易**，且傳輸途中就分批寫入 |
| 每條連線都執行 `PRAGMA journal_mode=WAL`（需要額外的鎖，寫入時會失敗） | WAL 只在啟動時設定一次，其餘連線用 `busy_timeout` |
| 寫入遇到鎖直接失敗 | 寫入遇到 `database is locked` 會**自動退避重試**（最多 6 次） |
| 停止工作時可能停錯（同一工作有多筆紀錄） | runner 會記住每個工作當下對應的 run id，只停你點的那一筆 |

### 反向代理（選用）


想用 `https://nas.example.com/drimesync/` 這種乾淨網址：

**控制台 → 登入入口 → 進階 → 反向代理 → 新增**

- 來源：`nas.example.com` / `https` / `443`
- 目的地：`localhost` / `http` / `5055`

---

## 專案結構

```
app/                      Python 服務（純標準函式庫，無第三方相依）
  main.py                 進入點
  drimesync/
    config.py             設定檔（JSON，token 以 0600 權限保存）
    db.py                 SQLite：工作、manifest、執行紀錄
    drime_client.py       Drime REST API 客戶端（驗證、workspace、資料夾樹）
    rclone_engine.py      rclone 封裝（設定 remote、copy/delete/lsjson）
    scanner.py            本機掃描 + glob 樣本比對
    planner.py            增量判斷（核心）
    remote_folders.py     先在 Drime 建立遠端資料夾結構
    runner.py             工作執行、還原、取消
    scheduler.py          排程
    server.py             HTTP API + 靜態檔
  web/                    Web 介面（原生 HTML/CSS/JS，無建置步驟）
packaging/                SPK 骨架（INFO、pre/post 安裝腳本）
  conf/privilege           DSM 7 降權宣告（run-as: package）
  conf/PKG_DEPS            套件相依宣告
  conf/PKG_CONX            套件衝突宣告
  conf/resource            系統資源申請（本案無）
tools/fetch_rclone.py     下載兩種架構的 rclone
tools/check_spk.py        上傳前檢查 SPK 封裝格式（純 tar / checksum / 版本）
tools/check_stop_scripts.sh  驗證停止／解除安裝腳本會收掉 rclone（需 WSL / Linux）
build/build_spk.py        打包成 .spk
build/verify_spk.py       驗證封裝完整性
tests/                    單元測試（unittest）
```

---

## 開發

```bash
# 單元測試（92 項）
python -m unittest discover -s tests -v

# rclone 指令列整合測試（需要 rclone 執行檔，會自動跳過）
python tests/test_rclone_cli.py

# 本機跑服務（開發用，狀態存在 .drimesync/）
python app/main.py --port 5055

# 開發時跳過登入畫面（僅在設定了 DRIMESYNC_HOME 時才會生效，
# SPK 的啟動腳本永遠不會設定這個變數）
DRIMESYNC_HOME=./.drimesync DRIMESYNC_DEV_NOAUTH=1 python app/main.py

# 打包
python tools/fetch_rclone.py        # 下載 rclone（amd64 + arm64）
python build/build_spk.py            # 產生 build/DrimeSync-<版本>.spk（版本取自 packaging/INFO）
python build/verify_spk.py           # 驗證封裝完整性
```

`tests/test_rclone_cli.py` 會用真正的 `RcloneEngine` 對本機目錄跑一遍實際使用的指令列，
專門抓 `rclone` 旗標語法錯誤（例如 `--files-from-raw` 自 1.66 起改成要吃檔名參數）。

打包出來的 SPK 內含 `app/` 與 `bin/rclone-linux-*`；安裝後 rclone 會依 `uname -m` 自動選對，
且是靜態連結，不依賴 NAS 的 glibc 版本。

---

## 疑難排解

| 症狀 | 處理方式 |
|---|---|
| 安裝時出現「套件檔案格式不正確」 | SPK 被壓縮成 gzip 了。DSM 只接受**未壓縮的 tar**，`.spk` 內層的 `package.tgz` 才可以是 gzip。重新用 `python build/build_spk.py` 打包 |
| 安裝時出現「以根權限執行，而導致無法安裝」 | SPK 缺少 `conf/privilege`。DSM 7 要求套件必須宣告降權，加上 `{"defaults":{"run-as":"package"}}` 即可 |
| 安裝時出現「無法正確安裝此套件」 | DSM 的安裝交易被中止，通常是某支 lifecycle 腳本回傳非 0。看 **套件中心 → DrimeSync → 記錄**，或 SSH 執行 `synopkg install DrimeSync-1.0.0-0002.spk` 看每支腳本的回傳碼。本版所有安裝期腳本都固定 `exit 0`，不會再讓安裝失敗 |
| 掃描資料夾出現權限不足 | 套件以系統內部使用者 `DrimeSync` 執行，請依「授權共用資料夾」一節把權限給它 |
| 首頁顯示「rclone 未安裝」 | SPK 內的 `bin/rclone-linux-*` 沒被解壓出來。重新安裝套件，或檢查 `/var/packages/DrimeSync/target/bin/` |
| 首頁顯示「尚未設定 Drime API token」 | 進 **設定 → Drime 連線** 貼上 token，按「測試連線」 |
| 測試連線回 401 / 403 | Token 已失效或被刪除。到 Drime 重新建立一個（設定 → 開發者 → API access tokens） |
| 服務起不來 | 看 `/var/packages/DrimeSync/var/logs/stdout.log` 與套件中心的記錄檔；常見原因是 NAS 沒有 Python 3.8+ |
| 第一次執行出現 `error listing: directory not found` | **不是錯誤**。目標資料夾在 Drime 上還不存在，`rclone copy` 會在傳輸時自動建立。第二次執行就會正常列出清單 |
| 埠號被占用 | **設定 → Web UI → 服務埠號** 改成其他數字後重新啟動套件 |
| 檔案被跳過沒有上傳 | 看該次執行的日誌；檢查排除樣式、檔案大小限制，以及「重複檔名處理」是否設成「略過」 |
| 遠端出現同名但內容不同的檔案 | 那是「重複檔名策略」在作用；改成「覆蓋」即可 |

---

## 已知限制

- **Drime 檔名限制**：最長 255 bytes（UTF-8）。`\` 會被替換，開頭／結尾的空白也會被替換
- **Vault 不支援**：Drime 的端對端加密 Vault 需要 client-side 加密流程，本套件目前不處理
- **單向**：只做 NAS → Drime，不做 Drime → NAS 的自動同步（可手動還原）
- **不做內容驗證**：因為 Drime 不提供 hash，無法像 `rclone check` 那樣驗證兩端內容一致
- **降權執行**：DSM 7 不允許第三方套件用 root 執行，服務改以系統內部使用者 `DrimeSync` 執行，
  因此共用資料夾需要手動授權（見「授權共用資料夾」）。這是 DSM 的安全限制，不是本套件可以繞過的

## 授權與致謝

- [rclone](https://rclone.org/) — MIT License，傳輸引擎
- [Drime](https://www.drime.cloud/) — 雲端儲存服務
