# 私人網頁後台（Google Apps Script Web App）部署與更新指南

本後台直接綁定你現有的 Google 試算表（`Brands` / `Events` / `Unlisted_Alerts` / `Weights`），僅申請最小權限 `spreadsheets.currentonly`（**不含任何 Gmail 權限**），且存取權限鎖定為 **僅限本人（Only myself）**。

---

## 一、首次部署步驟（推薦：網頁直接貼上，免裝工具）

1. 開啟你現有的 **Brand Behavior Radar Google 試算表**。
2. 點選上方選單：**擴充功能 → Apps Script**（建立與該試算表綁定的腳本）。
3. 進入左側 **專案設定（齒輪圖示）**，勾選 **「在編輯器中顯示 appsscript.json 資訊清單檔案」**。
4. 回到 **編輯器（`<>`）**，建立／貼上以下 3 個檔案：
   - `appsscript.json`：完整貼上本目錄的 `gas/appsscript.json`。
   - `Code.gs`：完整貼上本目錄的 `gas/Code.gs`。
   - 點擊檔案旁的 `+` → **HTML**，命名為 **`Index`**（注意大寫 `I`），完整貼上 `gas/Index.html`。
5. 點擊右上角 **部署 → 新增部署作業**：
   - 選取類型（齒輪）：**網頁應用程式**
   - 執行身分：**我**（`USER_DEPLOYING`）
   - 誰可以存取：**只有我自己**（`MYSELF`）⚠️ *請務必確認此項，避免他人修改你的試算表！*
6. 點擊 **部署**，首次會跳出授權視窗（僅會要求存取「目前試算表」），授權後即可取得專屬網址（建議加入手機主畫面或瀏覽器書籤）並記下 **部署 ID（Deployment ID）**。

---

## 二、日後更新程式碼（固定既有 Deployment ID，網址不變）

### 方式 A：Apps Script 網頁介面
1. 更新 `Code.gs` 或 `Index.html` 並按儲存。
2. 點擊右上角 **部署 → 管理部署作業**。
3. 點選既有部署右上角的 **編輯（鉛筆圖示）** → 版本改選 **「建立新版本」** → 按 **部署**。
   > ✅ 網址完全不會改變，切勿按「新增部署作業」。

### 方式 B：使用 `clasp` CLI（選用）
```bash
# 先確認程式碼修改摘要並經人工確認後再推送
clasp push

# 務必帶入原本的 Deployment ID，嚴禁新建部署導致網址改變
clasp deploy --deploymentId <你的既有Deployment_ID> --description "更新說明"
```
