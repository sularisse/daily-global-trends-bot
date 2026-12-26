"""全球趨勢日報：抓 Google News RSS → Gemini 依固定格式撰寫 → LINE Messaging API 推播。

需要的環境變數（放在 GitHub Secrets）：
  GEMINI_API_KEY             必填
  GEMINI_MODEL               選填，預設 gemini-2.5-flash
  LINE_CHANNEL_ACCESS_TOKEN  必填（DRY_RUN=1 時可省略）
  LINE_USER_ID               必填（DRY_RUN=1 時可省略）
  DRY_RUN                    設為 1 時只產生日報、不推 LINE
"""

import datetime as dt
import email.utils
import html
import json
import os
import re
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from links import shorten_links

TAIPEI = dt.timezone(dt.timedelta(hours=8))

RSS_QUERIES = [
    "global economy OR markets OR inflation when:2d",
    "geopolitics OR war OR election OR diplomacy when:2d",
    "artificial intelligence OR technology OR cybersecurity when:2d",
    "climate OR energy OR oil OR renewable when:2d",
    "health OR science OR outbreak OR space when:2d",
    "supply chain OR semiconductor OR critical minerals when:2d",
]

DEFAULT_MODEL = "gemini-2.5-flash"
LINE_TEXT_LIMIT = 4800      # LINE 單則文字上限 5000 字，留一點空間給分頁標記
LINE_MAX_BUBBLES = 5        # 一次 push 最多 5 則；同一次 push 只算 1 則額度


def require_env(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required secret/env: {name}")
    return value


def fetch_url(url, data=None, headers=None, timeout=60):
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "Mozilla/5.0 daily-global-trends-bot", **(headers or {})},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return res.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        # 不印出 URL 的 query，避免任何金鑰出現在 log
        safe_url = url.split("?")[0]
        raise RuntimeError(f"HTTP {exc.code} from {safe_url}: {body[:800]}") from exc


# ---------- 1. 新聞候選 ----------

def fetch_google_news(query):
    params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
    root = ET.fromstring(fetch_url(url))
    items = []
    for item in root.findall("./channel/item")[:12]:
        title = html.unescape((item.findtext("title") or "").strip())
        link = (item.findtext("link") or "").strip()
        source = (item.findtext("source") or "").strip()
        pub_raw = item.findtext("pubDate") or ""
        published = pub_raw
        try:
            if pub_raw:
                published = email.utils.parsedate_to_datetime(pub_raw).astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
        # Google News 標題常是「標題 - 來源」，把來源拿掉
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        if title and link:
            items.append({"title": title, "source": source, "url": link, "published": published})
    return items


def collect_items():
    seen, out = set(), []
    for query in RSS_QUERIES:
        try:
            items = fetch_google_news(query)
        except Exception as exc:
            print(f"RSS fetch failed for {query!r}: {exc}")
            continue
        for item in items:
            key = item["title"].lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out[:60]


# ---------- 2. 撰寫日報 ----------

FORMAT_SPEC = """
全球趨勢日報｜{date}

1. <繁體中文標題，一句話點出事件與它的意義>
<一段分析，約 200–300 字：先寫發生了什麼（有數字就寫數字）；再點出核心概念或事件本質；接著並列樂觀／支持者與懷疑／反方的看法；最後寫對台灣的可能影響（能源、供應鏈、產業、金融、政策等，挑真正相關的）。不分小標、不條列，寫成一段連貫的文字。>
原文標題：<英文或原文標題，照抄候選清單>
來源：<媒體名稱，照抄候選清單>
URL：<網址，照抄候選清單，不可自行編造>
補充來源標題：<選填，只有同一事件還有另一則候選新聞可佐證時才寫這三行，標題照抄候選清單>
來源：<補充來源的媒體名稱>
URL：<補充來源的網址>

2. ...（同上格式，共 7 則）

今日全球趨勢判讀
- <跨事件的模式或值得持續追蹤的點>
- ...（共 5 點，每點一句）
""".strip()


def build_prompt(items, date_str):
    source_lines = "\n".join(
        f"[{i+1}] {x['title']} | {x['source']} | {x['published']} | {x['url']}"
        for i, x in enumerate(items)
    )
    template = textwrap.dedent("""
    你是為一位台灣讀者撰寫「全球趨勢日報」的分析者。今天是 @@DATE@@（台北時間）。

    任務：從下方新聞候選中，挑出 7 則真正重要、主題分散的全球趨勢（地緣政治、經濟金融、能源、科技與 AI、氣候、公共衛生、供應鏈等，不要全是同一類，也不要只寫台灣或只寫 AI）。優先選可信、近期、具國際影響的報導，避免重複與標題黨。

    寫作要求：
    - 全文使用繁體中文（台灣用語）；外文報導請自然翻譯摘要，原文標題保留原文。
    - 語氣理性、克制，不煽情、不下價值判斷，重在說清楚事件、概念與正反觀點。
    - 只能使用候選清單中提供的標題、來源與 URL，不可編造任何網址或來源。
    - 數字只寫候選標題中出現、或你非常確定的公開數字；不確定就不要寫數字。
    - 不要使用 Markdown（不要 **粗體**、不要 # 標題），因為會直接傳到 LINE。
    - 嚴格依照以下格式輸出，不要加開場白或結尾客套話：

    @@SPEC@@

    新聞候選：
    @@SOURCES@@
    """).strip()
    return (
        template.replace("@@DATE@@", date_str)
        .replace("@@SPEC@@", FORMAT_SPEC.format(date=date_str))
        .replace("@@SOURCES@@", source_lines)
    )


def call_gemini(prompt):
    api_key = require_env("GEMINI_API_KEY")
    model = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    print(f"Using Gemini model: {model}")

    def model_url(name):
        return (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            + urllib.parse.quote(name, safe="")
            + ":generateContent"
        )

    url = model_url(model)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            # 舊版設 5000，2.5 系列的「思考」也吃這個額度，日報容易被截斷或整份空白
            "maxOutputTokens": 16384,
        },
    }
    last_exc = None
    for attempt in range(4):
        try:
            raw = fetch_url(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                timeout=180,
            )
            data = json.loads(raw.decode("utf-8"))
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Gemini returned no candidates: " + json.dumps(data, ensure_ascii=False)[:800])
            cand = candidates[0]
            parts = cand.get("content", {}).get("parts", [])
            text = "\n".join(p.get("text", "") for p in parts if p.get("text") and not p.get("thought")).strip()
            if not text:
                raise RuntimeError(f"Gemini returned no text (finishReason={cand.get('finishReason')})")
            if cand.get("finishReason") not in (None, "STOP"):
                print(f"Warning: Gemini finishReason={cand.get('finishReason')}")
            return text
        except Exception as exc:
            last_exc = exc
            # GEMINI_MODEL 若填了已下架或打錯的型號，自動改用預設型號
            if model != DEFAULT_MODEL and ("HTTP 404" in str(exc) or "HTTP 400" in str(exc)):
                print(f"Model {model!r} rejected; falling back to {DEFAULT_MODEL}")
                model = DEFAULT_MODEL
                url = model_url(model)
                continue
            wait = 20 * (attempt + 1)
            print(f"Gemini attempt {attempt+1} failed: {exc}; retry in {wait}s")
            time.sleep(wait)
    raise last_exc


def clean_markdown(text):
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    text = re.sub(r"^\*\s+", "- ", text, flags=re.M)
    text = text.replace("```", "")
    return text.strip()


def looks_valid(text, date_str):
    return (
        text.startswith(f"全球趨勢日報｜{date_str}")
        and "今日全球趨勢判讀" in text
        and len(re.findall(r"^URL：", text, flags=re.M)) >= 5
    )


def generate_digest(items, date_str):
    prompt = build_prompt(items, date_str)
    text = ""
    for attempt in range(2):
        text = clean_markdown(call_gemini(prompt))
        if not text.startswith("全球趨勢日報"):
            # 模型偶爾會多一句開場白，從標頭開始截
            idx = text.find("全球趨勢日報")
            if idx > 0:
                text = text[idx:]
        if looks_valid(text, date_str):
            return text
        print(f"Digest format check failed (attempt {attempt+1}); regenerating.")
    print("Warning: sending digest even though format check failed.")
    return text


# ---------- 3. LINE 推播 ----------

def split_for_line(text, limit=LINE_TEXT_LIMIT):
    """以「段落」為單位切，盡量讓每則新聞完整留在同一則訊息裡。"""
    if len(text) <= limit:
        return [text]
    blocks = re.split(r"\n\s*\n", text)
    chunks, current = [], ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(block) > limit:  # 單一段落就超長時硬切
            chunks.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        chunks.append(current)
    return chunks


def send_line(text):
    token = require_env("LINE_CHANNEL_ACCESS_TOKEN")
    user_id = require_env("LINE_USER_ID")
    chunks = split_for_line(text)
    if len(chunks) > LINE_MAX_BUBBLES:
        # 理論上 7 則日報不會超過 5 × 4800 字；真的超過就把尾端併到最後一則再截
        head = chunks[: LINE_MAX_BUBBLES - 1]
        tail = "\n\n".join(chunks[LINE_MAX_BUBBLES - 1 :])[: LINE_TEXT_LIMIT - 20] + "\n…（內容過長已截斷）"
        chunks = head + [tail]
    total = len(chunks)
    messages = [
        {"type": "text", "text": c if total == 1 else f"{c}\n\n（{i}/{total}）"}
        for i, c in enumerate(chunks, start=1)
    ]
    body = json.dumps({"to": user_id, "messages": messages}, ensure_ascii=False).encode("utf-8")
    fetch_url(
        "https://api.line.me/v2/bot/message/push",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    print(f"LINE push OK ({total} bubble(s), {len(text)} chars).")


def main():
    date_str = dt.datetime.now(TAIPEI).strftime("%Y-%m-%d")
    items = collect_items()
    print(f"Collected {len(items)} candidate items.")
    if not items:
        raise RuntimeError("No news items collected from Google News RSS.")

    digest = generate_digest(items, date_str)
    digest = shorten_links(digest)
    with open("digest.txt", "w", encoding="utf-8") as f:
        f.write(digest + "\n")

    if os.getenv("DRY_RUN", "").strip() in ("1", "true", "yes"):
        print("DRY_RUN: not sending to LINE. Digest preview:\n")
        print(digest)
        return
    send_line(digest)


if __name__ == "__main__":
    main()
