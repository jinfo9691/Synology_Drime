# Drime Cloud API 筆記

DrimeSync 實際用到的 API 與已知限制，整理如下。
API base：`https://app.drime.cloud/api/v1`
認證：`Authorization: Bearer <personal access token>`

Token 建立位置：Drime 網頁版 **設定 → 開發者 → API access tokens**。
免費、不需申請審核、永久有效（直到你自己刪除）。

---

## DrimeSync 實際呼叫的端點

| 用途 | 端點 | 說明 |
|---|---|---|
| 驗證 token | `GET /cli/loggedUser` | 回傳目前 token 對應的帳號 |
| 列出 workspace | `GET /me/workspaces` | `id = 0` 代表個人空間 |
| 列出資料夾樹 | `GET /users/{userId}/folders?workspaceId={id}&perPage=9999999999` | 回傳該 workspace 底下**所有**資料夾，欄位含 `id`、`name`、`parent_id` |
| 建立資料夾 | `POST /folders` | body：`{ name, parentId?, workspaceId }` |
| 列出檔案 | `GET /drive/file-entries?parentIds[]={id}&workspaceId={id}` | 取某資料夾的直接子項 |

回應格式通常包在 `{"data": ...}` 裡，客戶端同時容忍裸陣列。

---

## 上傳流程（由 rclone 官方 backend 實作）

Drime 的檔案內容放在 S3 相容的物件儲存，metadata 放在資料庫。位元組不經過應用程式伺服器：

```
1. POST /uploads/validate          重複檔與配額檢查
2. 小檔 (<65MB) POST /s3/simple/presign            → 單一 PUT URL
   大檔 (>=65MB) POST /s3/multipart/create         → uploadId + key
              POST /s3/multipart/batch-sign-part-urls → 各 part URL
3. PUT 位元組到預簽名 URL
   multipart 完成後 POST /s3/multipart/complete
4. POST /s3/entries                 建立 FileEntry
```

- 分片大小 60MB，最多 10,000 片 → 單檔上限約 78 GiB
- 上傳工作階段（upload session）存活 48 小時

---

## Hash 與 ID

- **數字 ID**：用於變更操作（move / delete / copy / rename）
- **Base64 hash**：用於下載與分享連結
- hash 計算：`base64(id + "|")`，去掉尾端的 `=`

```python
import base64
def encode_hash(file_id: int) -> str:
    return base64.b64encode(("%d|" % file_id).encode()).decode().rstrip("=")
```

---

## 錯誤處理

| 狀態碼 | 意義 | DrimeSync 的處理 |
|---|---|---|
| 401 / 403 | token 無效或過期 | 在「測試連線」時直接顯示錯誤，提示重新貼 token |
| 404 | 資源不存在 | 記錄為警告，不中止整體工作 |
| 429 | 觸發限流 | 讀 `Retry-After` header 後退避重試（最多 3 次） |
| 5xx | 伺服器端錯誤 | 指數退避重試（1s → 2s → 4s） |

網路層錯誤（URLError / timeout / SSL）同樣走退避重試。

---

## 限制

| 限制 | 影響 | DrimeSync 的處理 |
|---|---|---|
| **不保存 mtime** | 無法用時間判斷檔案是否異動 | 自建 manifest 以本地 mtime 判斷 |
| **不提供 hash** | 無法做內容層級的差異比對與校驗 | 只能以 size + mtime 判斷 |
| 檔名最長 255 bytes（UTF-8） | 超長檔名無法上傳 | 上傳前需檢查 |
| `\` 會被替換 | Windows 風格路徑分隔符 | 路徑一律以 `/` 表示 |
| 開頭／結尾空白會被替換 | 邊界空白檔名 | 掃描時不特別處理，靠 rclone 的 encoding 設定 |
| 檔名不可重複 | 覆寫必須先刪 | 已實作「先刪後傳」 |
| 刪除進垃圾桶，30 天後清除 | 誤刪可救回 | 覆寫流程中的舊檔因此可復原 |

---

## Vault（端對端加密）

Vault 使用 client-side 加密：PBKDF2-SHA256（250,000 輪）導出金鑰，AES-256-GCM 加密。
端點：

```
GET  /vault              → metadata（salt、iv、check）
POST /vault              → 初始化（password、password_confirmation）
GET  /vault/file-entries → 列出（?parentHash=）
POST /vault/delete-entries
```

**DrimeSync 目前不支援 Vault**：加密必須在檔案離開 NAS 之前完成，需要在 Python 端實作
PBKDF2 + AES-256-GCM，且要自行處理上傳前的密文大小與雜湊驗證。
若要支援，建議新增一個獨立的 `drimesync/vault.py` 模組，並在 scanner 與 runner 之間插入加密層。

---

## 參考資料

- rclone Drime backend 文件 — https://rclone.org/drime/（Tier 1，v1.73 起）
- Drime 部落格：檔案儲存架構 — https://blog.drumee.com/drumee-file-storage-architecture
- 社群整理的 API 端點清單 — https://agentskills.host/en/skills/gyonder-drime-api
- PyDrime（社群 Python 客戶端，非官方） — https://pydrime.readthedocs.io/
