import urllib.parse
from typing import Dict, List
import feedparser
import requests


def _fetch_google_news_rss(
    query: str,
    lang_region: str,
    max_items: int = 8,
    timeout: int = 12,
) -> List[Dict]:
    if lang_region == "ja":
        hl, gl, ceid = "ja", "JP", "JP:ja"
    elif lang_region == "en-US":
        hl, gl, ceid = "en-US", "US", "US:en"
    else:
        hl, gl, ceid = "zh-TW", "TW", "TW:zh-Hant"

    encoded = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded}&hl={hl}&gl={gl}&ceid={ceid}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "BrandBehaviorRadar/1.0"},
            timeout=timeout,
        )
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
    except requests.RequestException as exc:
        print(f"[NewsFetcher] ⚠️ RSS 抓取逾時或失敗 ({lang_region}, query={query[:30]}): {exc}")
        return []
    except Exception as exc:
        print(f"[NewsFetcher] ⚠️ RSS 解析異常 ({lang_region}, query={query[:30]}): {exc}")
        return []
    results = []
    for entry in feed.entries[:max_items]:
        source_name = ""
        if hasattr(entry, "source") and isinstance(entry.source, dict):
            source_name = entry.source.get("title", "")
        results.append(
            {
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": entry.get("published", ""),
                "source": source_name or "Google News",
                "lang": lang_region,
            }
        )
    return results


def _interleave_buckets(buckets: List[List[Dict]]) -> List[Dict]:
    """將不同時期與主題的查詢結果交錯排列，避免早年陳年新聞被近 1~3 年新聞擠出上限視窗。"""
    merged: List[Dict] = []
    max_len = max((len(b) for b in buckets), default=0)
    for idx in range(max_len):
        for bucket in buckets:
            if idx < len(bucket):
                merged.append(bucket[idx])
    return merged


def fetch_backfill_news(
    brand_row: Dict,
    max_items_per_query: int = 10,
    deep_backfill: bool = False,
) -> List[Dict]:
    """針對待回補品牌，抓取歷史正負面代表事件新聞（支援中文/日文/英文；PRO 啟用早年區間深化查詢）。"""
    keywords = [k.strip() for k in brand_row.get("Search_Keywords", "").split(",") if k.strip()]
    langs = [l.strip() for l in brand_row.get("Lang", "zh-TW").split(",") if l.strip()]
    all_items: List[Dict] = []
    buckets: List[List[Dict]] = []

    for lang in langs:
        kw = keywords[0] if lang == "zh-TW" else (keywords[-1] if len(keywords) > 1 else keywords[0])
        if lang == "ja":
            queries = [
                f"{kw} 不祥事 OR 自主回収 OR 行政処分",
                f"{kw} 炎上 OR 謝罪 OR 消費者",
            ]
            if deep_backfill:
                queries.extend([
                    f"{kw} (不祥事 OR 偽装 OR 行政処分 OR 回収) after:2010-01-01 before:2022-01-01",
                    f"{kw} (自主回収 OR 品質向上 OR 環境配慮 OR 社会貢献)",
                ])
        elif lang == "en-US":
            queries = [
                f"{kw} scandal OR privacy OR fine OR lawsuit",
                f"{kw} apology OR controversy",
            ]
            if deep_backfill:
                queries.extend([
                    f"{kw} (scandal OR recall OR fine OR breach) after:2010-01-01 before:2022-01-01",
                    f"{kw} (proactive recall OR consumer safety OR voluntary sustainability)",
                ])
        else:
            queries = [
                f"{kw} 食安 OR 下架 OR 裁罰 OR 爭議 OR 道歉",
                f"{kw} 過期 OR 黑心 OR 違規 OR 回收 OR 檢驗",
                f"{kw} 退換貨 OR 補償 OR 良心 OR 永續",
            ]
            if deep_backfill:
                queries.extend([
                    f"{kw} (食安 OR 黑心 OR 過期 OR 裁罰 OR 爭議 OR 下架) after:2010-01-01 before:2019-01-01",
                    f"{kw} (食安 OR 違規 OR 個資 OR 裁罰 OR 爭議 OR 道歉) after:2019-01-01 before:2024-01-01",
                    f"{kw} (友善 OR 預警 OR 主動下架 OR 主動召回 OR 自願環保 OR 公益捐款)",
                ])

        for q in queries:
            fetched = _fetch_google_news_rss(q, lang, max_items=max_items_per_query)
            if deep_backfill:
                buckets.append(fetched)
            else:
                all_items.extend(fetched)

    if deep_backfill:
        all_items = _interleave_buckets(buckets)

    return _dedupe_by_link(all_items)



def fetch_recent_news(brand_row: Dict, hours: int = 48, max_items_per_query: int = 5) -> List[Dict]:
    """抓取過去 48 小時內的新聞事件。"""
    keywords = [k.strip() for k in brand_row.get("Search_Keywords", "").split(",") if k.strip()]
    langs = [l.strip() for l in brand_row.get("Lang", "zh-TW").split(",") if l.strip()]
    all_items: List[Dict] = []

    for lang in langs:
        kw = keywords[0] if lang == "zh-TW" else (keywords[-1] if len(keywords) > 1 else keywords[0])
        q = f"{kw} when:2d"
        for item in _fetch_google_news_rss(q, lang, max_items=max_items_per_query):
            all_items.append(item)

    return _dedupe_by_link(all_items)


def fetch_unlisted_major_news() -> List[Dict]:
    """掃描台灣近期重大食安、個資或企業醜聞（名單外警報）。"""
    queries = [
        "台灣 食安 下架 重罰 when:2d",
        "台灣 個資外洩 裁罰 企業 道歉 when:2d",
    ]
    all_items: List[Dict] = []
    for q in queries:
        all_items.extend(_fetch_google_news_rss(q, "zh-TW", max_items=6))
    return _dedupe_by_link(all_items)


def _dedupe_by_link(items: List[Dict]) -> List[Dict]:
    seen = set()
    unique = []
    for it in items:
        link = it.get("link", "")
        if link and link not in seen:
            seen.add(link)
            unique.append(it)
    return unique
