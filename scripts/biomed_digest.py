"""生醫趨勢日報：期刊／預印本／官方機構／新聞 RSS → Gemini 依固定格式撰寫 → LINE 推播。

和全球趨勢日報共用同一組 GitHub Secrets（GEMINI_API_KEY、GEMINI_MODEL、
LINE_CHANNEL_ACCESS_TOKEN、LINE_USER_ID），也共用 digest.py 的 Gemini 與 LINE 函式。
DRY_RUN=1 時只產生日報、不推 LINE。
"""

import datetime as dt
import email.utils
import html
import os
import re
import textwrap
import urllib.parse
import xml.etree.ElementTree as ET

from links import shorten_links
from digest import TAIPEI, call_gemini, clean_markdown, fetch_url, send_line

# kind：journal＝期刊（同儕審查）、preprint＝預印本（未經同儕審查）、
#       official＝官方機構公告、news＝新聞報導
# max_age：只收幾天內的項目（抓不到日期的項目照收）
FEEDS = [
    {"name": "Nature", "kind": "journal", "url": "https://www.nature.com/nature.rss", "max_age": 10},
    {"name": "Nature Medicine", "kind": "journal", "url": "https://www.nature.com/nm.rss", "max_age": 14},
    {"name": "Nature Biotechnology", "kind": "journal", "url": "https://www.nature.com/nbt.rss", "max_age": 14},
    {"name": "Science", "kind": "journal", "url": "https://www.science.org/action/showFeed?type=etoc&feed=rss&jc=science", "max_age": 10},
    {"name": "Cell", "kind": "journal", "url": "https://www.cell.com/cell/inpress.rss", "max_age": 14},
    {"name": "NEJM", "kind": "journal", "url": "https://www.nejm.org/action/showFeed?jc=nejm&type=etoc&feed=rss", "max_age": 10},
    {"name": "The Lancet", "kind": "journal", "url": "https://www.thelancet.com/rssfeed/lancet_online.xml", "max_age": 10},
    {"name": "medRxiv", "kind": "preprint", "url": "https://connect.medrxiv.org/medrxiv_xml.php?subject=all", "max_age": 4},
    {"name": "bioRxiv", "kind": "preprint", "url": "https://connect.biorxiv.org/biorxiv_xml.php?subject=all", "max_age": 4},
    {"name": "WHO", "kind": "official", "url": "https://www.who.int/rss-feeds/news-english.xml", "max_age": 7},
    {"name": "U.S. FDA", "kind": "official", "url": "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml", "max_age": 7},
    {"name": "STAT News", "kind": "news", "url": "https://www.statnews.com/feed/", "max_age": 3},
]

GOOGLE_NEWS_QUERIES = [
    ("biotechnology OR biotech OR drug development when:2d", "en"),
    ("clinical trial results OR FDA approval when:2d", "en"),
    ("gene therapy OR CRISPR OR mRNA OR cell therapy when:2d", "en"),
    ("outbreak OR infectious disease OR antimicrobial resistance when:2d", "en"),
    ("diagnostics OR biomarker OR laboratory medicine when:2d", "en"),
    ("生技 OR 新藥 OR 醫療 OR 疾管署 OR 衛福部 when:2d", "zh"),
]

PER_FEED = 8
MAX_ITEMS = 90
SUMMARY_CHARS = 320

KIND_LABEL = {
    "journal": "期刊",
    "preprint": "預印本",
    "official": "官方",
    "news": "新聞",
}


# ---------- 1. 候選項目 ----------

def local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def child_text(el, *names):
    for child in el:
        if local(child.tag) in names:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def entry_link(el):
    for child in el:
        if local(child.tag) != "link":
            continue
        href = child.get("href")
        if href and child.get("rel", "alternate") == "alternate":
            return href.strip()
        if (child.text or "").strip():
            return child.text.strip()
    # RSS 1.0 的 rdf:about 通常就是文章網址
    for key, value in el.attrib.items():
        if local(key) == "about" and value.startswith("http"):
            return value.strip()
    return ""


def parse_date(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return email.utils.parsedate_to_datetime(raw)
    except Exception:
        pass
    try:
        value = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value
    except Exception:
        return None


def strip_html(text):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def parse_feed(xml_bytes):
    """回傳 [{title, url, published(datetime|None), summary, source}]；支援 RSS 2.0、RSS 1.0（RDF）與 Atom。"""
    root = ET.fromstring(xml_bytes)
    entries = [el for el in root.iter() if local(el.tag) in ("item", "entry")]
    out = []
    for el in entries:
        title = strip_html(child_text(el, "title"))
        url = entry_link(el)
        published = parse_date(child_text(el, "pubDate", "date", "published", "updated", "issued"))
        summary = strip_html(child_text(el, "description", "summary", "abstract", "encoded", "content"))
        source = strip_html(child_text(el, "source"))
        if title and url:
            out.append({"title": title, "url": url, "published": published, "summary": summary, "source": source})
    return out


def fmt_date(value):
    return value.astimezone(TAIPEI).strftime("%Y-%m-%d") if value else "日期不明"


def fetch_feed(feed, now):
    cutoff = now - dt.timedelta(days=feed["max_age"])
    items = []
    for entry in parse_feed(fetch_url(feed["url"], timeout=45)):
        if entry["published"] and entry["published"] < cutoff:
            continue
        items.append({
            "title": entry["title"],
            "source": feed["name"],
            "kind": feed["kind"],
            "url": entry["url"],
            "published": fmt_date(entry["published"]),
            "summary": entry["summary"][:SUMMARY_CHARS],
        })
        if len(items) >= PER_FEED:
            break
    return items


def fetch_google_news(query, lang):
    if lang == "zh":
        params = {"q": query, "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"}
    else:
        params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
    items = []
    for entry in parse_feed(fetch_url(url))[:PER_FEED]:
        title, source = entry["title"], entry["source"]
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        items.append({
            "title": title,
            "source": source or "Google News",
            "kind": "news",
            "url": entry["url"],
            "published": fmt_date(entry["published"]),
            "summary": "",
        })
    return items


def collect_items():
    now = dt.datetime.now(dt.timezone.utc)
    groups = []
    for feed in FEEDS:
        try:
            items = fetch_feed(feed, now)
            print(f"{feed['name']}: {len(items)} item(s)")
            groups.append(items)
        except Exception as exc:
            print(f"Feed failed: {feed['name']}: {exc}")
    for query, lang in GOOGLE_NEWS_QUERIES:
        try:
            items = fetch_google_news(query, lang)
            print(f"Google News {query!r}: {len(items)} item(s)")
            groups.append(items)
        except Exception as exc:
            print(f"Google News failed for {query!r}: {exc}")

    # 各來源輪流取，避免候選清單被單一來源塞滿
    seen, out = set(), []
    for rank in range(PER_FEED):
        for items in groups:
            if rank >= len(items):
                continue
            item = items[rank]
            key = re.sub(r"\W+", "", item["title"].lower())
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out[:MAX_ITEMS]


# ---------- 2. 撰寫日報 ----------

FORMAT_SPEC = """
生醫趨勢日報｜{date}

1. <繁體中文標題，一句話點出發現或事件與它的意義>
<一段分析，約 200–300 字：先寫發現了什麼或發生了什麼（候選摘要裡有關鍵數字就寫，例如樣本數、效果大小、核准適應症）；再點出核心概念或機轉；接著寫研究類型與限制（細胞、動物或人體研究，觀察性或隨機對照，樣本大小，是否為預印本），新聞或政策則並列支持與質疑的看法；最後寫對台灣、臨床或醫事檢驗的可能意義（挑真正相關的）。不分小標、不條列，寫成一段連貫的文字。>
類型：<同儕審查論文／預印本（未經同儕審查）／期刊新聞或評論／官方公告／新聞報導，擇一>
原文標題：<原文標題，照抄候選清單>
來源：<來源名稱，照抄候選清單>
URL：<網址，照抄候選清單，不可自行編造>
補充來源標題：<選填，只有同一主題還有另一則候選可佐證時才寫這三行，標題照抄候選清單>
來源：<補充來源的名稱>
URL：<補充來源的網址>

2. ...（同上格式，共 7 則）

今日生醫趨勢判讀
- <跨項目的模式或值得持續追蹤的點>
- ...（共 5 點，每點一句）
""".strip()


def build_prompt(items, date_str):
    lines = []
    for i, x in enumerate(items):
        line = f"[{i+1}] ({KIND_LABEL[x['kind']]}) {x['title']} | {x['source']} | {x['published']} | {x['url']}"
        if x["summary"]:
            line += f"\n    摘要：{x['summary']}"
        lines.append(line)
    template = textwrap.dedent("""
    你是為一位台灣醫學檢驗生物技術系大學生撰寫「生醫趨勢日報」的分析者。今天是 @@DATE@@（台北時間）。

    任務：從下方候選中挑出 7 則真正重要、主題分散的生醫項目，涵蓋前沿研究與產業／公共衛生動態。
    - 至少 3 則是研究（期刊論文或預印本），至少 2 則是新聞或官方公告。
    - 同一個來源（例如同一本期刊）最多選 2 則。
    - 主題分散，例如：分子與細胞生物學、基因與細胞治療、感染與免疫、腫瘤、神經、檢驗診斷與生物標記、新藥與臨床試驗、公共衛生與法規、生技產業；不要全是同一類。
    - 優先選有實質發現或政策影響的項目，避開純人事、財報、促銷與標題黨。

    候選標記說明：
    - (期刊) 來自期刊 RSS，可能是同儕審查論文，也可能是期刊自己的新聞、評論或社論；請依標題與摘要判斷，在「類型」寫清楚。
    - (預印本) 來自 medRxiv／bioRxiv，尚未經同儕審查，分析中務必點明。
    - (官方) 來自 WHO、FDA、NIH 等機構。
    - (新聞) 新聞報導；若報導的是一篇研究，請說明研究發表在哪裡（標題或摘要看得出來時）。

    寫作要求：
    - 全文使用繁體中文（台灣用語），專有名詞第一次出現時附英文原文。
    - 術語要精確：中文全名必須和英文縮寫正確對應（例如 TCR-T 是「T 細胞受體改造 T 細胞」，CAR-T 才是「嵌合抗原受體 T 細胞」），沒把握的譯名就只寫英文；統計寫法要正確（例如信賴區間寫 CI）。
    - 研究設計、樣本數、是否用了動物或人體檢體，只寫候選標題或摘要看得出來的；看不出來就直接寫「從標題與摘要無法確認研究設計」，不可猜測。
    - 不要虛構特定人士或團體的立場；候選資料沒有反方意見時，可以寫你分析出的可能疑慮，但要寫成分析，不要寫成某些人說。
    - 語氣理性、克制，不煽情、不誇大療效，不把相關說成因果，不把動物或細胞結果說成人體療效。
    - 只能使用候選清單中提供的標題、來源與 URL，不可編造任何網址或來源。
    - 數字只寫候選標題或摘要中出現的；不確定就不要寫數字。
    - 「今日生醫趨勢判讀」只能根據你選出的這 7 則來寫，不要提到沒選進來的項目。
    - 不要使用 Markdown（不要 **粗體**、不要 # 標題），因為會直接傳到 LINE。
    - 嚴格依照以下格式輸出，不要加開場白或結尾客套話：

    @@SPEC@@

    候選：
    @@SOURCES@@
    """).strip()
    return (
        template.replace("@@DATE@@", date_str)
        .replace("@@SPEC@@", FORMAT_SPEC.format(date=date_str))
        .replace("@@SOURCES@@", "\n".join(lines))
    )


def normalize(text, date_str):
    """把模型常見的小偏差（半形冒號、半形直線、多一句開場白）修成固定格式。"""
    idx = text.find("生醫趨勢日報")
    if idx > 0:
        text = text[idx:]
    lines = text.split("\n")
    if lines and lines[0].startswith("生醫趨勢日報"):
        lines[0] = f"生醫趨勢日報｜{date_str}"
    text = "\n".join(lines)
    text = re.sub(r"^今日[^\n]{0,8}判讀[：:]?\s*$", "今日生醫趨勢判讀", text, flags=re.M)
    text = re.sub(r"^(URL|網址)\s*[:：]\s*", "URL：", text, flags=re.M)
    text = re.sub(r"^(類型|原文標題|來源|補充來源標題)\s*:\s*", r"\1：", text, flags=re.M)
    return text


def format_problems(text, date_str):
    problems = []
    if not text.startswith(f"生醫趨勢日報｜{date_str}"):
        problems.append(f"header={text[:40]!r}")
    if "今日生醫趨勢判讀" not in text:
        problems.append("missing 今日生醫趨勢判讀")
    urls = len(re.findall(r"^URL：", text, flags=re.M))
    if urls < 5:
        problems.append(f"only {urls} URL lines")
    items = len(re.findall(r"^\d+\.\s", text, flags=re.M))
    if items < 6:
        problems.append(f"only {items} numbered items")
    # 每則的主要來源是緊接在「原文標題」後的那行；同一來源最多 2 則
    sources = re.findall(r"^原文標題：.*\n來源：(.+)$", text, flags=re.M)
    for name in set(sources):
        if sources.count(name) > 2:
            problems.append(f"{sources.count(name)} items from {name}")
    return problems


def generate_digest(items, date_str):
    prompt = build_prompt(items, date_str)
    text = ""
    for attempt in range(3):
        text = normalize(clean_markdown(call_gemini(prompt)), date_str)
        problems = format_problems(text, date_str)
        if not problems:
            return text
        print(f"Digest format check failed (attempt {attempt+1}): {'; '.join(problems)} ({len(text)} chars)")
    print("Warning: sending digest even though format check failed.")
    return text


def main():
    date_str = dt.datetime.now(TAIPEI).strftime("%Y-%m-%d")
    items = collect_items()
    kinds = {k: sum(1 for x in items if x["kind"] == k) for k in KIND_LABEL}
    print(f"Collected {len(items)} candidate items: {kinds}")
    if len(items) < 7:
        raise RuntimeError("Too few biomedical items collected.")

    digest = generate_digest(items, date_str)
    digest = shorten_links(digest)
    with open("biomed_digest.txt", "w", encoding="utf-8") as f:
        f.write(digest + "\n")

    if os.getenv("DRY_RUN", "").strip() in ("1", "true", "yes"):
        print("DRY_RUN: not sending to LINE. Digest preview:\n")
        print(digest)
        return
    send_line(digest)


if __name__ == "__main__":
    main()
