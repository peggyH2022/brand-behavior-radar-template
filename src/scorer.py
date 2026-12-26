from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Set
from gemini_client import GeminiClient

TZ_TAIPEI = timezone(timedelta(hours=8))
UNLISTED_COOLDOWN_DAYS = 14

SCORING_RULES_PROMPT = """
請根據以下「品牌價值評分卡」規則，從提供的新聞清單中篩選出真正值得計分的企業或創始人重大行為事件：

【核心原則與排除條件（不符合一律跳過）】
1. 消費者沒有反制手段的領域權重最高；勞資爭議權重較低；陳年舊聞仍須如實收錄（後續系統會依普世時間衰減與累犯不打折規則自動計分）。
2. 每則事件必須來自下方「真實新聞清單」，嚴禁捏造年份或 URL。
3. 嚴格防重複：同一品牌在同一年份爆發的「同一場事件」（包含首次揭露、後續記者會、道歉聲明、調查進度更新等不同日期或不同媒體報導），必須合併或跳過，只算一次！
4. 嚴格區分「發生了什麼事」與「後續處理態度」：若僅口頭道歉卻一犯再犯，視為無實質悔改。
5. 食安與召回事件必須嚴格區分三種情形：
   - 【自主品管／主動召回（未被踢爆）】：企業自行檢出異常，在媒體曝光或主管機關勒令前即主動通報、預防性下架或召回。此類「不可」歸類為食安-監督不周，也不計入食安紅線次數（is_food_safety 設為 false），請直接歸類為「危機處理正面」，給予小加分（+3 ~ +8）。
   - 【被踢爆／明知故意】：公司/主管明知有問題、過期或造假仍繼續出貨、改標或隱匿 →「食安-明知故意」（is_food_safety 設為 true）。
   - 【被踢爆／監督不周】：經媒體踢爆或主管機關檢驗出問題，原因為上游供應商造假/污染或把關不周 →「食安-監督不周」（is_food_safety 設為 true）。
6. 已被踢爆的案件，須一併檢視「召回與處理速度」：
   - 召回迅速、坦誠公開並提供阿莎力賠償與制度修正 → 歸類或加記「危機處理正面」（+5 ~ +10）。
   - 做事拖拖拉拉、推卸責任、提告吹哨者、等到輿論延燒才被迫下架 → 歸類或加記「危機處理負面」（-15 ~ -20）。
7. 個資外洩與資安事件必須嚴格區分四種情形：
   - 【故意盜賣】：企業主動販售個資、未經同意盜用用戶資料、演算法惡意操控或定價詐欺 →「隱私-故意盜賣」（-25 ~ -35；累犯或無實質悔改可設 `trigger_red_flag = true`）。
   - 【資安疏失】：遭駭客攻擊導致個資外洩，但經查存在明顯基本防護疏失（如明碼存密碼/卡號、舊系統未刪除、已知漏洞不修補）或事後隱匿拖延通報 →「隱私-資安疏失」（-12 ~ -20；近 5 年累計達 5 次觸發紅線）。
   - 【純被害＋迅速主動補救】：遭新型零日漏洞或高階駭客攻擊，本身無重大低級疏失，且第一時間主動通報主管機關與受影響用戶並提供換卡／補償／強化防護 → **不可**歸類為「隱私-資安疏失」（不計入資安紅線），改歸類為「危機處理正面」（+3 ~ +8）或微扣 -3 ~ -5；若事後拖延隱匿則改歸類「隱私-資安疏失」並加記「危機處理負面」。
   - 【供應鏈／委外平台資安外洩（例：91APP 類型事件）】：嚴格區分「源頭系統商」與「被波及委託品牌」：
     * 源頭系統商本身（未修補漏洞、金鑰管理不當之 SaaS／委外平台業者）→ 歸類「隱私-資安疏失」（再依通報速度與補償誠意另評「危機處理正面」或「危機處理負面」）。
     * 受波及的委託品牌（本身系統未遭入侵，因委外廠商出包連帶受影響）→ **不可**歸類為「隱私-資安疏失」，也不計入資安紅線；改依得知後的態度評分：主動公告／發布重訊、提醒防詐、授權通知會員並協助爭取補償 →「危機處理正面」（+3 ~ +8）；刻意隱匿、拒絕或拖延授權通知受影響會員 →「危機處理負面」（-15 ~ -20）。
8. 誠信行銷與標示爭議（「誠信-行銷與標示」）：
   - 涵蓋：誇大療效／廣告不實遭裁罰、標示與實際成分或容量不符、先漲價再打折等假促銷、隱瞞定期購或退訂陷阱（暗黑模式 Dark Patterns）→「誠信-行銷與標示」（-12 ~ -22）。
   - 若明知成分造假且危害消費者健康，仍須歸類為「食安-明知故意」（-30 ~ -40），不可降格歸類此項。
9. 事件影響規模選分指引（在同一類別的負分區間內依影響規模給分）：
   - 【局部／小批次／少數門市】（影響數十～數百人）→ 取該類別負分區間的「較輕值（下限）」。
   - 【區域性／單一品牌主要產品】→ 取該類別負分區間的「中位值」。
   - 【全國性／大規模／數十萬～百萬人級】（例：91APP 類型大規模影響）→ 取該類別負分區間的「最重值（上限）」。
10. 正面行為嚴格分類（一般商業行為或法規強制要求一律不予計分）：
   - 「對客戶好」：凡是對產品/服務品質、消費者便利性、安全性有直接幫助（例如高齡友善環境設計、導入 AI 加速食安預警、公開檢驗、自行吸收成本升級品質）。
   - 「公益回饋」：僅限針對「無關第三人」的純公益、捐款或災害無償援助。
   - 「自願環保」：僅限「政府法規無強制要求」、基於企業/領導人自發讓地球更好的環保與減碳行動；若為政府規定必須執行的限塑、減碳、標示或合規要求，一律跳過不給分。
   - 「不予計分（跳過）」：一般商業活動、促銷聯名、行銷合作（如商品安全包行銷）、公關贊助或例行合規新聞。

【加減分權重（此為原始基準分，後續系統會乘上 Weights 分頁倍率與時間衰減）】
- 食安-明知故意（被踢爆，且明知有問題仍出貨/改標/隱匿）：-30 ~ -40
- 食安-監督不周（被踢爆，誤用黑心供應商原料/把關不周）：-15 ~ -22
- 隱私-故意盜賣（企業主動販售個資、未經同意盜用用戶資料、演算法惡意操控、定價詐欺）：-25 ~ -35
- 隱私-資安疏失（遭駭外洩且存明顯基本防護疏失如明碼/未修已知漏洞/舊系統未刪，或源頭SaaS系統商防護失職，或事後隱匿拖延通報）：-12 ~ -20
- 環境破壞（偷排廢水廢氣、有害污染）：-20 ~ -30
- 誠信-行銷與標示（誇大療效/廣告不實裁罰、成分或容量標示不符、先漲價再打折假促銷、隱瞞定期購退訂陷阱 Dark Patterns；明知成分造假危害健康仍歸食安-明知故意）：-12 ~ -22
- 高層-詐欺與盜用（高層/企業未經同意盜用或販售個資、財務造假、掏空、系統性欺騙消費者）：-25 ~ -35
- 高層-重大犯罪與包庇（高層賄賂官員、嚴重暴力/性犯罪、酒駕肇逃、包庇違法行為）：-25 ~ -35
- 高層-打壓與濫訴（告吹哨者、告揭露真相的消費者或記者、掩蓋事實阻礙調查）：-18 ~ -25
- 高層-性騷與霸凌（高層涉入職場性騷擾/嚴重霸凌，或高層知情卻包庇縱容；扣分記帳，不單獨直接封殺）：-12 ~ -20
- 高層-爭議言論（創始人/高層發表歧視、冒犯、失言或爭議政治表態；純言論爭議一律不觸發紅線）：-3 ~ -8
- 危機處理負面（被踢爆後拖拖拉拉、推卸責任、口頭道歉卻累犯）：-15 ~ -20
- 勞資（一般超時/欠薪爭議）：-5 ~ -10（僅重大職災推卸加重）
- 對客戶好（提升消費者安全/便利/體驗、自行吸收成本升級品質、保障權益）：+15 ~ +25
- 危機處理正面（未被踢爆即主動召回/小加分 +3 ~ +8；被踢爆後迅速召回與實質補救 +5 ~ +10）：+3 ~ +10
- 自願環保（非法規強制、自發性環保與永續投入）：+5 ~ +10
- 公益回饋（針對無關第三人的純公益捐款或無償援助）：+2 ~ +5

【一票否決紅線（trigger_red_flag = true）】
- 僅限「隱私-故意盜賣」（累犯或無實質悔改）、「高層-詐欺與盜用」（累犯或無實質悔改）、「高層-重大犯罪與包庇」。
- **嚴格禁止**：`高層-爭議言論` 與 `高層-性騷與霸凌` 不可單獨觸發紅線，其中 **`高層-爭議言論` 一律必須設為 `trigger_red_flag = false`**。
- （累計型紅線由程式自動判定：食安明知故意 2 次、食安監督不周近 5 年 5 次、隱私資安疏失近 5 年 5 次即觸發黑名單。）
"""



def make_event_id(brand_id: str, year: str, title: str) -> str:
    raw = f"{brand_id}|{year}|{title.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


ALLOWED_LANGS = ("zh-TW", "ja", "en-US")


def enrich_brand_profile(
    gemini: GeminiClient,
    brand_row: Dict[str, Any],
    existing_groups: Optional[List[str]] = None,
    existing_categories: Optional[List[str]] = None,
) -> Dict[str, str]:
    """針對僅填品牌名稱的新增品牌，由 Gemini 自動補齊關鍵字、分類、母集團、關聯子公司與語系。"""
    brand_name = str(brand_row.get("Brand_Name", "")).strip()
    if not brand_name:
        return {}

    groups_list = sorted({str(g).strip() for g in (existing_groups or []) if str(g).strip()})
    cats_list = sorted({str(c).strip() for c in (existing_categories or []) if str(c).strip()})

    prompt = f"""
請協助補齊以下台灣消費者常見品牌的背景資料，用於自動化新聞雷達追蹤與集團連坐分析：

目標品牌名稱：{brand_name}
目前已知欄位（若非空請尊重保留，僅補齊缺漏資訊）：
- Search_Keywords: {brand_row.get('Search_Keywords', '')}
- Category: {brand_row.get('Category', '')}
- Parent_Group: {brand_row.get('Parent_Group', '')}
- Affiliates: {brand_row.get('Affiliates', '')}
- Lang: {brand_row.get('Lang', '')}

既有資料庫「母集團名稱清單」（若本品牌屬於其中任一集團，請**完全使用相同名稱**以利集團連坐比對）：
{json.dumps(groups_list, ensure_ascii=False, separators=(",", ":"))}

既有資料庫「產業分類清單」（請優先對齊既有風格，例如 食-通路、食-餐飲、食-品牌、衣-零售、住-居家、行-科技、育樂-電商）：
{json.dumps(cats_list, ensure_ascii=False, separators=(",", ":"))}

【欄位規範】
1. search_keywords：2～4 個適合 Google News 搜尋的逗號分隔關鍵字，第一個必須是台灣常用繁體中文品牌名；若為日系或歐美跨國品牌，最後一個請放其日文或英文原名。
2. category：簡明產業分類（優先從既有清單挑選或沿用相同格式）。
3. parent_group：所屬母集團或母公司全名（若獨立品牌則填品牌公司名；優先對齊既有母集團名稱清單）。
4. affiliates：同集團或旗下主要關聯品牌／子公司（逗號分隔，包含本品牌本身；若無其他子公司則填本品牌名）。
5. lang：僅能從 "zh-TW"、"ja"、"en-US" 挑選並以逗號分隔，必含 "zh-TW"（例如日本品牌填 "zh-TW, ja"、美國跨國品牌填 "zh-TW, en-US"、台灣本土品牌填 "zh-TW"）。

請嚴格以 JSON 格式回傳：
{{
  "search_keywords": "品牌全名, 簡稱",
  "category": "食-品牌",
  "parent_group": "母集團名稱",
  "affiliates": "關聯品牌A, 關聯品牌B",
  "lang": "zh-TW"
}}
"""
    res = gemini.generate_json(prompt)

    # 清洗並驗證語系白名單
    raw_langs = [x.strip() for x in str(res.get("lang", "")).split(",") if x.strip()]
    valid_langs = []
    for lg in raw_langs:
        if lg in ALLOWED_LANGS and lg not in valid_langs:
            valid_langs.append(lg)
    if "zh-TW" not in valid_langs:
        valid_langs.insert(0, "zh-TW")

    # 確保 Search_Keywords 必含品牌原名
    raw_kws = [x.strip() for x in str(res.get("search_keywords", "")).split(",") if x.strip()]
    if not raw_kws:
        raw_kws = [brand_name]
    elif not any(brand_name.lower() in kw.lower() or kw.lower() in brand_name.lower() for kw in raw_kws):
        raw_kws.insert(0, brand_name)

    parent_group = str(res.get("parent_group", "")).strip() or brand_name
    affiliates = str(res.get("affiliates", "")).strip() or brand_name
    category = str(res.get("category", "")).strip() or "其他"

    return {
        "Search_Keywords": ", ".join(raw_kws[:5]),
        "Category": category,
        "Parent_Group": parent_group,
        "Affiliates": affiliates,
        "Lang": ", ".join(valid_langs),
    }


def analyze_brand_events(
    gemini: GeminiClient,
    brand_row: Dict,
    news_items: List[Dict],
    existing_events: List[Dict],
    max_events: int = 3,
    max_news_items: int = 18,
) -> List[Dict[str, Any]]:
    if not news_items:
        return []

    existing_summary = [
        f"[{e.get('Event_Year')}] {e.get('What_Happened')} (URL: {e.get('Source_URL')})"
        for e in existing_events
    ]
    compact_news = [
        {
            "title": it.get("title", ""),
            "link": it.get("link", ""),
            "published": it.get("published", ""),
            "source": it.get("source", ""),
        }
        for it in news_items[:max_news_items]
    ]
    existing_json = json.dumps(existing_summary, ensure_ascii=False, separators=(",", ":"))
    news_json = json.dumps(compact_news, ensure_ascii=False, separators=(",", ":"))

    prompt = f"""
{SCORING_RULES_PROMPT}

目標品牌：{brand_row.get('Brand_Name')} (Brand_ID: {brand_row.get('Brand_ID')}, 所屬集團: {brand_row.get('Parent_Group')})
該品牌「已收錄事件清單」（請務必避開重複計分）：
{existing_json}

真實新聞清單：
{news_json}

請挑選最多 {max_events} 件最具代表性且未重複的新事件（若無符合計分標準的事件，請回傳空陣列 []）。
請嚴格以 JSON 格式回傳，結構如下：
{{
  "events": [
    {{
      "event_year": "YYYY",
      "event_date": "YYYY-MM-DD 或報導日期",
      "category": "食安-明知故意 | 食安-監督不周 | 隱私-故意盜賣 | 隱私-資安疏失 | 環境破壞 | 誠信-行銷與標示 | 高層-詐欺與盜用 | 高層-重大犯罪與包庇 | 高層-打壓與濫訴 | 高層-性騷與霸凌 | 高層-爭議言論 | 危機處理負面 | 勞資 | 對客戶好 | 危機處理正面 | 自願環保 | 公益回饋",
      "is_food_safety": true,
      "what_happened": "簡明客觀描述發生了什麼事（繁體中文）",
      "response_attitude": "公司或創始人後續如何處理、有無實質改善（繁體中文）",
      "score_delta": -25,
      "trigger_red_flag": false,
      "red_flag_reason": "",
      "source_name": "媒體名稱",
      "source_url": "必須完全複製自上方真實新聞清單的 link"
    }}
  ]
}}
"""
    res = gemini.generate_json(prompt)
    valid_links = {it["link"] for it in compact_news}
    existing_urls = {e.get("Source_URL") for e in existing_events}
    existing_ids = {e.get("Event_ID") for e in existing_events}

    cleaned = []
    for ev in res.get("events", []):
        url = ev.get("source_url", "").strip()
        if url not in valid_links or url in existing_urls:
            continue
        ev_id = make_event_id(
            brand_row["Brand_ID"], str(ev.get("event_year", "")), ev.get("what_happened", "")[:30]
        )
        if ev_id in existing_ids:
            continue
        # 程式層強制護欄：高層-爭議言論一律不可觸發紅線
        if str(ev.get("category", "")).strip() == "高層-爭議言論":
            ev["trigger_red_flag"] = False
            ev["red_flag_reason"] = ""
        ev["event_id"] = ev_id
        cleaned.append(ev)
    return cleaned


_COMPANY_SUFFIX_RE = re.compile(r"(股份有限公司|有限公司|集團|台灣|臺灣|企業|公司)")
_NON_WORD_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
_ALERT_DOMAIN_KEYWORDS = (
    "食安", "下架", "過期", "中毒", "蘇丹紅", "個資", "外洩", "裁罰", "重罰",
    "違規", "回收", "黑心", "致癌", "污染", "詐欺", "造假", "改標", "農藥", "病菌",
)
_GENERIC_STOPWORDS = {"發生", "事件", "媒體", "報導", "台灣", "公司", "企業", "品牌", "遭爆", "日前"}


def _normalize_brand_key(brand_name: str) -> str:
    cleaned = _COMPANY_SUFFIX_RE.sub("", str(brand_name or "").strip().lower())
    return _NON_WORD_RE.sub("", cleaned)


def _extract_alert_tokens(text: str) -> Set[str]:
    cleaned = _NON_WORD_RE.sub(" ", str(text or "").strip().lower())
    tokens: Set[str] = set()
    for part in cleaned.split():
        if re.search(r"[\u4e00-\u9fff]", part):
            if len(part) >= 2:
                for i in range(len(part) - 1):
                    bg = part[i : i + 2]
                    if bg not in _GENERIC_STOPWORDS:
                        tokens.add(bg)
        elif len(part) >= 2:
            tokens.add(part)
    for kw in _ALERT_DOMAIN_KEYWORDS:
        if kw in str(text or ""):
            tokens.add(kw)
    return tokens


def _brands_match(key_a: str, key_b: str) -> bool:
    if not key_a or not key_b:
        return False
    if key_a == key_b:
        return True
    shorter, longer = (key_a, key_b) if len(key_a) <= len(key_b) else (key_b, key_a)
    return len(shorter) >= 2 and shorter in longer


def _parse_recorded_date(value: Any) -> Optional[datetime]:
    s = str(value or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=TZ_TAIPEI)
    except ValueError:
        return None


def _is_duplicate_unlisted_alert(
    candidate: Dict[str, Any],
    seen_records: List[Dict[str, Any]],
    now_dt: Optional[datetime] = None,
    cooldown_days: int = UNLISTED_COOLDOWN_DAYS,
) -> bool:
    cand_brand = _normalize_brand_key(candidate.get("brand_name", ""))
    cand_year = str(candidate.get("event_year", "")).strip()
    cand_desc = str(candidate.get("what_happened", "")).strip()
    cand_tokens = _extract_alert_tokens(cand_desc)
    cand_domain_hits = {kw for kw in _ALERT_DOMAIN_KEYWORDS if kw in cand_desc}
    ref_dt = now_dt or datetime.now(TZ_TAIPEI)

    for rec in seen_records:
        if not _brands_match(cand_brand, rec["brand_key"]):
            continue
        # 同品牌 14 天冷卻期：同一波頭條不同媒體改寫一律去重
        rec_dt = rec.get("recorded_dt")
        if rec_dt is not None and abs((ref_dt - rec_dt).days) <= cooldown_days:
            return True
        rec_year = str(rec.get("event_year", "")).strip()
        if cand_year and rec_year and cand_year != rec_year:
            continue
        overlap = cand_tokens & rec["tokens"]
        domain_overlap = cand_domain_hits & rec["domain_hits"]
        if len(overlap) >= 2 or len(domain_overlap) >= 1:
            return True
    return False


def analyze_unlisted_alerts(
    gemini: GeminiClient,
    monitored_names: List[str],
    news_items: List[Dict],
    existing_alerts: Optional[List[Dict[str, Any]]] = None,
    max_news_items: int = 12,
) -> List[Dict[str, Any]]:
    if not news_items:
        return []

    now_dt = datetime.now(TZ_TAIPEI)
    existing_alerts = existing_alerts or []
    seen_urls = {
        str(a.get("Source_URL") or a.get("source_url") or "").strip()
        for a in existing_alerts
        if str(a.get("Source_URL") or a.get("source_url") or "").strip()
    }
    seen_records: List[Dict[str, Any]] = []
    for a in existing_alerts:
        b_name = a.get("Brand_Name") or a.get("brand_name") or ""
        e_year = str(a.get("Event_Year") or a.get("event_year") or "").strip()
        desc = str(a.get("What_Happened") or a.get("what_happened") or "").strip()
        seen_records.append(
            {
                "brand_key": _normalize_brand_key(b_name),
                "event_year": e_year,
                "recorded_dt": _parse_recorded_date(a.get("Recorded_At") or a.get("recorded_at")),
                "tokens": _extract_alert_tokens(desc),
                "domain_hits": {kw for kw in _ALERT_DOMAIN_KEYWORDS if kw in desc},
            }
        )

    unseen_news = [it for it in news_items if str(it.get("link", "")).strip() not in seen_urls]
    if not unseen_news:
        print("[Unlisted] 所有名單外新聞皆已通報過（Source_URL 重複），跳過 AI 呼叫。")
        return []

    compact_news = [
        {
            "title": it.get("title", ""),
            "link": it.get("link", ""),
            "published": it.get("published", ""),
            "source": it.get("source", ""),
        }
        for it in unseen_news[:max_news_items]
    ]
    recent_existing_summary = [
        f"[{a.get('Event_Year') or a.get('event_year', '')}] "
        f"{a.get('Brand_Name') or a.get('brand_name', '')}：{a.get('What_Happened') or a.get('what_happened', '')}"
        for a in existing_alerts[-30:]
    ]
    names_json = json.dumps(monitored_names, ensure_ascii=False, separators=(",", ":"))
    existing_json = json.dumps(recent_existing_summary, ensure_ascii=False, separators=(",", ":"))
    news_json = json.dumps(compact_news, ensure_ascii=False, separators=(",", ":"))

    prompt = f"""
以下是台灣近 48 小時內的重大消費新聞清單。
已知正在長期監督的品牌名單如下：
{names_json}

已通報過的名單外歷史警報（同一事件後續報導請務必跳過，不可重複警報）：
{existing_json}

請從新聞清單中，挑出「不在上述監督名單內」且「未曾通報過」的重大食安、個資外洩或嚴重企業道德醜聞事件（最多 3 件，若無則回傳空陣列）。
【嚴格防重複規則】若新聞清單中有多篇不同媒體報導同一家企業的同一事件，最多只能挑 1 篇最具代表性的，嚴禁同一品牌重複輸出多筆！
新聞清單：
{news_json}

回傳 JSON 格式：
{{
  "alerts": [
    {{
      "brand_name": "涉事企業或品牌名稱",
      "event_year": "YYYY",
      "what_happened": "發生什麼事（繁體中文）",
      "response_attitude": "後續處理態度（繁體中文）",
      "source_name": "媒體名稱",
      "source_url": "必須完全複製自上方真實新聞清單的 link"
    }}
  ]
}}
"""
    res = gemini.generate_json(prompt)
    valid_links = {it["link"] for it in compact_news}
    cleaned = []
    for a in res.get("alerts", []):
        url = str(a.get("source_url", "")).strip()
        if url not in valid_links or url in seen_urls:
            continue
        if _is_duplicate_unlisted_alert(a, seen_records, now_dt=now_dt):
            print(f"[Unlisted] 略過重複警報（14天冷卻期或指紋重複）: {a.get('brand_name')} ({a.get('event_year')})")
            continue
        seen_urls.add(url)
        desc = str(a.get("what_happened", "")).strip()
        seen_records.append(
            {
                "brand_key": _normalize_brand_key(a.get("brand_name", "")),
                "event_year": str(a.get("event_year", "")).strip(),
                "recorded_dt": now_dt,
                "tokens": _extract_alert_tokens(desc),
                "domain_hits": {kw for kw in _ALERT_DOMAIN_KEYWORDS if kw in desc},
            }
        )
        cleaned.append(a)
    return cleaned
