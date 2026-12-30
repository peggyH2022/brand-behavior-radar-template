import html as _html
import os
import smtplib
from email.message import EmailMessage
from typing import Any, Dict, List, Optional
from scoring_engine import (
    ANNUAL_POSITIVE_CAP,
    classify_group_taint,
    evaluate_brand_events,
    get_time_decay_mode,
    match_blacklisted_partners,
)


def _esc(val: Any) -> str:
    return _html.escape(str("" if val is None else val), quote=True)


def _safe_url(url: Any) -> str:
    u = str("" if url is None else url).strip()
    if u.lower().startswith(("http://", "https://")):
        return _html.escape(u, quote=True)
    return ""


def _render_source_link(url: Any, name: Any, default_label: str = "來源") -> str:
    label = _esc(name or default_label)
    safe = _safe_url(url)
    return f"<a href='{safe}'>{label}</a>" if safe else label

def is_email_enabled() -> bool:
    raw = os.environ.get("ENABLE_EMAIL", "true").strip().lower()
    return raw not in ("false", "0", "no", "off")


def send_html_email(subject: str, html_body: str) -> None:
    if not is_email_enabled():
        print(f"[Mailer] ENABLE_EMAIL=false，已略過寄信: {subject}")
        return
    user = os.environ.get("GMAIL_USER", "").strip()
    pwd = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    recipient = os.environ.get("RECIPIENT_EMAIL", "").strip() or user
    if not user or not pwd:
        print(f"[Mailer] 未設定 GMAIL_USER 或 GMAIL_APP_PASSWORD，自動略過寄信: {subject}")
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = recipient
    msg.set_content("請使用支援 HTML 的郵件閱讀器查看此電子報。")
    msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
            smtp.login(user, pwd)
            smtp.send_message(msg)
        print(f"[Mailer] 已透過 465 SSL 成功寄出信件: {subject}")
    except Exception as exc_ssl:
        print(f"[Mailer] 465 SSL 失敗 ({exc_ssl})，改試 587 STARTTLS...")
        try:
            with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(user, pwd)
                smtp.send_message(msg)
            print(f"[Mailer] 已透過 587 STARTTLS 成功寄出信件: {subject}")
        except Exception as exc_tls:
            print(f"[Mailer] ⚠️ 寄信失敗（已略過以免影響資料庫備份）: {exc_tls}")


def build_daily_email_html(
    date_str: str,
    backfill_results: List[Dict],
    monitoring_hits: List[Dict],
    unlisted_alerts: List[Dict],
    pending_count: int,
) -> str:
    sections = [
        f"<h2>📡 品牌行為觀察雷達日報 ({_esc(date_str)})</h2>",
        f"<p style='color:#555;'>目前待回補歷史品牌剩餘：<b>{pending_count}</b> 家</p>",
    ]

    if backfill_results:
        sections.append("<h3>🏛️ 歷史畫像回補（本次建檔）</h3>")
        for item in backfill_results:
            b = item["brand"]
            evs = item["events"]
            badge = "🚫 黑名單" if b.get("Red_Flag_Status") == "BLACKLISTED" else f"目前總分：{_esc(b.get('Current_Score'))}"
            sections.append(
                f"<div style='border-left:4px solid #2b6cb0;padding:8px 12px;margin-bottom:14px;background:#f8fafc;'>"
                f"<strong>{_esc(b.get('Brand_Name'))}</strong>（{_esc(b.get('Parent_Group'))}）｜<b>{badge}</b><br>"
                f"<span style='font-size:12px;color:#666;'>關聯品牌：{_esc(b.get('Affiliates', ''))}</span><ul>"
            )
            if not evs:
                sections.append("<li>本次檢索暫無符合計分門檻之重大歷史事件（維持基準分）。</li>")
            for ev in evs:
                link_html = _render_source_link(ev.get("source_url"), ev.get("source_name"))
                sections.append(
                    f"<li><b>[{_esc(ev.get('event_year'))}] {_esc(ev.get('category'))}（{int(ev.get('score_delta', 0)):+d} 分）</b><br>"
                    f"事件：{_esc(ev.get('what_happened'))}<br>"
                    f"處理態度：{_esc(ev.get('response_attitude'))}<br>"
                    f"來源：{link_html}</li>"
                )
            sections.append("</ul></div>")

    if monitoring_hits:
        sections.append("<h3>🚨 監督名單近期動態（48 小時內）</h3>")
        for item in monitoring_hits:
            b = item["brand"]
            for ev in item["events"]:
                link_html = _render_source_link(ev.get("source_url"), ev.get("source_name"))
                sections.append(
                    f"<div style='border-left:4px solid #dd6b20;padding:8px 12px;margin-bottom:10px;background:#fffaf0;'>"
                    f"<strong>{_esc(b.get('Brand_Name'))}</strong>｜<b>{_esc(ev.get('category'))}（{int(ev.get('score_delta', 0)):+d} 分）</b><br>"
                    f"事件：{_esc(ev.get('what_happened'))}<br>處理態度：{_esc(ev.get('response_attitude'))}<br>"
                    f"來源：{link_html}</div>"
                )

    if unlisted_alerts:
        sections.append("<h3>⚠️ 名單外重大突發警報（建議考慮納入監督）</h3>")
        for a in unlisted_alerts:
            link_html = _render_source_link(a.get("source_url"), a.get("source_name"))
            sections.append(
                f"<div style='border-left:4px solid #e53e3e;padding:8px 12px;margin-bottom:10px;background:#fff5f5;'>"
                f"<strong>{_esc(a.get('brand_name'))}</strong>（{_esc(a.get('event_year'))}）<br>"
                f"事件：{_esc(a.get('what_happened'))}<br>處理態度：{_esc(a.get('response_attitude'))}<br>"
                f"來源：{link_html}</div>"
            )

    return "".join(sections)

def _render_partner_alerts(brand_row: Dict, all_brands: List[Dict]) -> str:
    hits = match_blacklisted_partners(brand_row, all_brands)
    if not hits:
        return ""
    blocks = []
    for h in hits:
        note_part = f" — {_esc(h['note'])}" if h.get("note") else ""
        blocks.append(
            f"<div style='margin-top:4px;padding:4px 8px;border-radius:5px;background:#f1f5f9;"
            f"border-left:3px solid #64748b;color:#475569;font-size:12px;'>"
            f"🔗 深度合作提醒：與 <b>{_esc(h['partner'])}</b>（黑名單）有合作{note_part}（不影響評分）</div>"
        )
    return "".join(blocks)


def _render_brand_history(
    brand_row: Dict,
    brand_events: List[Dict],
    weights: Dict[str, float],
    decay_mode: str = "",
    current_year: Optional[int] = None,
) -> str:
    if not brand_events:
        return "<div style='font-size:12px;color:#777;margin-top:4px;'>尚無符合計分門檻之事件紀錄（維持基準分 60）</div>"
    eval_res = evaluate_brand_events(brand_row or {}, brand_events, weights, current_year=current_year, decay_mode=decay_mode)
    capped_years = eval_res.get("capped_positive_years") or {}
    shown_cap_years = set()
    lines = ["<ul style='margin:4px 0 0 18px;padding:0;font-size:13px;'>"]
    for det in eval_res["event_details"]:
        ev = det["event"]
        cat = _esc(det["category"])
        raw_delta = det["raw_delta"]
        mult = det["weight_mult"]
        decay = det["decay_factor"]
        eff = det["effective_delta"]
        recid_note = "（累犯1.0）" if det["is_recidivist"] else ""
        prior_tag = " <span style='color:#6b7280;font-weight:600;'>[前經營團隊紀錄]</span>" if det.get("is_prior_owner") else ""
        cap_note = ""
        yk = det.get("year_key")
        if det.get("year_positive_capped") and yk not in shown_cap_years:
            shown_cap_years.add(yk)
            raw_tot = capped_years.get(yk, {}).get("raw_total", 0)
            cap_note = (
                f" <span style='color:#b7791f;font-size:12px;'>"
                f"（該年正面加分已達 +{ANNUAL_POSITIVE_CAP:g} 上限，原計 +{raw_tot:g}）</span>"
            )
        link_html = _render_source_link(ev.get("Source_URL", ""), ev.get("Source_Name", "來源"))
        lines.append(
            f"<li><b>[{_esc(det['event_year'])}] {cat}</b>{prior_tag}（原始 {raw_delta:+.0f} × {mult} × {decay:g}{recid_note} = <b>{eff:+.1f}</b>）{cap_note}："
            f"{_esc(ev.get('What_Happened', ''))}｜{link_html}</li>"
        )
    lines.append("</ul>")
    return "".join(lines)


def build_saturday_email_html(
    date_str: str,
    brands: List[Dict],
    events: List[Dict] = None,
    weights: Dict[str, float] = None,
    decay_mode: str = "",
) -> str:
    events = events or []
    weights = weights or {}
    mode = get_time_decay_mode(decay_mode)

    events_by_brand: Dict[str, List[Dict]] = {}
    for ev in events:
        bid = str(ev.get("Brand_ID", "")).strip()
        if bid:
            events_by_brand.setdefault(bid, []).append(ev)

    pending = [b for b in brands if b.get("Status") == "PENDING_BACKFILL"]
    monitored = [b for b in brands if b.get("Status") != "PENDING_BACKFILL"]

    html = [f"<h2>📊 週六品牌消費雷達彙整（{_esc(date_str)}）</h2>"]

    # 若仍有待回補品牌：建檔中模式，暫不歸類黑／超亮，僅依分數排序並展開歷程
    if pending:
        html.append(
            f"<div style='background:#edf2f7;border-left:4px solid #4a5568;padding:10px 12px;margin-bottom:14px;'>"
            f"<b>🛠️ 狀態：建檔中（暫不歸類黑名單／超亮名單）</b><br>"
            f"目前已完成歷史建檔：<b>{len(monitored)} / {len(brands)}</b> 家（尚有 <b>{len(pending)}</b> 家待回補）。<br>"
            f"<span style='font-size:12px;color:#555;'>待所有品牌與陳年事件建檔完成後，系統將自動啟用正式黑／留校察看／超亮名單歸類與集團連坐過濾。</span>"
            f"</div>"
        )
        ranked = sorted(monitored, key=lambda x: int(x.get("Current_Score", 60)))
        html.append("<h3>📋 已建檔品牌分數排序（由低至高）</h3>")
        for b in ranked:
            bid = b.get("Brand_ID", "")
            b_evs = events_by_brand.get(bid, [])
            ev_count = len(b_evs)
            rf = str(b.get("Red_Flag_Status", "NORMAL") or "NORMAL").upper()
            flag = " 🚫[黑名單]" if rf == "BLACKLISTED" else (" 🟡[留校察看]" if rf == "PROBATION" else "")
            html.append(
                f"<div style='border:1px solid #e2e8f0;padding:8px 12px;margin-bottom:8px;border-radius:6px;'>"
                f"<b>{_esc(b.get('Brand_Name'))}</b>（集團：{_esc(b.get('Parent_Group', ''))}）｜"
                f"分數：<b>{_esc(b.get('Current_Score', 60))}</b>（累計 {ev_count} 筆事件）{flag}"
                f"{_render_partner_alerts(b, brands)}"
                f"{_render_brand_history(b, b_evs, weights, decay_mode=mode)}"
                f"</div>"
            )
    else:
        # 全部建檔完成：啟用正式歸類、留校察看與強／弱關聯集團連坐過濾
        blacklisted = [b for b in monitored if str(b.get("Red_Flag_Status", "")).upper() == "BLACKLISTED"]
        probation = [b for b in monitored if str(b.get("Red_Flag_Status", "")).upper() == "PROBATION"]
        group_min_score: Dict[str, int] = {}
        for b in monitored:
            g = str(b.get("Parent_Group", "")).strip()
            if g:
                s = int(b.get("Current_Score", 60))
                group_min_score[g] = min(group_min_score.get(g, s), s)

        normal = [
            b for b in monitored
            if str(b.get("Red_Flag_Status", "")).upper() not in ("BLACKLISTED", "PROBATION")
        ]
        lowest = sorted(normal, key=lambda x: int(x.get("Current_Score", 60)))[:5]
        # 強關聯黑名單排除於超亮名單之外；弱關聯則保留候選資格並附黃色提醒
        taint_by_bid = {
            str(b.get("Brand_ID", "")).strip(): classify_group_taint(b, monitored)
            for b in normal
        }
        bright_candidates = [
            b for b in normal
            if taint_by_bid.get(str(b.get("Brand_ID", "")).strip(), {}).get("level") != "strong"
        ]
        brightest = sorted(bright_candidates, key=lambda x: int(x.get("Current_Score", 60)), reverse=True)[:5]

        html.append("<h3 style='color:#c53030;'>🚫 黑名單（一票否決 — 務必避開以下母集團與關聯品牌）</h3>")
        if not blacklisted:
            html.append("<p>目前尚無觸發一票否決紅線之品牌。</p>")
        else:
            for b in blacklisted:
                b_evs = events_by_brand.get(b.get("Brand_ID", ""), [])
                ev_count = len(b_evs)
                html.append(
                    f"<div style='border:1px solid #feb2b2;background:#fff5f5;padding:10px;margin-bottom:8px;border-radius:6px;'>"
                    f"<b>{_esc(b.get('Brand_Name'))}</b>｜總分：<b>{_esc(b.get('Current_Score'))}</b>（累計 {ev_count} 筆事件）｜食安累計：{_esc(b.get('Food_Safety_Count'))} 次<br>"
                    f"紅線原因：{_esc(b.get('Red_Flag_Reason', ''))}<br>"
                    f"<span style='color:#9b2c2c;'><b>連帶避雷子公司／旗下品牌：</b>{_esc(b.get('Affiliates', '無'))}</span>"
                    f"{_render_brand_history(b, b_evs, weights, decay_mode=mode)}</div>"
                )

        if probation:
            html.append("<h3 style='color:#b7791f;'>🟡 留校察看名單（PROBATION — 曾觸發紅線但近 5 年無達標重大負面，持續觀察）</h3>")
            for b in probation:
                b_evs = events_by_brand.get(b.get("Brand_ID", ""), [])
                ev_count = len(b_evs)
                html.append(
                    f"<div style='border-left:4px solid #d69e2e;background:#fffff0;padding:8px 12px;margin-bottom:8px;border-radius:6px;'>"
                    f"<b>{_esc(b.get('Brand_Name'))}</b>｜總分：<b>{_esc(b.get('Current_Score'))}</b>（累計 {ev_count} 筆事件）｜食安累計：{_esc(b.get('Food_Safety_Count'))} 次<br>"
                    f"觀察說明：{_esc(b.get('Red_Flag_Reason', ''))}"
                    f"{_render_partner_alerts(b, brands)}"
                    f"{_render_brand_history(b, b_evs, weights, decay_mode=mode)}</div>"
                )

        html.append("<h3 style='color:#dd6b20;'>⚠️ 低分警戒名單（前 5 低）</h3>")
        for b in lowest:
            b_evs = events_by_brand.get(b.get("Brand_ID", ""), [])
            ev_count = len(b_evs)
            html.append(
                f"<div style='border-left:4px solid #dd6b20;padding:8px 12px;margin-bottom:8px;background:#fffaf0;'>"
                f"<b>{_esc(b.get('Brand_Name'))}</b>：{_esc(b.get('Current_Score'))} 分（累計 {ev_count} 筆事件）｜關聯品牌：{_esc(b.get('Affiliates', ''))}"
                f"{_render_partner_alerts(b, brands)}"
                f"{_render_brand_history(b, b_evs, weights, decay_mode=mode)}</div>"
            )

        html.append("<h3 style='color:#2f855a;'>✨ 超亮名單（優先考慮支持前 5 名）</h3>")
        for b in brightest:
            g = str(b.get("Parent_Group", "")).strip()
            g_min = group_min_score.get(g, int(b.get("Current_Score", 60)))
            taint = taint_by_bid.get(str(b.get("Brand_ID", "")).strip(), {})
            taint_warn = ""
            if taint.get("level") == "weak":
                srcs = _esc("、".join(taint.get("sources", [])))
                taint_warn = (
                    f" <span style='background:#fef3c7;color:#92400e;padding:2px 6px;border-radius:4px;font-size:12px;'>"
                    f"⚠️ 弱關聯集團提醒：同集團另有負面紀錄（{srcs}），請自行斟酌</span>"
                )
            g_warn = f" <span style='color:#c05621;font-size:12px;'>（提醒：同集團最低分為 {g_min} 分）</span>" if (g_min < 50 and not taint_warn) else ""
            b_evs = events_by_brand.get(b.get("Brand_ID", ""), [])
            ev_count = len(b_evs)
            html.append(
                f"<div style='border-left:4px solid #2f855a;padding:8px 12px;margin-bottom:8px;background:#f0fff4;'>"
                f"<b>{_esc(b.get('Brand_Name'))}</b>：{_esc(b.get('Current_Score'))} 分（累計 {ev_count} 筆事件）｜所屬集團：{_esc(g)}{taint_warn}{g_warn}"
                f"{_render_partner_alerts(b, brands)}"
                f"{_render_brand_history(b, b_evs, weights, decay_mode=mode)}</div>"
            )

    mode_label = "普世時間衰減（0-3年 1.0x / 4-7年 0.6x / >7年 0.3x，累犯不打折）" if mode == "STANDARD" else "嚴格記帳（所有舊聞永久 1.0x）"
    html.append(f"<p style='font-size:12px;color:#718096;margin-top:16px;'>時間衰減模式：{mode_label}</p>")
    if weights:
        w_text = "、".join(f"{_esc(k)}×{v}" for k, v in weights.items())
        html.append(f"<p style='font-size:12px;color:#718096;margin-top:4px;'>本次套用權重倍率：{w_text}</p>")

    return "".join(html)


