import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List
import gspread
from google.oauth2.service_account import Credentials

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
    ["食安-明知故意", 1.0, "明知有問題仍出貨/改標；累計達 2 次觸發黑名單"],
    ["食安-監督不周", 1.0, "誤用黑心供應商原料/把關不周；累計達 5 次觸發黑名單"],
    ["隱私詐欺", 1.0, "未經同意盜用個資、演算法操控、定價詐欺"],
    ["環境破壞", 1.0, "偷排廢水廢氣、有害污染"],
    ["領導人道德", 1.0, "重大違法醜聞、歧視言論、包庇犯罪"],
    ["危機處理負面", 1.0, "推卸責任、提告吹哨者、口頭道歉卻累犯"],
    ["勞資", 1.0, "一般超時/欠薪爭議（勞工可離職反映，基準分較低）"],
    ["對客戶好", 1.0, "提升消費者安全/便利/體驗、主動退換貨賠償"],
    ["危機處理正面", 1.0, "主動預防性下架、實質補救與制度修正"],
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
        self._ensure_sheets()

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

        if len(self.weights_ws.get_all_records()) == 0:
            self.weights_ws.append_rows(DEFAULT_WEIGHTS)
            print("[SheetsClient] 已自動建立 Weights 權重設定分頁。")

        if len(self.brands_ws.get_all_records()) == 0:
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
                print(f"[SheetsClient] 已自動匯入 {len(rows)} 筆初始品牌至 Brands 分頁。")

    def get_weights(self) -> Dict[str, float]:
        weights: Dict[str, float] = {}
        for row in self.weights_ws.get_all_records():
            cat = str(row.get("Category", "")).strip()
            if not cat:
                continue
            try:
                weights[cat] = float(row.get("Multiplier", 1.0))
            except (TypeError, ValueError):
                weights[cat] = 1.0
        # 相容舊資料類別名稱
        if "食安健康" not in weights:
            weights["食安健康"] = weights.get("食安-監督不周", 1.0)
        if "公益誠信" not in weights:
            weights["公益誠信"] = weights.get("公益回饋", 1.0)
        return weights

    def get_brands(self) -> List[Dict[str, Any]]:
        rows = self.brands_ws.get_all_records()
        for idx, r in enumerate(rows, start=2):
            r["_row_idx"] = idx
            if not str(r.get("Status", "")).strip():
                r["Status"] = "PENDING_BACKFILL"
            if str(r.get("Current_Score", "")).strip() == "":
                r["Current_Score"] = 60
            if str(r.get("Food_Safety_Count", "")).strip() == "":
                r["Food_Safety_Count"] = 0
        return rows

    def get_events(self) -> List[Dict[str, Any]]:
        return self.events_ws.get_all_records()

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
        for ev in new_events:
            rows.append([
                ev["event_id"], brand_row["Brand_ID"], brand_row["Brand_Name"],
                str(ev.get("event_year", "")), str(ev.get("event_date", "")),
                ev.get("category", ""), "TRUE" if ev.get("is_food_safety") else "FALSE",
                ev.get("what_happened", ""), ev.get("response_attitude", ""),
                int(ev.get("score_delta", 0)), ev.get("source_name", ""),
                ev.get("source_url", ""), now_str
            ])
        self.events_ws.append_rows(rows)

    def _normalize_food_safety_type(self, category: str, is_food_safety: Any) -> str:
        cat = str(category or "").strip()
        if "明知" in cat or "故意" in cat:
            return "intentional"
        if "監督" in cat or "供應商" in cat or "食安" in cat:
            return "supplier"
        if str(is_food_safety).strip().upper() == "TRUE":
            return "supplier"
        return ""

    def update_brand_after_scan(self, brand_row: Dict, new_events: List[Dict], mark_monitored: bool = False) -> Dict:
        weights = self.get_weights()
        score = float(brand_row.get("Current_Score", 60))
        fs_total = int(brand_row.get("Food_Safety_Count", 0))
        red_flag = brand_row.get("Red_Flag_Status", "NORMAL") or "NORMAL"
        red_reason = brand_row.get("Red_Flag_Reason", "")

        for ev in new_events:
            cat = ev.get("category", "")
            mult = weights.get(cat, 1.0)
            score += int(ev.get("score_delta", 0)) * mult
            if self._normalize_food_safety_type(cat, ev.get("is_food_safety")):
                fs_total += 1
            if ev.get("trigger_red_flag"):
                red_flag = "BLACKLISTED"
                red_reason = ev.get("red_flag_reason") or ev.get("what_happened", "")

        final_score = int(round(score))
        status = "MONITORING" if mark_monitored else brand_row.get("Status", "MONITORING")
        now_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
        row_idx = brand_row["_row_idx"]

        self.brands_ws.update(
            f"H{row_idx}:M{row_idx}",
            [[status, final_score, fs_total, red_flag, red_reason, now_str]]
        )
        brand_row.update({
            "Status": status, "Current_Score": final_score, "Food_Safety_Count": fs_total,
            "Red_Flag_Status": red_flag, "Red_Flag_Reason": red_reason, "Last_Updated": now_str
        })
        return brand_row

    def recalculate_all_brands(self) -> List[Dict[str, Any]]:
        """依據 Weights 分頁倍率與所有歷史 Events，重新計算全部品牌總分與食安紅線。"""
        weights = self.get_weights()
        brands = self.get_brands()
        events = self.get_events()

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
            score = 60.0
            fs_intentional = 0
            fs_supplier = 0

            for ev in b_evs:
                cat = str(ev.get("Category", "")).strip()
                try:
                    raw_delta = float(ev.get("Score_Delta", 0))
                except (TypeError, ValueError):
                    raw_delta = 0.0
                score += raw_delta * weights.get(cat, 1.0)

                fs_type = self._normalize_food_safety_type(cat, ev.get("Is_Food_Safety"))
                if fs_type == "intentional":
                    fs_intentional += 1
                elif fs_type == "supplier":
                    fs_supplier += 1

            final_score = int(round(score))
            fs_total = fs_intentional + fs_supplier
            red_flag = b.get("Red_Flag_Status", "NORMAL") or "NORMAL"
            red_reason = str(b.get("Red_Flag_Reason", "")).strip()

            reasons = []
            if fs_intentional >= FOOD_SAFETY_INTENTIONAL_LIMIT:
                reasons.append(f"食安明知故意累計 {fs_intentional} 次（達 {FOOD_SAFETY_INTENTIONAL_LIMIT} 次紅線）")
            if fs_supplier >= FOOD_SAFETY_SUPPLIER_LIMIT:
                reasons.append(f"食安監督不周累計 {fs_supplier} 次（達 {FOOD_SAFETY_SUPPLIER_LIMIT} 次紅線）")

            if reasons:
                red_flag = "BLACKLISTED"
                red_reason = "；".join(reasons)

            status = b.get("Status", "PENDING_BACKFILL")
            updates.append([status, final_score, fs_total, red_flag, red_reason, now_str])
            b.update({
                "Current_Score": final_score, "Food_Safety_Count": fs_total,
                "Red_Flag_Status": red_flag, "Red_Flag_Reason": red_reason, "Last_Updated": now_str
            })

        if updates:
            end_row = 1 + len(updates)
            self.brands_ws.update(f"H2:M{end_row}", updates)
            print(f"[SheetsClient] 已依最新 Weights 完成 {len(updates)} 個品牌分數與紅線重算。")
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

    def export_backups(self) -> None:
        Path("data").mkdir(exist_ok=True)
        brands = self.brands_ws.get_all_records()
        events = self.events_ws.get_all_records()
        Path("data/brands_backup.json").write_text(
            json.dumps(brands, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        Path("data/events_backup.json").write_text(
            json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8"
        )
