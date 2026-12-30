import argparse
from datetime import datetime, timezone, timedelta
import time
from gemini_client import GeminiClient
from mailer import build_daily_email_html, build_saturday_email_html, send_html_email
from news_fetcher import fetch_backfill_news, fetch_recent_news, fetch_unlisted_major_news
from scorer import analyze_brand_events, analyze_unlisted_alerts, enrich_brand_profile
from sheets_client import SheetsClient
from tier_config import TierController

TZ_TAIPEI = timezone(timedelta(hours=8))

ALERT_KEYWORDS = (
    "食安", "下架", "裁罰", "違規", "過期", "黑心", "爭議", "道歉", "外洩", "回收",
    "檢驗", "賠償", "退換貨", "良心", "詐欺", "污染", "職災", "欠薪", "霸凌", "性騷",
    "誇大", "廣告不實", "標示", "退訂", "假促銷", "暗黑", "駭客", "外流", "勒索",
    "盜用", "掏空", "賄賂", "包庇", "濫訴",
    "自主回収", "行政処分", "不祥事", "炎上", "謝罪", "流出", "景品表示法", "不正", "漏洩", "ハッキング",
    "scandal", "privacy", "fine", "lawsuit", "recall", "apology", "leak", "breach",
    "hack", "ransomware", "misleading", "false advertising", "dark pattern", "fraud", "bribery",
)


def _has_alert_keyword(news_items):
    for it in news_items:
        title = str(it.get("title", "")).lower()
        if any(kw.lower() in title for kw in ALERT_KEYWORDS):
            return True
    return False


def _sync_tier_degradation(tier: TierController, gemini: GeminiClient) -> None:
    if gemini.quota_degraded and tier.downgrade_to_free("偵測到連續 429 限流或額度異常"):
        gemini.rate_limit_backoff = tier.profile.rate_limit_backoff_sec


def _needs_profile_enrichment(brand: dict) -> bool:
    for field in ("Search_Keywords", "Category", "Parent_Group", "Affiliates", "Lang"):
        if not str(brand.get(field, "")).strip():
            return True
    return False


def run_daily():
    today_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
    tier = TierController()
    sheets = SheetsClient()
    gemini = GeminiClient(rate_limit_backoff=tier.profile.rate_limit_backoff_sec)

    brands = sheets.get_brands()
    events = sheets.get_events()

    pending = [b for b in brands if b.get("Status") == "PENDING_BACKFILL"]
    monitoring = [b for b in brands if b.get("Status") == "MONITORING"]

    backfill_results = []
    monitoring_hits = []
    api_called = False

    if pending:
        existing_groups = [str(b.get("Parent_Group", "")).strip() for b in brands if str(b.get("Parent_Group", "")).strip()]
        existing_categories = [str(b.get("Category", "")).strip() for b in brands if str(b.get("Category", "")).strip()]

        # 依 TIER_MODE 決定單次回補家數（FREE 最多 2 家、PRO 最多 5 家；遇限流自動降回 FREE 上限）
        for idx, brand in enumerate(pending):
            if idx >= tier.profile.max_backfill_per_run:
                break
            if not tier.can_call_api():
                print(f"[Daily] 已達本輪 API 呼叫上限 ({tier.profile.max_api_calls_per_run})，提前結束回補。")
                break

            # 若新品牌僅填品牌名稱（其他欄位留空），先呼叫 AI 自動補齊並寫回 Brands
            if _needs_profile_enrichment(brand):
                if api_called:
                    time.sleep(tier.profile.call_interval_sec)
                print(f"[Daily] 偵測到新品牌缺漏欄位，自動呼叫 AI 補齊資料 [{tier.profile.name}]: {brand['Brand_Name']}")
                try:
                    tier.record_api_call()
                    api_called = True
                    enriched = enrich_brand_profile(gemini, brand, existing_groups, existing_categories)
                    brand = sheets.update_brand_metadata(brand, enriched)
                    if brand.get("Parent_Group") and brand["Parent_Group"] not in existing_groups:
                        existing_groups.append(brand["Parent_Group"])
                    if brand.get("Category") and brand["Category"] not in existing_categories:
                        existing_categories.append(brand["Category"])
                except RuntimeError as exc:
                    print(f"[Daily] ⚠️ 自動補齊 {brand['Brand_Name']} 失敗（保留 PENDING_BACKFILL 待下次重試）: {exc}")
                    tier.downgrade_to_free(f"品牌資料補齊失敗: {exc}")
                    gemini.rate_limit_backoff = tier.profile.rate_limit_backoff_sec
                    break
                _sync_tier_degradation(tier, gemini)
                if not tier.can_call_api():
                    print(f"[Daily] 已達本輪 API 呼叫上限 ({tier.profile.max_api_calls_per_run})，已完成資料補齊，歷史回補留待下次。")
                    break

            if api_called:
                time.sleep(tier.profile.call_interval_sec)
            target_total = min(tier.profile.max_backfill_per_run, len(pending))
            print(f"[Daily] 回補歷史事件 ({idx + 1}/{target_total}) [{tier.profile.name}]: {brand['Brand_Name']}")
            news = fetch_backfill_news(
                brand,
                max_items_per_query=tier.profile.backfill_max_items_per_query,
                deep_backfill=tier.profile.deep_backfill,
            )
            brand_evs = [e for e in events if e.get("Brand_ID") == brand["Brand_ID"]]
            try:
                tier.record_api_call()
                api_called = True
                new_evs = analyze_brand_events(
                    gemini,
                    brand,
                    news,
                    brand_evs,
                    max_events=tier.profile.backfill_max_events,
                    max_news_items=tier.profile.compact_news_limit,
                )
            except RuntimeError as exc:
                print(f"[Daily] ⚠️ 回補 {brand['Brand_Name']} 失敗（保留 PENDING_BACKFILL 待下次重試）: {exc}")
                tier.downgrade_to_free(f"回補呼叫失敗: {exc}")
                gemini.rate_limit_backoff = tier.profile.rate_limit_backoff_sec
                break
            _sync_tier_degradation(tier, gemini)
            sheets.append_events(brand, new_evs)
            updated_brand = sheets.update_brand_after_scan(brand, new_evs, mark_monitored=True)
            backfill_results.append({"brand": updated_brand, "events": new_evs})

    if (not pending) or tier.profile.allow_parallel_monitoring:
        # 常態監控期（或 PRO 建檔並行模式）：先用關鍵字快篩標題，命中才呼叫 Gemini
        for brand in monitoring:
            if pending and not tier.profile.allow_parallel_monitoring:
                print("[Daily] 已降級為 FREE 模式，建檔期間暫停並行 48h 監控掃描。")
                break
            if not tier.can_call_api():
                print(f"[Daily] 已達本輪 API 呼叫上限 ({tier.profile.max_api_calls_per_run})，停止剩餘 48h 掃描。")
                break
            news = fetch_recent_news(brand, hours=48, max_items_per_query=tier.profile.recent_max_items_per_query)
            if not news:
                continue
            if tier.profile.require_keyword_filter and not _has_alert_keyword(news):
                continue
            if api_called:
                time.sleep(tier.profile.call_interval_sec)
            print(f"[Daily] 關鍵字命中，呼叫 AI 分析 [{tier.profile.name}]: {brand['Brand_Name']}")
            brand_evs = [e for e in events if e.get("Brand_ID") == brand["Brand_ID"]]
            try:
                tier.record_api_call()
                api_called = True
                new_evs = analyze_brand_events(
                    gemini,
                    brand,
                    news,
                    brand_evs,
                    max_events=2,
                    max_news_items=tier.profile.compact_news_limit,
                )
            except RuntimeError as exc:
                print(f"[Daily] ⚠️ 48h 掃描 {brand['Brand_Name']} 失敗，安全降級並跳過剩餘掃描: {exc}")
                tier.downgrade_to_free(f"48h 監控呼叫失敗: {exc}")
                gemini.rate_limit_backoff = tier.profile.rate_limit_backoff_sec
                break
            _sync_tier_degradation(tier, gemini)
            if new_evs:
                sheets.append_events(brand, new_evs)
                updated_brand = sheets.update_brand_after_scan(brand, new_evs, mark_monitored=False)
                monitoring_hits.append({"brand": updated_brand, "events": new_evs})

    unlisted_alerts = []
    if tier.can_call_api():
        if api_called:
            time.sleep(tier.profile.call_interval_sec)
        unlisted_news = fetch_unlisted_major_news()
        existing_unlisted = sheets.get_unlisted_alerts()
        monitored_names = [b["Brand_Name"] for b in brands]
        try:
            tier.record_api_call()
            unlisted_alerts = analyze_unlisted_alerts(
                gemini,
                monitored_names,
                unlisted_news,
                existing_alerts=existing_unlisted,
                max_news_items=tier.profile.unlisted_news_limit,
            )
        except RuntimeError as exc:
            print(f"[Daily] ⚠️ 名單外警報分析失敗（已略過以免中斷重算與備份）: {exc}")
            tier.downgrade_to_free(f"名單外警報呼叫失敗: {exc}")
        _sync_tier_degradation(tier, gemini)
        sheets.append_unlisted_alerts(unlisted_alerts)
    else:
        print(f"[Daily] 已達本輪 API 呼叫上限 ({tier.profile.max_api_calls_per_run})，略過名單外警報分析。")

    sheets.recalculate_all_brands()
    sheets.export_backups()

    remaining_pending = max(0, len(pending) - len(backfill_results))
    if backfill_results or monitoring_hits or unlisted_alerts:
        html = build_daily_email_html(
            today_str, backfill_results, monitoring_hits, unlisted_alerts, remaining_pending
        )
        send_html_email(f"📡 品牌行為觀察雷達日報 ({today_str})", html)
    else:
        print("[Daily] 今日無待回補品牌且無新重大事件，跳過寄信。")

def run_saturday():
    today_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
    sheets = SheetsClient()
    brands = sheets.recalculate_all_brands()
    events = sheets.get_events()
    weights = sheets.get_weights()
    sheets.export_backups()
    html = build_saturday_email_html(today_str, brands, events, weights)
    send_html_email(f"📊 週六品牌雷達彙整 ({today_str})", html)

def run_recalculate():
    sheets = SheetsClient()
    sheets.recalculate_all_brands()
    sheets.export_backups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["daily", "saturday", "recalculate"], required=True)
    args = parser.parse_args()
    if args.mode == "daily":
        run_daily()
    elif args.mode == "saturday":
        run_saturday()
    else:
        run_recalculate()

