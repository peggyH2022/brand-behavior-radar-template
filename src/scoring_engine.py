from datetime import datetime, timedelta, timezone
import os
import re
from typing import Any, Dict, List, Optional, Tuple

TZ_TAIPEI = timezone(timedelta(hours=8))

BASE_SCORE = 60.0
FOOD_SAFETY_INTENTIONAL_LIMIT = 2
FOOD_SAFETY_SUPPLIER_LIMIT = 5
PRIVACY_NEGLIGENCE_LIMIT = 5
RECIDIVISM_WINDOW_YEARS = 3
PROBATION_WINDOW_YEARS = 5

VALID_TIME_DECAY_MODES = ("STANDARD", "STRICT")

NEGATIVE_CATEGORIES = {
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


def evaluate_brand_events(
    brand_row: Dict[str, Any],
    brand_events: List[Dict[str, Any]],
    weights: Dict[str, float],
    current_year: Optional[int] = None,
    decay_mode: str = "",
) -> Dict[str, Any]:
    """依普世時間衰減、累犯 Reset 與近 5 年紅線規則，計算品牌總分、狀態與逐筆明細。"""
    mode = get_time_decay_mode(decay_mode)
    ref_year = current_year if current_year is not None else get_current_year()

    # 第一輪：掃描近 3 年內有再犯的負面類別（供累犯不打折使用）
    recent_neg_categories = set()
    for ev in brand_events:
        cat = str(_read_field(ev, "Category", "category", "")).strip()
        try:
            raw_delta = float(_read_field(ev, "Score_Delta", "score_delta", 0))
        except (TypeError, ValueError):
            raw_delta = 0.0
        age = compute_event_age(_read_field(ev, "Event_Year", "event_year", ""), ref_year)
        if cat not in DECAY_EXEMPT_FROM_RECIDIVISM and ((cat in NEGATIVE_CATEGORIES) or (raw_delta < 0)) and age <= RECIDIVISM_WINDOW_YEARS:
            if cat:
                recent_neg_categories.add(cat)

    # 第二輪：逐筆套用類別倍率與時間衰減
    score = BASE_SCORE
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
        mult = float(weights.get(cat, 1.0))
        decay, is_recidivist = compute_event_decay(
            ev_year, cat, raw_delta, recent_neg_categories, ref_year, mode
        )
        eff = round(raw_delta * mult * decay, 1)
        score += eff

        fs_type = normalize_food_safety_type(cat, is_fs)
        if fs_type == "intentional":
            fs_intentional_all += 1
        elif fs_type == "supplier":
            fs_supplier_all += 1
            if age <= PROBATION_WINDOW_YEARS:
                fs_supplier_recent5 += 1

        if cat == "隱私-資安疏失":
            privacy_neg_all += 1
            if age <= PROBATION_WINDOW_YEARS:
                privacy_neg_recent5 += 1

        if cat in MAJOR_NEGATIVE_CATEGORIES:
            has_any_major_neg = True
            if age <= PROBATION_WINDOW_YEARS:
                has_recent5_major_neg = True

        event_details.append(
            {
                "event": ev,
                "category": cat,
                "event_year": str(ev_year),
                "age": age,
                "raw_delta": raw_delta,
                "weight_mult": mult,
                "decay_factor": decay,
                "is_recidivist": is_recidivist,
                "effective_delta": eff,
            }
        )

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
        "event_details": event_details,
    }
