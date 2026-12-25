# 全球趨勢日報＋生醫趨勢日報 LINE 推播

GitHub Actions 每天台灣時間早上約 8:00 自動執行：

1. 從 Google News RSS 抓近兩天的國際新聞候選。
2. 用 Gemini 依固定格式寫成繁體中文「全球趨勢日報」（7 則分析＋「今日全球趨勢判讀」5 點）。
3. 用 LINE Messaging API 推播給你自己。
4. 同一次執行接著產生「生醫趨勢日報」：從 Nature、Nature Medicine、Nature Biotechnology、Science、Cell、NEJM、The Lancet、medRxiv／bioRxiv、WHO、FDA、NIH、STAT News 的 RSS 和 Google News 生醫新聞挑 7 則（研究與新聞混合，標明同儕審查或預印本），再推一次 LINE。

程式在 `scripts/digest.py`（全球）和 `scripts/biomed_digest.py`（生醫），排程在 `.github/workflows/daily-global-trends.yml`。

## 需要的 GitHub Secrets

`Settings` → `Secrets and variables` → `Actions` → `New repository secret`：

| 名稱 | 說明 |
| --- | --- |
| `GEMINI_API_KEY` | Google AI Studio 的 API key |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE Developers → 你的 Messaging API channel → Messaging API 分頁 → Channel access token (long-lived) |
| `LINE_USER_ID` | LINE Developers → 同一個 channel → Basic settings 分頁最下方的 Your user ID（U 開頭） |
| `GEMINI_MODEL`（選填） | 預設 `gemini-2.5-flash` |

記得用手機 LINE 把這個官方帳號加為好友，否則推播會失敗。

## 測試

到 `Actions` → `Daily Global Trends LINE Digest` → `Run workflow`：

- 勾選「只產生日報、不推 LINE」：只在 log 和 artifact 裡看到日報。
- 不勾：直接推到 LINE。
- 「要跑哪一份」選 `global` 或 `biomed` 可只跑其中一份；排程時兩份都跑。

## 額度

LINE 免費方案每月 200 則推播。程式會把一天的日報合併成一次 push（最多 5 個訊息泡泡），只算 1 則。兩份日報每天各推一次，一個月約 62 則。
