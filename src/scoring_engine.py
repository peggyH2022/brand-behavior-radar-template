from datetime import datetime, timedelta, timezone
import os
import re
from typing import Any, Dict, List, Optional, Tuple

TZ_TAIPEI = timezone(timedelta(hours=8))

BASE_SCORE = 60.0
ANNUAL_POSITIVE_CAP = 25.0
FOOD_SAFETY_INTENTIONAL_LIMIT = 2
FOOD_SAFETY_SUPPLIER_LIMIT = 5
PRIVACY_NEGLIGENCE_LIMIT = 5
RECIDIVISM_WINDOW_YEARS = 3
PROBATION_WINDOW_YEARS = 5

VALID_TIME_DECAY_MODES = ("STANDARD", "STRICT")

POSITIVE_CATEGORIES = {
    "對客戶好",
    "危機處理正面",
    "自願環保",
    "公益回饋",
}

NEGATIVE_CATEGORIES = {
    "食安-明知故意",
    "食安-監督不周",
    "食安健康",
    "隱私-故意盜賣",
    "隱私-資安疏失",
    "隱私詐欺",
    "環境破壞",
    "誠信-行銷與標示",
    "高層-詐欺與盜用",
    "高層-重大犯罪與包庇",
    "高層-打壓與濫訴",
    "高層-性騷與霸凌",
    "領導人道德",
    "危機處理負面",
    "勞資",
}

DECAY_EXEMPT_FROM_RECIDIVISM = {
    "高層-爭議言論",
}

MAJOR_NEGATIVE_CATEGORIES = {
    "食安-明知故意",
    "食安-監督不周",
    "食安健康",
    "隱私-故意盜賣",
    "隱私-資安疏失",
    "隱私詐欺",
    "環境破壞",
    "高層-詐欺與盜用",
    "高層-重大犯罪與包庇",
    "高層-打壓與濫訴",
    "高層-性騷與霸凌",
    "領導人道德",
}


def get_time_decay_mode(mode: str = "") -> str:
    raw = (mode or os.environ.get("TIME_DECAY_MODE", "STANDARD")).strip().upper()
    if raw in VALID_TIME_DECAY_MODES:
        return raw
    return "STANDARD"


def get_current_year() -> int:
    return datetime.now(TZ_TAIPEI).year


def parse_event_year(value: Any) -> Optional[int]:
    m = re.search(r"(19\d{2}|20\d{2}|2100)", str(value or ""))
    if not m:
        return None
    year = int(m.group(1))
    if 1900 <= year <= 2100:
        return year
    return None


def compute_event_age(event_year: Any, current_year: int) -> int:
    parsed = parse_event_year(event_year)
    if parsed is None:
        return 0
    return max(0, int(current_year) - parsed)


def normalize_food_safety_type(category: str, is_food_safety: Any) -> str:
    cat = str(category or "").strip()
    if "食安" in cat:
        if "明知" in cat or "故意" in cat:
            return "intentional"
        return "supplier"
    if cat in ("隱私-故意盜賣", "隱私-資安疏失", "隱私詐欺"):
        return ""
    if str(is_food_safety).strip().upper() == "TRUE" or is_food_safety is True:
        if "明知" in cat or "故意" in cat:
            return "intentional"
        return "supplier"
    return ""


def _base_decay_factor(age: int, decay_mode: str) -> float:
    if decay_mode == "STRICT":
        return 1.0
    if age <= 3:
        return 1.0
    if age <= 7:
        return 0.6
    return 0.3


def compute_event_decay(
    event_year: Any,
    category: str,
    raw_delta: float,
    recent_neg_categories: set,
    current_year: int,
    decay_mode: str = "STANDARD",
) -> Tuple[float, bool]:
    """回傳 (時間衰減係數, 是否觸發累犯不打折)。"""
    mode = get_time_decay_mode(decay_mode)
    if mode == "STRICT":
        return 1.0, False

    age = compute_event_age(event_year, current_year)
    base = _base_decay_factor(age, mode)
    cat = str(category or "").strip()
    if cat in DECAY_EXEMPT_FROM_RECIDIVISM:
        return base, False
    is_negative = (cat in NEGATIVE_CATEGORIES) or (raw_delta < 0)

    if is_negative and age > RECIDIVISM_WINDOW_YEARS and cat in recent_neg_categories:
        return 1.0, True
    return base, False


def _read_field(ev: Dict[str, Any], upper_key: str, lower_key: str, default: Any = "") -> Any:
    if upper_key in ev and ev[upper_key] not in (None, ""):
        return ev[upper_key]
    if lower_key in ev and ev[lower_key] not in (None, ""):
        return ev[lower_key]
    return default


_OWNER_CHANGE_YEAR_PATTERNS = (
    re.compile(r"(19\d{2}|20\d{2}|2100)\s*年?\s*(?:起)?(?:換經營團隊|換團隊|經營權更替|易主|併購|改組|新經營團隊)"),
    re.compile(r"(?:換經營團隊|換團隊|經營權更替|易主|併購|改組|新經營團隊)\s*[:：]?\s*(19\d{2}|20\d{2}|2100)"),
)
_PRIOR_OWNER_TEXT_MARKERS = (
    "[前經營團隊",
    "前經營團隊",
    "舊經營團隊",
    "前朝",
    "易主前",
    "併購前",
    "換團隊前",
    "換經營團隊前",
)
_WEAK_AFFILIATION_MARKERS = (
    "[弱關聯]",
    "（弱關聯）",
    "(弱關聯)",
    "弱關聯",
    "獨立營運",
    "僅財務控股",
    "財務控股",
    "財務投資",
    "轉投資",
)
_STRONG_AFFILIATION_MARKERS = (
    "[強關聯]",
    "（強關聯）",
    "(強關聯)",
)
_SYSTEMIC_RED_FLAG_KEYWORDS = (
    "明知故意",
    "故意盜賣",
    "詐欺與盜用",
    "重大犯罪",
    "包庇",
    "系統性",
)


def extract_owner_changed_year(brand_row: Optional[Dict[str, Any]]) -> Optional[int]:
    """從 Brands 選填欄位 Owner_Changed_Year 或 Parent_Group 註記擷取經營權更替年份。"""
    if not brand_row:
        return None
    direct = brand_row.get("Owner_Changed_Year")
    if direct in (None, ""):
        direct = brand_row.get("owner_changed_year")
    if direct not in (None, ""):
        parsed = parse_event_year(direct)
        if parsed is not None:
            return parsed

    parent = str(brand_row.get("Parent_Group", "") or "").strip()
    if parent:
        for pat in _OWNER_CHANGE_YEAR_PATTERNS:
            m = pat.search(parent)
            if m:
                y = int(m.group(1))
                if 1900 <= y <= 2100:
                    return y
    return None


def is_prior_owner_event(
    event_year: Any,
    ev: Dict[str, Any],
    owner_changed_year: Optional[int],
) -> bool:
    """判定事件是否屬於經營權更替前的前經營團隊紀錄。"""
    if owner_changed_year is not None:
        ev_y = parse_event_year(event_year)
        if ev_y is not None and ev_y < owner_changed_year:
            return True
    what = str(_read_field(ev, "What_Happened", "what_happened", "") or "")
    att = str(_read_field(ev, "Response_Attitude", "response_attitude", "") or "")
    combined = f"{what} {att}"
    for marker in _PRIOR_OWNER_TEXT_MARKERS:
        if marker in combined:
            return True
    return False


def _normalize_group_base(parent_group: str) -> str:
    s = str(parent_group or "").strip()
    if not s:
        return ""
    s = re.sub(r"[\[（(][^\]）)]*[\]）)]", "", s)
    return s.strip()


def _extract_category_prefix(category: str) -> str:
    c = str(category or "").strip()
    if not c:
        return ""
    for sep in ("-", "－", "—", "/"):
        if sep in c:
            return c.split(sep, 1)[0].strip()
    return c


def _has_any_marker(text: str, markers: Tuple[str, ...]) -> bool:
    s = str(text or "")
    return any(m in s for m in markers)


def _is_listed_as_weak_in_affiliates(affiliates_text: str, target_brand_name: str) -> bool:
    aff = str(affiliates_text or "").strip()
    target = str(target_brand_name or "").strip()
    if not aff or not target:
        return False
    # 檢查 Affiliates 中弱關聯註記區段是否包含目標品牌名
    for marker in _WEAK_AFFILIATION_MARKERS:
        idx = aff.find(marker)
        if idx != -1:
            tail = aff[idx:]
            if target in tail:
                return True
    # 或目標品牌名稱旁直接括號標註弱關聯
    for seg in re.split(r"[,，、;；\n]+", aff):
        if target in seg and _has_any_marker(seg, _WEAK_AFFILIATION_MARKERS):
            return True
    return False


def classify_group_taint(
    brand_row: Dict[str, Any],
    all_monitored_brands: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """判定同集團黑名單對該品牌的連坐強度：none / weak / strong。"""
    raw_group = str(brand_row.get("Parent_Group", "") or "").strip()
    base_group = _normalize_group_base(raw_group)
    if not base_group:
        return {"level": "none", "sources": []}

    cand_id = str(brand_row.get("Brand_ID", "") or "").strip()
    cand_name = str(brand_row.get("Brand_Name", "") or "").strip()
    cand_cat_prefix = _extract_category_prefix(brand_row.get("Category", ""))
    cand_aff = str(brand_row.get("Affiliates", "") or "")
    cand_strong_flag = _has_any_marker(raw_group, _STRONG_AFFILIATION_MARKERS)
    cand_weak_flag = _has_any_marker(raw_group, _WEAK_AFFILIATION_MARKERS)

    strong_sources: List[str] = []
    weak_sources: List[str] = []

    for other in all_monitored_brands:
        if str(other.get("Red_Flag_Status", "") or "").strip().upper() != "BLACKLISTED":
            continue
        other_id = str(other.get("Brand_ID", "") or "").strip()
        if cand_id and other_id == cand_id:
            continue
        other_group_raw = str(other.get("Parent_Group", "") or "").strip()
        if _normalize_group_base(other_group_raw) != base_group:
            continue

        other_name = str(other.get("Brand_Name", "") or other_id).strip()
        other_aff = str(other.get("Affiliates", "") or "")
        other_reason = str(other.get("Red_Flag_Reason", "") or "")
        other_cat_prefix = _extract_category_prefix(other.get("Category", ""))

        other_strong_flag = _has_any_marker(other_group_raw, _STRONG_AFFILIATION_MARKERS)
        other_weak_flag = _has_any_marker(other_group_raw, _WEAK_AFFILIATION_MARKERS)

        if cand_strong_flag or other_strong_flag:
            rel = "strong"
        elif (
            cand_weak_flag
            or other_weak_flag
            or _is_listed_as_weak_in_affiliates(other_aff, cand_name)
            or _is_listed_as_weak_in_affiliates(cand_aff, other_name)
        ):
            rel = "weak"
        elif _has_any_marker(other_reason, _SYSTEMIC_RED_FLAG_KEYWORDS):
            rel = "strong"
        elif cand_cat_prefix and other_cat_prefix and cand_cat_prefix != other_cat_prefix:
            rel = "weak"
        else:
            rel = "strong"

        if rel == "strong":
            strong_sources.append(other_name)
        else:
            weak_sources.append(other_name)

    if strong_sources:
        return {"level": "strong", "sources": strong_sources}
    if weak_sources:
        return {"level": "weak", "sources": weak_sources}
    return {"level": "none", "sources": []}


def _normalize_partner_key(name: str) -> str:
    s = re.sub(r"[\[（(][^\]）)]*[\]）)]", "", str(name or ""))
    return re.sub(r"[\s\-_.,，。、]+", "", s).lower()


def parse_key_partners(raw_text: Any) -> List[Dict[str, str]]:
    """解析選填欄位 Key_Partners（例：Meta（AI 代理首波合作）、黑鼎：聯名代工）。"""
    text = str(raw_text or "").strip()
    if not text:
        return []

    segments: List[str] = []
    buf: List[str] = []
    depth = 0
    for ch in text:
        if ch in ("(", "（", "["):
            depth += 1
            buf.append(ch)
        elif ch in (")", "）", "]"):
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch in (",", "，", "、", ";", "；", "\n"):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)

    parsed: List[Dict[str, str]] = []
    for seg in segments:
        partner = seg
        note = ""
        m_paren = re.match(r"^([^（(\[]+?)\s*[（(\[]([^）)\]]*)[）)\]]\s*$", seg)
        if m_paren:
            partner = m_paren.group(1).strip()
            note = m_paren.group(2).strip()
        elif "：" in seg or ":" in seg:
            parts = re.split(r"[：:]", seg, maxsplit=1)
            partner = parts[0].strip()
            note = parts[1].strip()
        if partner:
            parsed.append({"partner": partner, "note": note})
    return parsed


def _brand_match_keys(brand_row: Dict[str, Any]) -> set:
    keys = set()
    for field in ("Brand_Name", "Parent_Group"):
        raw = str(brand_row.get(field, "") or "").strip()
        if not raw:
            continue
        for candidate in (raw, _normalize_group_base(raw)):
            nk = _normalize_partner_key(candidate)
            if len(nk) >= 2:
                keys.add(nk)
    raw_kws = str(brand_row.get("Search_Keywords", "") or "")
    for kw in re.split(r"[,，、;；]+", raw_kws):
        nk = _normalize_partner_key(kw)
        if len(nk) >= 2:
            keys.add(nk)
    return keys


def match_blacklisted_partners(
    brand_row: Dict[str, Any],
    all_brands: List[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """交叉比對 Key_Partners 對象是否為 BLACKLISTED（僅供提醒標示，不影響分數與排名）。"""
    raw_partners = brand_row.get("Key_Partners")
    if raw_partners in (None, ""):
        raw_partners = brand_row.get("key_partners", "")
    entries = parse_key_partners(raw_partners)
    if not entries:
        return []

    self_id = str(brand_row.get("Brand_ID", "") or "").strip()
    bl_index: List[Tuple[str, set]] = []
    for other in all_brands:
        if str(other.get("Red_Flag_Status", "") or "").strip().upper() != "BLACKLISTED":
            continue
        other_id = str(other.get("Brand_ID", "") or "").strip()
        if self_id and other_id == self_id:
            continue
        bl_name = str(other.get("Brand_Name", "") or other_id).strip()
        keys = _brand_match_keys(other)
        if keys:
            bl_index.append((bl_name, keys))

    if not bl_index:
        return []

    hits: List[Dict[str, str]] = []
    seen = set()
    for ent in entries:
        p_key = _normalize_partner_key(ent["partner"])
        if len(p_key) < 2:
            continue
        for bl_name, keys in bl_index:
            if p_key in keys:
                dedupe_key = (ent["partner"].lower(), ent["note"])
                if dedupe_key not in seen:
                    seen.add(dedupe_key)
                    hits.append(
                        {
                            "partner": ent["partner"],
                            "note": ent["note"],
                            "matched_brand": bl_name,
                        }
                    )
                break
    return hits


def evaluate_brand_events(
    brand_row: Dict[str, Any],
    brand_events: List[Dict[str, Any]],
    weights: Dict[str, float],
    current_year: Optional[int] = None,
    decay_mode: str = "",
) -> Dict[str, Any]:
    """依普世時間衰減、正面年上限、經營權更替、累犯 Reset 與近 5 年紅線規則，計算品牌總分、狀態與逐筆明細。"""
    mode = get_time_decay_mode(decay_mode)
    ref_year = current_year if current_year is not None else get_current_year()
    owner_changed_year = extract_owner_changed_year(brand_row)

    # 第一輪：掃描近 3 年內有再犯的負面類別（供累犯不打折使用；前經營團隊紀錄不計入新團隊近 3 年累犯）
    recent_neg_categories = set()
    for ev in brand_events:
        cat = str(_read_field(ev, "Category", "category", "")).strip()
        ev_year_raw = _read_field(ev, "Event_Year", "event_year", "")
        if is_prior_owner_event(ev_year_raw, ev, owner_changed_year):
            continue
        try:
            raw_delta = float(_read_field(ev, "Score_Delta", "score_delta", 0))
        except (TypeError, ValueError):
            raw_delta = 0.0
        age = compute_event_age(ev_year_raw, ref_year)
        if cat not in DECAY_EXEMPT_FROM_RECIDIVISM and ((cat in NEGATIVE_CATEGORIES) or (raw_delta < 0)) and age <= RECIDIVISM_WINDOW_YEARS:
            if cat:
                recent_neg_categories.add(cat)

    # 第二輪：逐筆套用類別倍率與時間衰減，並按年度累計正面加分以套用 ANNUAL_POSITIVE_CAP
    neg_total = 0.0
    pos_raw_by_year: Dict[str, float] = {}
    fs_intentional_all = 0
    fs_supplier_all = 0
    fs_supplier_recent5 = 0
    privacy_neg_all = 0
    privacy_neg_recent5 = 0
    has_recent5_major_neg = False
    has_any_major_neg = False
    event_details: List[Dict[str, Any]] = []

    for ev in brand_events:
        cat = str(_read_field(ev, "Category", "category", "")).strip()
        ev_year = _read_field(ev, "Event_Year", "event_year", "")
        is_fs = _read_field(ev, "Is_Food_Safety", "is_food_safety", "FALSE")
        try:
            raw_delta = float(_read_field(ev, "Score_Delta", "score_delta", 0))
        except (TypeError, ValueError):
            raw_delta = 0.0

        age = compute_event_age(ev_year, ref_year)
        prior_owner = is_prior_owner_event(ev_year, ev, owner_changed_year)
        mult = float(weights.get(cat, 1.0))
        decay, is_recidivist = compute_event_decay(
            ev_year, cat, raw_delta, recent_neg_categories, ref_year, mode
        )
        eff = round(raw_delta * mult * decay, 1)

        parsed_y = parse_event_year(ev_year)
        year_key = str(parsed_y) if parsed_y is not None else (str(ev_year or "").strip() or "UNKNOWN")
        is_positive = (cat in POSITIVE_CATEGORIES) or (eff > 0)

        if is_positive and eff > 0:
            pos_raw_by_year[year_key] = round(pos_raw_by_year.get(year_key, 0.0) + eff, 1)
        else:
            neg_total += eff

        fs_type = normalize_food_safety_type(cat, is_fs)
        if fs_type == "intentional":
            fs_intentional_all += 1
        elif fs_type == "supplier":
            fs_supplier_all += 1
            if not prior_owner and age <= PROBATION_WINDOW_YEARS:
                fs_supplier_recent5 += 1

        if cat == "隱私-資安疏失":
            privacy_neg_all += 1
            if not prior_owner and age <= PROBATION_WINDOW_YEARS:
                privacy_neg_recent5 += 1

        if cat in MAJOR_NEGATIVE_CATEGORIES:
            has_any_major_neg = True
            if not prior_owner and age <= PROBATION_WINDOW_YEARS:
                has_recent5_major_neg = True

        event_details.append(
            {
                "event": ev,
                "category": cat,
                "event_year": str(ev_year),
                "year_key": year_key,
                "age": age,
                "raw_delta": raw_delta,
                "weight_mult": mult,
                "decay_factor": decay,
                "is_recidivist": is_recidivist,
                "is_prior_owner": prior_owner,
                "is_positive": is_positive and eff > 0,
                "effective_delta": eff,
                "year_positive_capped": False,
                "year_positive_raw_total": None,
            }
        )

    # 年度正面加分上限截斷（ANNUAL_POSITIVE_CAP）
    capped_positive_years: Dict[str, Dict[str, float]] = {}
    pos_total_capped = 0.0
    for yk, raw_sum in pos_raw_by_year.items():
        if raw_sum > ANNUAL_POSITIVE_CAP:
            pos_total_capped += ANNUAL_POSITIVE_CAP
            capped_positive_years[yk] = {
                "raw_total": round(raw_sum, 1),
                "capped_total": ANNUAL_POSITIVE_CAP,
            }
        else:
            pos_total_capped += raw_sum

    for det in event_details:
        if det["is_positive"] and det["year_key"] in capped_positive_years:
            det["year_positive_capped"] = True
            det["year_positive_raw_total"] = capped_positive_years[det["year_key"]]["raw_total"]

    score = BASE_SCORE + neg_total + pos_total_capped
    final_score = int(round(score))
    fs_total = fs_intentional_all + fs_supplier_all

    existing_flag = str(brand_row.get("Red_Flag_Status", "NORMAL") or "NORMAL").strip().upper()
    existing_reason = str(brand_row.get("Red_Flag_Reason", "") or "").strip()

    red_flag = "NORMAL"
    red_reason = ""

    if mode == "STRICT":
        reasons = []
        if fs_intentional_all >= FOOD_SAFETY_INTENTIONAL_LIMIT:
            reasons.append(f"食安明知故意累計 {fs_intentional_all} 次（達 {FOOD_SAFETY_INTENTIONAL_LIMIT} 次紅線）")
        if fs_supplier_all >= FOOD_SAFETY_SUPPLIER_LIMIT:
            reasons.append(f"食安監督不周累計 {fs_supplier_all} 次（達 {FOOD_SAFETY_SUPPLIER_LIMIT} 次紅線）")
        if privacy_neg_all >= PRIVACY_NEGLIGENCE_LIMIT:
            reasons.append(f"隱私資安疏失累計 {privacy_neg_all} 次（達 {PRIVACY_NEGLIGENCE_LIMIT} 次紅線）")
        if reasons:
            red_flag = "BLACKLISTED"
            red_reason = "；".join(reasons)
        elif existing_flag == "BLACKLISTED":
            red_flag = "BLACKLISTED"
            red_reason = existing_reason
        elif existing_flag == "PROBATION" and existing_reason:
            red_flag = "BLACKLISTED"
            red_reason = existing_reason.replace("留校察看：", "").strip()
    else:
        active_reasons = []
        historical_reasons = []

        if fs_intentional_all >= FOOD_SAFETY_INTENTIONAL_LIMIT:
            if has_recent5_major_neg:
                active_reasons.append(f"食安明知故意累計 {fs_intentional_all} 次（達 {FOOD_SAFETY_INTENTIONAL_LIMIT} 次紅線）")
            else:
                historical_reasons.append(f"食安明知故意歷史累計 {fs_intentional_all} 次")

        if fs_supplier_recent5 >= FOOD_SAFETY_SUPPLIER_LIMIT:
            active_reasons.append(f"近 {PROBATION_WINDOW_YEARS} 年食安監督不周累計 {fs_supplier_recent5} 次（達 {FOOD_SAFETY_SUPPLIER_LIMIT} 次紅線）")
        elif fs_supplier_all >= FOOD_SAFETY_SUPPLIER_LIMIT:
            historical_reasons.append(
                f"食安監督不周歷史累計 {fs_supplier_all} 次（近 {PROBATION_WINDOW_YEARS} 年僅 {fs_supplier_recent5} 次）"
            )

        if privacy_neg_recent5 >= PRIVACY_NEGLIGENCE_LIMIT:
            active_reasons.append(f"近 {PROBATION_WINDOW_YEARS} 年隱私資安疏失累計 {privacy_neg_recent5} 次（達 {PRIVACY_NEGLIGENCE_LIMIT} 次紅線）")
        elif privacy_neg_all >= PRIVACY_NEGLIGENCE_LIMIT:
            historical_reasons.append(
                f"隱私資安疏失歷史累計 {privacy_neg_all} 次（近 {PROBATION_WINDOW_YEARS} 年僅 {privacy_neg_recent5} 次）"
            )

        manual_team_change = "換團隊" in existing_reason
        if active_reasons:
            red_flag = "BLACKLISTED"
            red_reason = "；".join(active_reasons)
        elif (existing_flag == "PROBATION" or manual_team_change) and not has_recent5_major_neg:
            red_flag = "PROBATION"
            red_reason = existing_reason or f"留校察看：近 {PROBATION_WINDOW_YEARS} 年無重大負面紀錄，持續觀察"
        elif historical_reasons:
            red_flag = "PROBATION"
            red_reason = f"留校察看：{'；'.join(historical_reasons)}，但近 {PROBATION_WINDOW_YEARS} 年無達標重大紅線紀錄，持續觀察"
        elif existing_flag == "BLACKLISTED":
            if has_any_major_neg and not has_recent5_major_neg:
                red_flag = "PROBATION"
                clean_old = existing_reason.replace("留校察看：", "").strip()
                red_reason = f"留校察看（曾觸發紅線，近 {PROBATION_WINDOW_YEARS} 年無重大負面）：{clean_old}" if clean_old else f"留校察看：近 {PROBATION_WINDOW_YEARS} 年無重大負面紀錄，持續觀察"
            else:
                # 保留手動直設黑名單（尚未有歷史事件）或近 5 年仍有重大負面事件之黑名單
                red_flag = "BLACKLISTED"
                red_reason = existing_reason

    return {
        "final_score": final_score,
        "fs_total": fs_total,
        "fs_intentional_all": fs_intentional_all,
        "fs_supplier_all": fs_supplier_all,
        "fs_supplier_recent5": fs_supplier_recent5,
        "privacy_neg_all": privacy_neg_all,
        "privacy_neg_recent5": privacy_neg_recent5,
        "red_flag": red_flag,
        "red_reason": red_reason,
        "decay_mode": mode,
        "current_year": ref_year,
        "owner_changed_year": owner_changed_year,
        "annual_positive_cap": ANNUAL_POSITIVE_CAP,
        "capped_positive_years": capped_positive_years,
        "event_details": event_details,
    }
