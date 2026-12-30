import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
import gspread
from google.oauth2.service_account import Credentials
from scoring_engine import (
    FOOD_SAFETY_INTENTIONAL_LIMIT,
    FOOD_SAFETY_SUPPLIER_LIMIT,
    evaluate_brand_events,
    get_time_decay_mode,
    normalize_food_safety_type,
)

TZ_TAIPEI = timezone(timedelta(hours=8))

BRANDS_HEADERS = [
    "Brand_ID", "Brand_Name", "Search_Keywords", "Category", "Parent_Group",
    "Affiliates", "Lang", "Status", "Current_Score", "Food_Safety_Count",
    "Red_Flag_Status", "Red_Flag_Reason", "Last_Updated"
]
EVENTS_HEADERS = [
    "Event_ID", "Brand_ID", "Brand_Name", "Event_Year", "Event_Date",
    "Category", "Is_Food_Safety", "What_Happened", "Response_Attitude",
    "Score_Delta", "Source_Name", "Source_URL", "Recorded_At"
]
UNLISTED_HEADERS = [
    "Recorded_At", "Brand_Name", "Event_Year", "What_Happened",
    "Response_Attitude", "Source_Name", "Source_URL"
]
WEIGHTS_HEADERS = ["Category", "Multiplier", "Note"]

DEFAULT_WEIGHTS = [
    ["食安-明知故意", 1.0, "明知有問題仍出貨/改標；不分年份累計達 2 次觸發紅線"],
    ["食安-監督不周", 1.0, "誤用黑心供應商原料/把關不周；近 5 年累計達 5 次觸發黑名單"],
    ["隱私-故意盜賣", 1.0, "主動販售個資、未經同意盜用資料、演算法惡意操控或定價詐欺（累犯無悔改可觸發紅線）"],
    ["隱私-資安疏失", 1.0, "遭駭外洩且有明顯防護疏失（明碼/未修漏洞/源頭系統商）或隱匿拖延；近 5 年累計達 5 次觸發黑名單"],
    ["環境破壞", 1.0, "偷排廢水廢氣、有害污染"],
    ["誠信-行銷與標示", 1.0, "誇大療效/廣告不實裁罰、成分或容量標示不符、假促銷或暗黑模式退訂陷阱"],
    ["高層-詐欺與盜用", 1.0, "盜用販售個資、財務造假、掏空、系統性欺騙（累犯無悔改可觸發紅線）"],
    ["高層-重大犯罪與包庇", 1.0, "賄賂官員、暴力/性犯罪、酒駕肇逃、包庇違法（可觸發紅線）"],
    ["高層-打壓與濫訴", 1.0, "提告吹哨者、揭露真相的消費者或記者、阻礙調查"],
    ["高層-性騷與霸凌", 1.0, "高層涉入職場性騷擾或嚴重霸凌、知情包庇（扣分記帳，不單獨直接封殺）"],
    ["高層-爭議言論", 1.0, "創始人/高層歧視、失言或爭議政治表態（不觸發紅線，可自行調為 0~0.3）"],
    ["危機處理負面", 1.0, "推卸責任、口頭道歉卻累犯"],
    ["勞資", 1.0, "一般超時/欠薪爭議（勞工可離職反映，基準分較低）"],
    ["對客戶好", 1.0, "提升消費者安全/便利/體驗、主動退換貨賠償"],
    ["危機處理正面", 1.0, "未被踢爆即主動召回（+3~+8）或被踢爆後迅速補救"],
    ["自願環保", 1.0, "非法規強制、自發性環保投入（法定要求不計分）"],
    ["公益回饋", 1.0, "針對無關第三人的純公益捐款或無償援助"],
]


FOOD_SAFETY_INTENTIONAL_LIMIT = 2
FOOD_SAFETY_SUPPLIER_LIMIT = 5


class SheetsClient:
    def __init__(self):
        sa_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
        sheet_id = os.environ.get("SPREADSHEET_ID", "")
        if not sa_json or not sheet_id:
            raise ValueError("缺少 GOOGLE_SERVICE_ACCOUNT_JSON 或 SPREADSHEET_ID")
        info = json.loads(sa_json)
        creds = Credentials.from_service_account_info(
            info,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        gc = gspread.authorize(creds)
        self.book = gc.open_by_key(sheet_id)
        self._weights_cache: Optional[Dict[str, float]] = None
        self._brands_cache: Optional[List[Dict[str, Any]]] = None
        self._events_cache: Optional[List[Dict[str, Any]]] = None
        self._ensure_sheets()

    def invalidate_cache(self) -> None:
        """清空單次執行記憶體快取（例如外部直接操作 worksheet 後呼叫）。"""
        self._weights_cache = None
        self._brands_cache = None
        self._events_cache = None

    def _get_or_create_ws(self, title: str, headers: List[str]):
        try:
            ws = self.book.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title=title, rows=500, cols=len(headers) + 2)
            ws.append_row(headers)
        existing_headers = ws.row_values(1)
        if not existing_headers:
            ws.append_row(headers)
        return ws

    def _ensure_sheets(self):
        self.brands_ws = self._get_or_create_ws("Brands", BRANDS_HEADERS)
        self.events_ws = self._get_or_create_ws("Events", EVENTS_HEADERS)
        self.unlisted_ws = self._get_or_create_ws("Unlisted_Alerts", UNLISTED_HEADERS)
        self.weights_ws = self._get_or_create_ws("Weights", WEIGHTS_HEADERS)

        self.sync_missing_weights()

        if not self.brands_ws.row_values(2):
            init_path = Path("data/initial_brands.json")
            if init_path.exists():
                items = json.loads(init_path.read_text(encoding="utf-8"))
                now_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
                rows = []
                for it in items:
                    rows.append([
                        it["Brand_ID"], it["Brand_Name"], it["Search_Keywords"],
                        it["Category"], it["Parent_Group"], it["Affiliates"],
                        it.get("Lang", "zh-TW"), "PENDING_BACKFILL", 60, 0,
                        "NORMAL", "", now_str
                    ])
                self.brands_ws.append_rows(rows)
                self._brands_cache = None
                print(f"[SheetsClient] 已自動匯入 {len(rows)} 筆初始品牌至 Brands 分頁。")

    def _build_weights_dict(self, rows: List[Dict[str, Any]]) -> Dict[str, float]:
        weights: Dict[str, float] = {}
        for row in rows:
            cat = str(row.get("Category", "")).strip()
            if not cat:
                continue
            try:
                weights[cat] = float(row.get("Multiplier", 1.0))
            except (TypeError, ValueError):
                weights[cat] = 1.0
        # 相容舊資料類別名稱（不報錯、保留既有設定）
        if "食安健康" not in weights:
            weights["食安健康"] = weights.get("食安-監督不周", 1.0)
        if "公益誠信" not in weights:
            weights["公益誠信"] = weights.get("公益回饋", 1.0)
        if "領導人道德" not in weights:
            weights["領導人道德"] = 1.0
        if "隱私詐欺" not in weights:
            weights["隱私詐欺"] = 1.0
        return weights

    def sync_missing_weights(self) -> int:
        """安全補齊 Weights 分頁中缺少的預設類別（不覆蓋、不刪除任何既有倍率與舊類別）。"""
        existing_rows = self.weights_ws.get_all_records()
        existing_cats = {str(r.get("Category", "")).strip() for r in existing_rows if str(r.get("Category", "")).strip()}
        missing_rows = [row for row in DEFAULT_WEIGHTS if row[0] not in existing_cats]
        all_rows = list(existing_rows)
        if missing_rows:
            self.weights_ws.append_rows(missing_rows)
            for row in missing_rows:
                all_rows.append({"Category": row[0], "Multiplier": row[1], "Note": row[2]})
            print(f"[SheetsClient] 已安全補齊 {len(missing_rows)} 筆缺漏 Weights 類別（未更動既有倍率）。")
        self._weights_cache = self._build_weights_dict(all_rows)
        return len(missing_rows)

    def get_weights(self, force_refresh: bool = False) -> Dict[str, float]:
        if force_refresh or self._weights_cache is None:
            self._weights_cache = self._build_weights_dict(self.weights_ws.get_all_records())
        return dict(self._weights_cache)

    def get_brands(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        if force_refresh or self._brands_cache is None:
            rows = self.brands_ws.get_all_records()
            for idx, r in enumerate(rows, start=2):
                r["_row_idx"] = idx
                if not str(r.get("Status", "")).strip():
                    r["Status"] = "PENDING_BACKFILL"
                if str(r.get("Current_Score", "")).strip() == "":
                    r["Current_Score"] = 60
                if str(r.get("Food_Safety_Count", "")).strip() == "":
                    r["Food_Safety_Count"] = 0
                if "Key_Partners" not in r:
                    r["Key_Partners"] = ""
            self._brands_cache = rows
        return [dict(r) for r in self._brands_cache]

    def get_events(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        if force_refresh or self._events_cache is None:
            self._events_cache = self.events_ws.get_all_records()
        return [dict(e) for e in self._events_cache]

    def _sync_brand_cache_row(self, row_idx: int, updates: Dict[str, Any]) -> None:
        if self._brands_cache is None:
            return
        for cached in self._brands_cache:
            if cached.get("_row_idx") == row_idx:
                cached.update(updates)
                return

    def get_unlisted_alerts(self) -> List[Dict[str, Any]]:
        return self.unlisted_ws.get_all_records()

    def _sanitize_cell_text(self, value: Any) -> str:
        s = str("" if value is None else value).strip()
        if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + s
        return s

    def _make_brand_id(self, brand_name: str) -> str:
        ascii_id = re.sub(r"[^a-z0-9]+", "_", str(brand_name or "").lower()).strip("_")
        if len(ascii_id) >= 3:
            return ascii_id[:28]
        digest = hashlib.sha256(str(brand_name or "").encode("utf-8")).hexdigest()[:12]
        return f"brand_{digest}"

    def update_brand_metadata(self, brand_row: Dict[str, Any], enriched: Dict[str, str]) -> Dict[str, Any]:
        """僅填補 Brands 中原本空白的元資料欄位（不覆寫使用者已手動填寫的欄位）。"""
        brand_name = str(brand_row.get("Brand_Name", "")).strip()
        brand_id = str(brand_row.get("Brand_ID", "")).strip() or self._make_brand_id(brand_name)

        merged = {
            "Brand_ID": brand_id,
            "Brand_Name": brand_name,
            "Search_Keywords": str(brand_row.get("Search_Keywords", "")).strip() or enriched.get("Search_Keywords") or brand_name,
            "Category": str(brand_row.get("Category", "")).strip() or enriched.get("Category") or "其他",
            "Parent_Group": str(brand_row.get("Parent_Group", "")).strip() or enriched.get("Parent_Group") or brand_name,
            "Affiliates": str(brand_row.get("Affiliates", "")).strip() or enriched.get("Affiliates") or brand_name,
            "Lang": str(brand_row.get("Lang", "")).strip() or enriched.get("Lang") or "zh-TW",
        }
        row_idx = brand_row["_row_idx"]
        self.brands_ws.update(
            f"A{row_idx}:G{row_idx}",
            [[
                self._sanitize_cell_text(merged["Brand_ID"]),
                self._sanitize_cell_text(merged["Brand_Name"]),
                self._sanitize_cell_text(merged["Search_Keywords"]),
                self._sanitize_cell_text(merged["Category"]),
                self._sanitize_cell_text(merged["Parent_Group"]),
                self._sanitize_cell_text(merged["Affiliates"]),
                self._sanitize_cell_text(merged["Lang"]),
            ]],
        )
        brand_row.update(merged)
        self._sync_brand_cache_row(row_idx, merged)
        print(
            f"[SheetsClient] 已自動補齊品牌資料: {merged['Brand_Name']} "
            f"(分類={merged['Category']}, 集團={merged['Parent_Group']}, 語系={merged['Lang']})"
        )
        return brand_row

    def append_events(self, brand_row: Dict, new_events: List[Dict]) -> None:
        if not new_events:
            return
        now_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d %H:%M")
        rows = []
        cached_dicts = []
        for ev in new_events:
            row_vals = [
                ev["event_id"], brand_row["Brand_ID"], brand_row["Brand_Name"],
                str(ev.get("event_year", "")), str(ev.get("event_date", "")),
                ev.get("category", ""), "TRUE" if ev.get("is_food_safety") else "FALSE",
                ev.get("what_happened", ""), ev.get("response_attitude", ""),
                int(ev.get("score_delta", 0)), ev.get("source_name", ""),
                ev.get("source_url", ""), now_str
            ]
            rows.append(row_vals)
            cached_dicts.append(dict(zip(EVENTS_HEADERS, row_vals)))
        self.events_ws.append_rows(rows)
        if self._events_cache is not None:
            self._events_cache.extend(cached_dicts)

    def _normalize_food_safety_type(self, category: str, is_food_safety: Any) -> str:
        return normalize_food_safety_type(category, is_food_safety)

    def update_brand_after_scan(self, brand_row: Dict, new_events: List[Dict], mark_monitored: bool = False) -> Dict:
        weights = self.get_weights()
        all_events = self.get_events()
        bid = str(brand_row.get("Brand_ID", "")).strip()
        b_evs = [ev for ev in all_events if str(ev.get("Brand_ID", "")).strip() == bid]

        eval_res = evaluate_brand_events(brand_row, b_evs, weights)
        final_score = eval_res["final_score"]
        fs_total = eval_res["fs_total"]
        red_flag = eval_res["red_flag"]
        red_reason = eval_res["red_reason"]

        for ev in new_events:
            if ev.get("trigger_red_flag") and str(ev.get("category", "")).strip() != "高層-爭議言論":
                red_flag = "BLACKLISTED"
                red_reason = ev.get("red_flag_reason") or ev.get("what_happened", "")

        status = "MONITORING" if mark_monitored else brand_row.get("Status", "MONITORING")
        now_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
        row_idx = brand_row["_row_idx"]

        self.brands_ws.update(
            f"H{row_idx}:M{row_idx}",
            [[status, final_score, fs_total, red_flag, red_reason, now_str]]
        )
        updated_fields = {
            "Status": status, "Current_Score": final_score, "Food_Safety_Count": fs_total,
            "Red_Flag_Status": red_flag, "Red_Flag_Reason": red_reason, "Last_Updated": now_str
        }
        brand_row.update(updated_fields)
        self._sync_brand_cache_row(row_idx, updated_fields)
        return brand_row

    def recalculate_all_brands(self, decay_mode: str = "", force_refresh: bool = False) -> List[Dict[str, Any]]:
        """依據 Weights 分頁倍率、時間衰減（原諒機制）與歷史 Events，重算全部品牌總分與紅線。"""
        mode = get_time_decay_mode(decay_mode)
        weights = self.get_weights(force_refresh=force_refresh)
        brands = self.get_brands(force_refresh=force_refresh)
        events = self.get_events(force_refresh=force_refresh)

        events_by_brand: Dict[str, List[Dict]] = {}
        for ev in events:
            bid = str(ev.get("Brand_ID", "")).strip()
            if bid:
                events_by_brand.setdefault(bid, []).append(ev)

        now_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
        updates = []
        for b in brands:
            bid = str(b.get("Brand_ID", "")).strip()
            b_evs = events_by_brand.get(bid, [])
            eval_res = evaluate_brand_events(b, b_evs, weights, decay_mode=mode)

            status = b.get("Status", "PENDING_BACKFILL")
            updates.append([
                status,
                eval_res["final_score"],
                eval_res["fs_total"],
                eval_res["red_flag"],
                eval_res["red_reason"],
                now_str,
            ])
            b.update({
                "Current_Score": eval_res["final_score"],
                "Food_Safety_Count": eval_res["fs_total"],
                "Red_Flag_Status": eval_res["red_flag"],
                "Red_Flag_Reason": eval_res["red_reason"],
                "Last_Updated": now_str,
            })

        if updates:
            end_row = 1 + len(updates)
            self.brands_ws.update(f"H2:M{end_row}", updates)
            print(f"[SheetsClient] 已依最新 Weights 與時間衰減模式 ({mode}) 完成 {len(updates)} 個品牌分數與紅線重算。")
        self._brands_cache = [dict(b) for b in brands]
        return brands

    def append_unlisted_alerts(self, alerts: List[Dict]) -> None:
        if not alerts:
            return
        now_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d %H:%M")
        rows = [
            [
                now_str, a.get("brand_name", ""), str(a.get("event_year", "")),
                a.get("what_happened", ""), a.get("response_attitude", ""),
                a.get("source_name", ""), a.get("source_url", "")
            ]
            for a in alerts
        ]
        self.unlisted_ws.append_rows(rows)

    def export_backups(
        self,
        brands: Optional[List[Dict[str, Any]]] = None,
        events: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        Path("data").mkdir(exist_ok=True)
        raw_brands = brands if brands is not None else self.get_brands()
        clean_brands = [{k: v for k, v in b.items() if k != "_row_idx"} for b in raw_brands]
        raw_events = events if events is not None else self.get_events()
        Path("data/brands_backup.json").write_text(
            json.dumps(clean_brands, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        Path("data/events_backup.json").write_text(
            json.dumps(raw_events, ensure_ascii=False, indent=2), encoding="utf-8"
        )
