# 📡 Brand Behavior Radar（品牌行為觀察雷達）公開範本

一套屬於你自己的「自動化消費倫理品牌監督系統」：**你只要輸入想追蹤的品牌名稱**，GitHub Actions 每天自動呼叫 AI 補齊母集團與多語系關鍵字、抓取歷史與最新新聞並依透明評分卡計分，寫入你的個人 Google 試算表，並透過專屬私人網頁（Google Apps Script Web App，僅限本人存取）隨時查閱、調整價值觀權重與一鍵新增品牌。

- 🧪 **線上概念互動 Demo**：https://peggyh2022.github.io/brand-behavior-radar-template/（免登入直接試玩 6 組示範品牌、「我的價值觀」權重滑桿與集團連坐過濾）
- 🔒 **隱私設計**：點上方綠色 **`Use this template`** 即可建立**屬於你自己的 Private Repo**，完全保護你的私人名單與評分資料。

---

## 一、評分哲學與設計思路

| 設計原則 | 具體規則與原因 |
|---|---|
| **消費者無力反制者權重最高 ＋ 隱私與高層細分** | 食安、隱私盜賣、環境污染扣分最重；隱私細分為 `隱私-故意盜賣`（`-25 ~ -35`，累犯無悔改可觸發紅線）與 `隱私-資安疏失`（`-12 ~ -20`，近 5 年累計達 5 次觸發紅線）；高層行為細分為 `詐欺與盜用`、`重大犯罪與包庇`、`打壓與濫訴`、`性騷與霸凌`、`爭議言論`（純言論爭議**絕不觸發紅線**且可自行調為 `0`）；一般勞資爭議基準分較低（`-5 ~ -10`）。 |
| **純被害主動補救 ＆ 供應鏈外洩區分（91APP 類事件）** | 遭零日漏洞等高階攻擊且無明顯疏失、第一時間主動通報並補償者，**不計入 `隱私-資安疏失`**，改列 `危機處理正面`（`+3 ~ +8`）。若為委外／SaaS 平台出包，源頭系統商歸類 `隱私-資安疏失`；**受波及之委託品牌**不計資安紅線，改依後續公告與通知會員態度評 `危機處理正面`（`+3 ~ +8`）或 `危機處理負面`（`-15 ~ -20`）。 |
| **基準分 60 ＋ 普世時間衰減（原諒機制）** | `0～3 年 1.0x`、`4～7 年 0.6x`、`超過 7 年 0.3x`（可切 `STRICT` 永久 `1.0x`）。**累犯不打折**：負面類別若近 3 年內有同類再犯，舊案強制回 `1.0x`；正面類別照常衰減。 |
| **食安三分類 ＋ 留校察看（`PROBATION`）** | `食安-明知故意`（`-30 ~ -40`）不分年份累計達 **2 次**觸發紅線；`食安-監督不周`（`-15 ~ -22`）改為**近 5 年內累計達 5 次**觸發黑名單。曾觸紅線但近 5 年無重大負面者轉為 **`PROBATION`（留校察看）**持續觀察。 |
| **未被踢爆之主動召回 → 小加分** | 企業自主檢驗異常並在曝光前主動預防性下架，**不計入食安違規次數**（`Is_Food_Safety = FALSE`），反而給予 `危機處理正面` 小加分（`+3 ~ +8`），鼓勵誠實品管。 |
| **「對客戶好」權重顯著大於「公益回饋」** | `對客戶好`（`+15 ~ +25`，如高齡友善門市、AI 食安預警）直接造福本業消費者；純 `公益回饋`（`+2 ~ +5`）僅限對無關第三人捐款，避免企業用公關捐款洗白本業瑕疵。 |
| **法規強制環保／商業行銷一律不計分** | `自願環保`（`+5 ~ +10`）僅限政府法規無強制要求的自發投入；法定限塑、例行合規或商業聯名行銷一律跳過。 |
| **集團連坐過濾 ＋ 累計事件數對照** | 同 `Parent_Group` 只要有任一品牌觸發黑名單，該集團其餘品牌不得進入超亮名單；總分旁並列顯示 `分數（累計 X 筆事件）`，區分「少新聞維持 60 分」與「高曝光正負抵銷 60 分」。 |

---

## 二、Google 試算表 4 個分頁用途說明

直接開一個**全新的空白 Google 試算表**即可，首次執行時系統會自動建立以下 4 個分頁與表頭（無須手動建表）：

| 分頁名稱 | 用途說明 | 主要欄位與日常操作 |
|---|---|---|
| `Brands` | 品牌總覽與狀態機 | 記錄品牌名稱、關鍵字、分類、母集團、關聯子公司、語系、`Status`（`PENDING_BACKFILL` / `MONITORING`）、總分與紅線狀態。日後在私人 GAS 網頁**只填品牌名稱**按新增，AI 會於下次執行時自動補齊其餘欄位並完成歷史回補。 |
| `Events` | 品牌歷史計分事件明細 | 記錄每筆經 AI 判讀並雙層去重後的事件（原始分、類別、事件摘要、處理態度、原始新聞連結）。 |
| `Unlisted_Alerts` | 名單外重大突發警報 | 掃描台灣近 48 小時重大食安／個資／企業醜聞，內建 `Source_URL` ＋同年份同品牌關鍵詞指紋防洗版去重；在 GAS 網頁點「＋ 納入監督」即可一鍵加入追蹤。 |
| `Weights` | 個人化類別權重倍率 | 記錄各類別 `Multiplier`（預設皆為 `1.0`）；可直接在 GAS 網頁拉滑桿按「儲存並重算」，或改完試算表後到 GitHub Actions 點 `recalculate` 零額度重算。 |

---

## 三、4 步驟複製成你自己的私人系統（免費 `FREE` 模式免綁卡）

### 步驟 1：建立你自己的 **Private Repo**（⚠️ 請用 `Use this template`，不要用普通 Fork）
- 點擊本頁右上角綠色 **`Use this template` → `Create a new repository`**。
- 將可見度選為 **`Private`**（這樣你自己的品牌名單與 JSON 備份才不會公開在網路上）。

### 步驟 2：建立空白 Google 試算表與兩把免費金鑰
1. **空白 Google 試算表**：新建一張空白試算表，複製網址中 `/d/` 與 `/edit` 中間的 **`SPREADSHEET_ID`**。
2. **Google Service Account**：至 Google Cloud Console 啟用 **Google Sheets API** → 建立 Service Account → 下載 JSON 金鑰，並將裡面的 `client_email` 加入該試算表的「**編輯者**」權限。
3. **免費 Gemini API Key**：前往 [Google AI Studio](https://aistudio.google.com/) 取得免費 API Key（系統會動態查詢 `/v1beta/models` 自動挑選最新可用 `flash` 文字模型並輪巡容錯，免手動改模型版本）。

### 步驟 3：設定 GitHub Secrets（僅 3 個必填，免設 Gmail 即可跑！）
進入你新建的 Private Repo：**Settings → Secrets and variables → Actions → Secrets**：
- `GEMINI_API_KEY`：你的 Gemini API Key
- `GOOGLE_SERVICE_ACCOUNT_JSON`：Service Account 完整 JSON 內容
- `SPREADSHEET_ID`：空白 Google 試算表 ID

> 💡 **選填功能（都在 `Variables` 分頁設定，不是 `Secrets`）**：
> - `TIER_MODE`：未設定預設 `FREE`（免費省額度）；若綁定付費抵用金可設 `PRO` 或 `AUTO`（`PRO` 會額外啟用早年區間深化回補，遇連續 `429` 或額度異常自動降級回 `FREE`）。
> - `TIME_DECAY_MODE`：預設 `STANDARD`（普世時間衰減＋累犯不打折＋留校察看）；若偏好永久不打折可設 `STRICT`。
> - `ENABLE_EMAIL`：公開範本預設 `false`（免設 Gmail 帳密，直接看 GAS 私人網頁最輕鬆）；若也想收日報／週六電子報，再設 `ENABLE_EMAIL=true` 並於 `Secrets` 補上 `GMAIL_USER`、`GMAIL_APP_PASSWORD`、`RECIPIENT_EMAIL`。
> - 🔍 **十年體檢工具**：內建 [`docs/deep_research_prompt.md`](docs/deep_research_prompt.md)，搭配 GAS 網頁「📥 匯入 Deep Research」分頁可一次補齊多個老牌企業 10～15 年歷史並自動去重重算。

### 步驟 4：部署你專屬的私人網頁後台（GAS Web App）
1. 在你的 Private Repo 到 **Actions → Daily Brand Behavior Radar → Run workflow** 手動跑一次（系統會自動建好 4 個試算表分頁）。
2. 打開你的 Google 試算表，依照 [`gas/DEPLOY.md`](gas/DEPLOY.md) 從「擴充功能 → Apps Script」貼入 `appsscript.json`、`Code.gs`、`Index.html`，部署為 **網頁應用程式（誰可以存取：只有我自己 `MYSELF`）**。
3. 完成！之後打開你的專屬 GAS 網址就能看名單、拉權重滑桿即時重算，並**只要輸入品牌名稱**就能新增追蹤品牌（手機可用 iOS「捷徑」或 Android Shortcut Maker 自訂漂亮桌面圖示）。
