"""把日報裡的長網址換成短一點、可直接點開的原文網址。

- Google 新聞的轉址連結（news.google.com/rss/articles/…，常常 300 字以上）→ 解回原媒體網址
- 拿掉 utm_*、fbclid 等追蹤參數與 # 後面的錨點
任何一步失敗都保留原本的網址，確保連結一定點得開。
"""

import json
import re
import time
import urllib.parse
import urllib.request

GN_PREFIX = re.compile(r"^https://news\.google\.com/(?:rss/)?articles/([A-Za-z0-9_\-]+)")
URL_LINE = re.compile(r"^(URL：\s*)(https?://\S+)", re.M)
TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|ocid|cmpid|smid|sref|taid|guccounter|guce_.*|_ga|ref|rss|feed|oc)$", re.I)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _get(url, data=None, headers=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read().decode("utf-8", errors="replace")


def decode_google_news(url):
    m = GN_PREFIX.match(url)
    if not m:
        return url
    art_id = m.group(1)
    page = _get(f"https://news.google.com/rss/articles/{art_id}")
    sig = re.search(r'data-n-a-sg="([^"]+)"', page)
    ts = re.search(r'data-n-a-ts="([^"]+)"', page)
    if not (sig and ts):
        raise RuntimeError("signature not found")
    inner = (
        '["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
        '"X","X",1,[1,1,1],1,1,null,0,0,null,0],'
        f'"{art_id}",{ts.group(1)},"{sig.group(1)}"]'
    )
    body = urllib.parse.urlencode({"f.req": json.dumps([[["Fbv4je", inner]]])}).encode()
    raw = _get(
        "https://news.google.com/_/DotsSplashUi/data/batchexecute",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
    )
    payload = json.loads(raw.split("\n\n", 1)[1])[:-2]
    real = json.loads(payload[0][2])[1]
    if not real.startswith("http"):
        raise RuntimeError("unexpected decode result")
    return real


def strip_tracking(url):
    try:
        parts = urllib.parse.urlsplit(url)
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(k)]
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), ""))
    except Exception:
        return url


def shorten_url(url, cache):
    if url in cache:
        return cache[url]
    out = url
    for attempt in range(2):
        try:
            out = decode_google_news(url)
            break
        except Exception as exc:
            if attempt:
                print(f"Link decode failed, keeping Google News link: {exc}")
            else:
                time.sleep(3)
    out = strip_tracking(out)
    cache[url] = out
    return out


def shorten_links(text):
    cache = {}
    new = URL_LINE.sub(lambda m: m.group(1) + shorten_url(m.group(2), cache), text)
    if cache:
        before = sum(len(k) for k in cache)
        after = sum(len(v) for v in cache.values())
        print(f"Shortened {len(cache)} link(s): {before} -> {after} chars total")
    return new
