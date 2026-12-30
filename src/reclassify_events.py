"""一次性歷史事件重分類與分數校準工具。

使用方式：
1. 預覽模式（預設，絕不修改 Google 試算表）：
   python -u src/reclassify_events.py --dry-run
   # 可選先測一批：python -u src/reclassify_events.py --dry-run --max-batches 1 --batch-size 12

2. 人工檢視並確認 data/reclassify_preview.csv 後套用：
   python -u src/reclassify_events.py --apply
   - 先備份目前完整 Events 至 data/events_before_reclassify.json
   - 僅更新 Suggested_Action == UPDATE 之列的 Category(F)、Is_Food_Safety(G)、Score_Delta(J)
   - KEEP 與 SUGGEST_DROP 一律略過不自動刪除；唯有手動將該列改標為 DELETE_APPROVED 才會刪除
   - 套用完畢後自動呼叫 recalculate_all_brands() 與 export_backups()
"""

import argparse
import csv
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple

from gemini_client import GeminiClient
from scorer import SCORING_RULES_PROMPT
from sheets_client import SheetsClient
from tier_config import TierController


VALID_CATEGORIES = (
    "食安-明知故意",
    "食安-監督不周",
    "隱私-故意盜賣",
    "隱私-資安疏失",
    "環境破壞",
    "誠信-行銷與標示",
    "高層-詐欺與盜用",
    "高層-重大犯罪與包庇",
    "高層-打壓與濫訴",
    "高層-性騷與霸凌",
    "高層-爭議言論",
    "危機處理負面",
    "勞資",
    "對客戶好",
    "危機處理正面",
    "自願環保",
    "公益回饋",
)
VALID_CATEGORY_SET = set(VALID_CATEGORIES)
VALID_AI_ACTIONS = ("KEEP", "UPDATE", "SUGGEST_DROP")
VALID_APPLY_ACTIONS = ("KEEP", "UPDATE", "SUGGEST_DROP", "DELETE_APPROVED")

FOOD_SAFETY_CATEGORIES = {"食安-明知故意", "食安-監督不周"}

PREVIEW_CSV_HEADERS = [
    "Event_ID",
    "Brand_ID",
    "Brand_Name",
    "Event_Year",
    "What_Happened",
    "Response_Attitude",
    "Source_URL",
    "Old_Category",
    "New_Category",
    "Old_Is_Food_Safety",
    "New_Is_Food_Safety",
    "Old_Score_Delta",
    "New_Score_Delta",
    "Suggested_Action",
    "Reason",
]


def _load_local_dotenv(dotenv_path: Path = Path(".env")) -> None:
    """本地執行時輕量讀取 .env（不覆寫既有環境變數、不需額外相依套件）。"""
    if not dotenv_path.exists() or not dotenv_path.is_file():
        return
    try:
        for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            os.environ.setdefault(key, val)
    except OSError as exc:
        print(f"[Reclassify] 讀取 .env 略過: {exc}")


def _normalize_bool_str(val: Any) -> str:
    if val is True:
        return "TRUE"
    if val is False:
        return "FALSE"
    s = str(val or "").strip().upper()
    return "TRUE" if s in ("TRUE", "1", "YES") else "FALSE"


def _parse_int(val: Any) -> Optional[int]:
    try:
        return int(round(float(str(val).strip())))
    except (TypeError, ValueError):
        return None


def _enforce_food_safety_flag(category: str, raw_flag: Any) -> str:
    if category in FOOD_SAFETY_CATEGORIES:
        return "TRUE"
    if category in VALID_CATEGORY_SET:
        return "FALSE"
    return _normalize_bool_str(raw_flag)


def build_reclassify_prompt(batch_events: List[Dict[str, Any]]) -> str:
    """將一批既有 Events 打包為精簡 JSON，交由 Gemini 依最新評分卡重分類並校準分數。"""
    compact_items = []
    for ev in batch_events:
        compact_items.append(
            {
                "event_id": str(ev.get("Event_ID", "")).strip(),
                "brand_name": str(ev.get("Brand_Name", "")).strip(),
                "event_year": str(ev.get("Event_Year", "")).strip(),
                "old_category": str(ev.get("Category", "")).strip(),
                "old_is_food_safety": _normalize_bool_str(ev.get("Is_Food_Safety", "FALSE")),
                "old_score_delta": _parse_int(ev.get("Score_Delta", 0)) or 0,
                "what_happened": str(ev.get("What_Happened", "")).strip(),
                "response_attitude": str(ev.get("Response_Attitude", "")).strip(),
            }
        )

    items_json = json.dumps(compact_items, ensure_ascii=False, separators=(",", ":"))
    cat_pipe = " | ".join(VALID_CATEGORIES)

    return f"""
{SCORING_RULES_PROMPT}

【本次任務：歷史事件批次重分類與分數校準】
以下是一批「已經收錄於資料庫的既有歷史事件」（不重抓新聞）。請逐筆依照上述最新評分卡規則重新檢視每一筆的分類、是否屬食安違規、以及建議基準分數（請套用事件影響規模區間指引：局部下限／區域中位／全國性上限）：

待審核事件清單（共 {len(compact_items)} 筆）：
{items_json}

【判定動作（suggested_action）三選一】
1. "KEEP"：既有分類、is_food_safety 與分數均符合最新規則，無需更動。
2. "UPDATE"：需要改歸類至最新細分類（例如舊「領導人道德」拆為 5 個高層子類別、舊「隱私詐欺」拆為「隱私-故意盜賣」或「隱私-資安疏失」、委外平台受波及品牌改列「危機處理正面/負面」、誇大療效/假促銷/標示不符改列「誠信-行銷與標示」、主動召回改列「危機處理正面」且 is_food_safety=false），或既有分數明顯偏離最新區間與規模原則。
3. "SUGGEST_DROP"：疑似不應計分之一般商業行銷/聯名活動、政府法規強制之例行環保合規、或明顯與同批其他列重複之同一場事件（程式不會自動刪除，只會標記供人工覆核）。

【嚴格輸出格式】
請針對清單中的每一筆 event_id 各回傳一筆判定結果，嚴格以 JSON 格式回傳：
{{
  "results": [
    {{
      "event_id": "必須完全符合上方 event_id",
      "new_category": "{cat_pipe}",
      "new_is_food_safety": false,
      "new_score_delta": -15,
      "suggested_action": "KEEP | UPDATE | SUGGEST_DROP",
      "reason": "一句簡明繁體中文說明為何維持、修改或建議移除"
    }}
  ]
}}
"""


def _normalize_ai_decision(old_ev: Dict[str, Any], decision: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """對 Gemini 回傳之單筆重分類建議套用白名單、分數區間與食安一致性防呆。"""
    old_cat = str(old_ev.get("Category", "")).strip()
    old_fs = _normalize_bool_str(old_ev.get("Is_Food_Safety", "FALSE"))
    old_score = _parse_int(old_ev.get("Score_Delta", 0))
    if old_score is None:
        old_score = 0

    base_row = {
        "Event_ID": str(old_ev.get("Event_ID", "")).strip(),
        "Brand_ID": str(old_ev.get("Brand_ID", "")).strip(),
        "Brand_Name": str(old_ev.get("Brand_Name", "")).strip(),
        "Event_Year": str(old_ev.get("Event_Year", "")).strip(),
        "What_Happened": str(old_ev.get("What_Happened", "")).strip(),
        "Response_Attitude": str(old_ev.get("Response_Attitude", "")).strip(),
        "Source_URL": str(old_ev.get("Source_URL", "")).strip(),
        "Old_Category": old_cat,
        "New_Category": old_cat,
        "Old_Is_Food_Safety": old_fs,
        "New_Is_Food_Safety": old_fs,
        "Old_Score_Delta": old_score,
        "New_Score_Delta": old_score,
        "Suggested_Action": "KEEP",
        "Reason": "",
    }

    if not decision or not isinstance(decision, dict):
        base_row["Reason"] = "AI 未回傳此筆結果，安全維持原狀"
        return base_row

    raw_action = str(decision.get("suggested_action", "KEEP") or "KEEP").strip().upper()
    if raw_action not in VALID_AI_ACTIONS:
        raw_action = "KEEP"

    reason = str(decision.get("reason", "") or "").strip()

    if raw_action == "SUGGEST_DROP":
        base_row["Suggested_Action"] = "SUGGEST_DROP"
        base_row["Reason"] = reason or "AI 建議人工覆核是否為商業行銷／法規強制合規／重複事件"
        return base_row

    new_cat = str(decision.get("new_category", "") or "").strip() or old_cat
    if new_cat not in VALID_CATEGORY_SET:
        base_row["Suggested_Action"] = "KEEP"
        base_row["Reason"] = f"AI 回傳非白名單類別「{new_cat}」，安全維持原狀"
        return base_row

    new_score = _parse_int(decision.get("new_score_delta"))
    if new_score is None or new_score < -50 or new_score > 30:
        base_row["Suggested_Action"] = "KEEP"
        base_row["Reason"] = f"AI 回傳異常分數「{decision.get('new_score_delta')}」，安全維持原狀"
        return base_row

    new_fs = _enforce_food_safety_flag(new_cat, decision.get("new_is_food_safety", old_fs))

    changed = (new_cat != old_cat) or (new_fs != old_fs) or (new_score != old_score)
    action = "UPDATE" if changed else "KEEP"

    base_row["New_Category"] = new_cat
    base_row["New_Is_Food_Safety"] = new_fs
    base_row["New_Score_Delta"] = new_score
    base_row["Suggested_Action"] = action
    base_row["Reason"] = reason or ("維持原分類與分數" if action == "KEEP" else "依最新評分卡調整分類或分數")
    return base_row


def _write_preview_csv(preview_csv: Path, preview_rows: List[Dict[str, Any]]) -> None:
    preview_csv.parent.mkdir(parents=True, exist_ok=True)
    with preview_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=PREVIEW_CSV_HEADERS)
        writer.writeheader()
        writer.writerows(preview_rows)


def run_dry_run(
    sheets: SheetsClient,
    gemini: GeminiClient,
    tier: TierController,
    batch_size: int = 12,
    preview_csv: Path = Path("data/reclassify_preview.csv"),
    max_batches: int = 0,
) -> Dict[str, int]:
    """分批呼叫 Gemini 產出重分類對照表 CSV（絕不修改 Google 試算表）。"""
    events = sheets.get_events()
    if not events:
        print("[Reclassify] Events 分頁目前無任何資料。")
        return {"total": 0, "KEEP": 0, "UPDATE": 0, "SUGGEST_DROP": 0}

    batch_size = max(1, min(20, int(batch_size)))
    total_batches = (len(events) + batch_size - 1) // batch_size
    if max_batches > 0:
        total_batches = min(total_batches, max_batches)

    print(
        f"[Reclassify][DRY-RUN] 共讀取 {len(events)} 筆既有事件，"
        f"每批 {batch_size} 筆，預計送審 {total_batches} 批 [{tier.profile.name}]（絕不修改試算表）。"
    )

    preview_rows: List[Dict[str, Any]] = []
    counts = {"total": 0, "KEEP": 0, "UPDATE": 0, "SUGGEST_DROP": 0}

    for b_idx in range(total_batches):
        start = b_idx * batch_size
        batch = events[start : start + batch_size]
        if b_idx > 0:
            time.sleep(tier.profile.call_interval_sec)

        print(f"[Reclassify][DRY-RUN] 正在送審第 {b_idx + 1}/{total_batches} 批（{len(batch)} 筆）...")
        prompt = build_reclassify_prompt(batch)
        res_by_id: Dict[str, Dict[str, Any]] = {}
        try:
            res = gemini.generate_json(prompt)
            for item in res.get("results", []):
                if isinstance(item, dict):
                    eid = str(item.get("event_id", "")).strip()
                    if eid:
                        res_by_id[eid] = item
        except RuntimeError as exc:
            print(f"[Reclassify][DRY-RUN] ⚠️ 第 {b_idx + 1} 批呼叫失敗，此批安全標記 KEEP 並降級保護: {exc}")
            tier.downgrade_to_free(f"重分類批次失敗: {exc}")
            gemini.rate_limit_backoff = tier.profile.rate_limit_backoff_sec

        if gemini.quota_degraded and tier.downgrade_to_free("偵測到連續 429 限流或額度異常"):
            gemini.rate_limit_backoff = tier.profile.rate_limit_backoff_sec

        for ev in batch:
            eid = str(ev.get("Event_ID", "")).strip()
            row = _normalize_ai_decision(ev, res_by_id.get(eid))
            preview_rows.append(row)
            counts["total"] += 1
            counts[row["Suggested_Action"]] = counts.get(row["Suggested_Action"], 0) + 1

        # 每批即時存檔（Checkpoint），避免長任務中途逾時前功盡棄
        _write_preview_csv(preview_csv, preview_rows)

    print(
        f"[Reclassify][DRY-RUN] ✅ 已輸出預覽對照表：{preview_csv}\n"
        f"  統計：共 {counts['total']} 筆｜KEEP={counts['KEEP']}｜UPDATE={counts['UPDATE']}｜SUGGEST_DROP={counts['SUGGEST_DROP']}\n"
        f"  請先打開 CSV 人工確認（可自行微調 New_Category / New_Score_Delta / Suggested_Action；"
        f"SUGGEST_DROP 預設不刪除，若確定要刪除請改為 DELETE_APPROVED），確認後再執行 --apply。"
    )
    return counts


def _load_and_validate_preview_csv(preview_csv: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """讀取並嚴格驗證人工確認後的 CSV，防止誤填非白名單類別或異常分數。"""
    if not preview_csv.exists():
        raise FileNotFoundError(f"找不到預覽檔：{preview_csv}，請先執行 --dry-run。")

    rows: List[Dict[str, Any]] = []
    errors: List[str] = []

    with preview_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for line_no, raw in enumerate(reader, start=2):
            eid = str(raw.get("Event_ID", "")).strip()
            action = str(raw.get("Suggested_Action", "KEEP") or "KEEP").strip().upper()
            if not eid:
                errors.append(f"第 {line_no} 列缺少 Event_ID")
                continue
            if action not in VALID_APPLY_ACTIONS:
                errors.append(f"第 {line_no} 列 ({eid}) 的 Suggested_Action 無效：{action}")
                continue

            if action == "UPDATE":
                new_cat = str(raw.get("New_Category", "")).strip()
                new_score = _parse_int(raw.get("New_Score_Delta"))
                if new_cat not in VALID_CATEGORY_SET:
                    errors.append(f"第 {line_no} 列 ({eid}) 的 New_Category 非白名單類別：{new_cat}")
                    continue
                if new_score is None or new_score < -50 or new_score > 30:
                    errors.append(f"第 {line_no} 列 ({eid}) 的 New_Score_Delta 超出範圍 (-50 ~ +30)：{raw.get('New_Score_Delta')}")
                    continue
                new_fs = _enforce_food_safety_flag(new_cat, raw.get("New_Is_Food_Safety", "FALSE"))
                rows.append(
                    {
                        "Event_ID": eid,
                        "Suggested_Action": "UPDATE",
                        "New_Category": new_cat,
                        "New_Is_Food_Safety": new_fs,
                        "New_Score_Delta": new_score,
                    }
                )
            else:
                rows.append({"Event_ID": eid, "Suggested_Action": action})

    return rows, errors


def run_apply(
    sheets: SheetsClient,
    preview_csv: Path = Path("data/reclassify_preview.csv"),
    backup_json: Path = Path("data/events_before_reclassify.json"),
) -> Dict[str, int]:
    """備份目前 Events 後，依確認之 CSV 回寫 UPDATE 列（與 DELETE_APPROVED 列）並重算全部品牌。"""
    parsed_rows, errors = _load_and_validate_preview_csv(preview_csv)
    if errors:
        msg = "預覽 CSV 驗證失敗，已中止寫入：\n  - " + "\n  - ".join(errors[:20])
        raise ValueError(msg)

    live_events = sheets.get_events()

    # 1. 寫入前強制先將目前線上完整 Events 落地備份
    backup_json.parent.mkdir(parents=True, exist_ok=True)
    backup_json.write_text(
        json.dumps(live_events, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[Reclassify][APPLY] 已先備份目前線上完整 Events（共 {len(live_events)} 筆）至：{backup_json}")

    # 2. 建立 Event_ID -> 試算表實際列號（第 1 列為表頭，資料自第 2 列起）
    row_idx_by_eid: Dict[str, int] = {}
    for idx, ev in enumerate(live_events, start=2):
        eid = str(ev.get("Event_ID", "")).strip()
        if eid and eid not in row_idx_by_eid:
            row_idx_by_eid[eid] = idx

    batch_updates: List[Dict[str, Any]] = []
    delete_row_indices: List[int] = []
    stats = {
        "updated": 0,
        "deleted": 0,
        "skipped_keep": 0,
        "skipped_suggest_drop": 0,
        "not_found": 0,
    }

    for item in parsed_rows:
        eid = item["Event_ID"]
        action = item["Suggested_Action"]
        row_idx = row_idx_by_eid.get(eid)

        if action == "KEEP":
            stats["skipped_keep"] += 1
            continue
        if action == "SUGGEST_DROP":
            stats["skipped_suggest_drop"] += 1
            continue
        if row_idx is None:
            stats["not_found"] += 1
            print(f"[Reclassify][APPLY] ⚠️ 試算表中找不到 Event_ID={eid}，略過。")
            continue

        if action == "UPDATE":
            # 僅回寫 F (Category)、G (Is_Food_Safety) 與 J (Score_Delta)，不動其他既有欄位
            batch_updates.append(
                {
                    "range": f"F{row_idx}:G{row_idx}",
                    "values": [[item["New_Category"], item["New_Is_Food_Safety"]]],
                }
            )
            batch_updates.append(
                {
                    "range": f"J{row_idx}:J{row_idx}",
                    "values": [[item["New_Score_Delta"]]],
                }
            )
            stats["updated"] += 1
        elif action == "DELETE_APPROVED":
            delete_row_indices.append(row_idx)

    # 3. 先批次更新，再由下而上刪除 DELETE_APPROVED 列（避免列號位移）
    if batch_updates:
        sheets.events_ws.batch_update(batch_updates)
        print(f"[Reclassify][APPLY] 已回寫更新 {stats['updated']} 筆 Events（僅更新 Category / Is_Food_Safety / Score_Delta）。")

    if delete_row_indices:
        for r_idx in sorted(set(delete_row_indices), reverse=True):
            sheets.events_ws.delete_rows(r_idx)
            stats["deleted"] += 1
        print(f"[Reclassify][APPLY] 已依人工授權（DELETE_APPROVED）由下而上刪除 {stats['deleted']} 列。")

    # 4. 清除快取後重算全部品牌總分與紅線，並更新 JSON 備份
    sheets.invalidate_cache()
    sheets.recalculate_all_brands()
    sheets.export_backups()

    print(
        f"[Reclassify][APPLY] ✅ 套用與重算完成！\n"
        f"  更新={stats['updated']}｜授權刪除={stats['deleted']}｜略過 KEEP={stats['skipped_keep']}｜"
        f"略過 SUGGEST_DROP={stats['skipped_suggest_drop']}｜未找到={stats['not_found']}\n"
        f"  如需還原，完整更新前備份位於：{backup_json}"
    )
    return stats


def main() -> None:
    _load_local_dotenv()

    parser = argparse.ArgumentParser(description="一次性歷史事件重分類與分數校準工具（預設 --dry-run）")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="預覽模式（預設）：僅呼叫 AI 產出 data/reclassify_preview.csv，不修改試算表",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="正式套用模式：先備份 Events 至 JSON，再回寫 CSV 中標記為 UPDATE（及明確標記 DELETE_APPROVED）的列並重算品牌分數",
    )
    parser.add_argument("--batch-size", type=int, default=12, help="每次呼叫 Gemini 打包的事件筆數（建議 10～15，預設 12）")
    parser.add_argument("--max-batches", type=int, default=0, help="限制最多送審批數（0 表示全部；可設 1 先試跑首批）")
    parser.add_argument("--preview-csv", default="data/reclassify_preview.csv", help="預覽對照表 CSV 路徑")
    parser.add_argument("--backup-json", default="data/events_before_reclassify.json", help="套用前完整備份 JSON 路徑")
    args = parser.parse_args()

    sheets = SheetsClient()
    if args.apply:
        run_apply(
            sheets=sheets,
            preview_csv=Path(args.preview_csv),
            backup_json=Path(args.backup_json),
        )
    else:
        tier = TierController()
        gemini = GeminiClient(timeout=60, rate_limit_backoff=tier.profile.rate_limit_backoff_sec)
        run_dry_run(
            sheets=sheets,
            gemini=gemini,
            tier=tier,
            batch_size=args.batch_size,
            preview_csv=Path(args.preview_csv),
            max_batches=args.max_batches,
        )


if __name__ == "__main__":
    main()
