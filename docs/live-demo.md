# Live Demo 操作指南

## 先展示即時比價

獨立的 **Live Prices — Manual Gmail Demo** 由人工觸發。每次會向 Amazon、Walmart 和 Best Buy 查詢 Sony WH-1000XM5 黑色款，產生價格、庫存、來源連結與缺漏清單。不呼叫 LLM 或 Google Sheets。dryRun 只控制交付，仍會連到商品網站。

在專案根目錄使用 Docker Compose 2.24 以上。若本機已有同 ID 的自訂工作流程，先匯出備份，匯入會更新該流程。

```powershell
docker compose up -d --build n8n
docker compose exec n8n n8n import:workflow --input=/opt/competitive-intelligence/n8n/workflows/competitive-intelligence-live-prices.json
docker compose restart n8n
```

1. 開啟 [本機 n8n](http://localhost:5678)，進入 Live Prices — Manual Gmail Demo。先保持 dryRun=true、sendEmail=false，按 Execute Workflow。
2. 在 Price Summary 檢查 prices、unavailable、email_content.html 與 emailSent=false。每項商品至少有兩家有效報價時為 comparison。只有單站報價或部分商品不足兩站時為 partial，預設僅預覽，另開 allowPartialEmail 才能寄送。全無有效價格時流程中止並逐站說明原因。無法取得的價格不會以 fixture 代替。
3. 要寄測試信時，在 Optional Gmail Send 選擇自己的 Gmail OAuth2 credential。於 Select Demo Options 設 recipient 為自己的信箱、sendEmail=true、dryRun=false。如需允許 partial 報告寄送，另外設 allowPartialEmail=true。再次執行會重新抓取，沒有有效價格時不寄送。檢查 Gmail 節點回傳的訊息 ID 和收件匣，deliveryStatus=accepted 且有 gmailMessageId 代表 Gmail 已接受，請另外確認收件匣。展示後恢復 dryRun=true、sendEmail=false、allowPartialEmail=false。
4. 重新執行會再次寄信。請勿提交帶有憑證或收件人的工作流程匯出檔。

也可在已安裝專案的 Python 3.12 環境執行 `python -m competitive_intelligence.price_alert`，只輸出 JSON。商品頁、比對字串及示範自有價格由 [products.live.json](../config/products.live.json) 控制。頁面價格受地區、賣家、時間與快取影響，不代表結帳價。遇到拒絕存取、驗證頁或缺少價格時請檢查來源，不要繞過網站限制。

## 完整分析與六張表

依 [原 Demo 操作指南](demo-runbook.md) 匯入更新後的 processing、sheets 和 demo，發布 processing，使用 Sheets 前也要發布 sheets。原流程仍預設離線。首次驗收維持 dryRun=true，先關閉 writeSheets 和 sendEmail。

| Select Demo Options | 行為 |
|---|---|
| fixtureMode=true | 本地商品與評論 |
| fixtureMode=false | 直接擷取三家商品頁，使用同一次 Amazon 回應中的公開英文評論 |
| mockLlm=true | 本機確定性分析 |
| mockLlm=false | 將資料傳給設定的服務，可能計費。dryRun 不阻擋模型呼叫 |

完整 Live 流程要求三家都有有效的商品、價格及庫存，並且有足夠的 Amazon 評論產生 Comment。頁面評論未必是全站最新評論。任一來源失敗時停止，改用上述獨立即時比價展示。Live 或外部模型執行輸出在 output/n8n/runs/子流程執行ID/，包含清理後的頁面及評論，僅供本機使用，展示後清理。

使用支援 Chat Completions JSON object 的 HTTPS 服務時，於專案根目錄建立僅供本機使用的 .env.live，設定 LLM_PROVIDER=chat-completions、LLM_API_URL（完整端點）、LLM_MODEL、LLM_API_KEY，然後執行 `docker compose up -d --force-recreate n8n`。只在信任的本機 n8n 配置金鑰，具有 Execute Command 權限的人可讀取程序環境。CI 與 n8n-smoke 不載入此檔。

正式交付前請在副本驗證六張表與表頭。於 Sheets 子流程綁定 Google Sheets OAuth2，父流程填 sheetUrl、writeSheets=true、dryRun=false。先關閉寄送，成功後再綁定父流程 Gmail。六張表為依序 append，沒有跨表交易，部分失敗時請先對帳再重跑。未啟用排程。


## 擷取診斷與動態頁面

更新舊版時請重新建置並重新匯入 Live Prices，舊版的 Review Price Report 會拒絕單一報價。若已自訂 Gmail，先匯出本機備份，匯入後確認憑證綁定。不要把備份提交至 Git。

- Price Summary 的 diagnostics 逐站列出來源、方法、結果及失敗原因。verified 為價格與庫存皆有效，price_only 表示有價格但庫存為 unknown，不推定有貨。stock_only 留在獨立清單，排除於比價之外，unavailable 表示無法使用。
- 缺少型號或顏色驗證、真人驗證頁及逾時都不當成正常報價。僅 HTTP 逾時會重試一次。價格依商品分組，單站結果不宣稱跨站最低價。
- 預設 n8n 容器使用直接 HTTP。完整六張表流程仍使用嚴格的價格及庫存契約，不寫入未知庫存。

選用的 Playwright 介面供主機 Python 3.12 CLI 測試。在專案根目錄執行以下 PowerShell 指令，不會寄信或寫表。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[browser]"
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m competitive_intelligence.price_alert --browser
```

只有 HTTP 成功但缺少商品名稱或同時缺少價格與庫存時才嘗試動態渲染。偵測到真人驗證、拒絕存取或逾時時不切換瀏覽器。已有有效價格但缺少庫存的頁面不重抓。瀏覽器輸出供 CLI 檢視，不自動傳給 n8n。
