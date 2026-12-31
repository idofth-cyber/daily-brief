"""브리프 JSON → HTML (웹사이트와 메일이 같은 화면을 쓰도록 한 곳에서 생성).

python scripts/render_brief.py 2026-12-14   # docs/brief/2026-12-14.html 생성
"""
from __future__ import annotations

import base64
import json
import re
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "docs" / "data"
OUT_DIR = ROOT / "docs" / "brief"

TEAL_DARK = "#005b5c"
TEAL = "#008485"
UP = "#d63031"
SUB_NAME = "청약 현황"
DOWN = "#1a5fb4"
GRAY = "#888888"
LINE = "#e2eceb"


# ---------------------------------------------------------------- 명절·기념일 테마
THEMES = {
    "christmas": {"bg": "#14532d", "sub": "#fde68a", "garland": "🎄 ❄ 🎁 ❄ ⭐ ❄ 🎁 ❄ 🎄", "icon": "🎅",
                  "msg": "Merry Christmas · 따뜻하고 즐거운 성탄절 보내세요"},
    "newyear":   {"bg": "#1e3a8a", "sub": "#fde68a", "garland": "✨ 🎉 ✨ 🎊 ✨ 🎉 ✨", "icon": "🌅",
                  "msg": "새해 복 많이 받으세요 · 올 한 해도 함께 달려요"},
    "seollal":   {"bg": "#9f1239", "sub": "#fde68a", "garland": "◆ 🧧 ◆ 🎎 ◆ 🧧 ◆", "icon": "🧧",
                  "msg": "즐거운 설 명절 보내세요 · 새해 복 많이 받으세요"},
    "chuseok":   {"bg": "#312e81", "sub": "#fde68a", "garland": "🌾 · 🌕 · 🍂 · 🌕 · 🌾", "icon": "🌕",
                  "msg": "풍성하고 넉넉한 한가위 보내세요"},
}


def theme_for(date: str) -> str | None:
    """config/queries.json 의 themes 에서 해당 날짜의 테마 이름을 찾음 (MM-DD 매년 반복 또는 YYYY-MM-DD 특정일)"""
    try:
        cfg = json.loads((ROOT / "config" / "queries.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    md = date[5:]
    for t in cfg.get("themes", []):
        if t.get("name") not in THEMES:
            continue
        for d in t.get("dates", []):
            if d == date or d == md:
                return t["name"]
    return None


def _safe_url(u: str) -> str:
    return escape(u) if u.startswith(("https://", "http://")) else "#"


def _dir_color(d: str) -> str:
    return {"up": UP, "down": DOWN}.get(d, GRAY)


def order_code(order: list[str] | None) -> str:
    if not order:
        return ""
    raw = json.dumps(order, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def apply_order(secs: list[dict], order: list[str] | None) -> list[dict]:
    """개인 순서: 지정한 이름 먼저, 나머지는 원래 순서대로.
    '!이름'은 개인이 숨긴 카테고리 → 관리자가 개인 숨기기를 허용했을 때만 뺌"""
    if not order:
        return secs
    try:
        cfg = json.loads((ROOT / "config" / "queries.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cfg = {}
    alias = cfg.get("category_aliases", {})
    allow_hide = bool(cfg.get("brief", {}).get("allow_personal_hide", False))
    # 이름이 바뀐 카테고리: 옛 이름으로 저장된 개인 순서도 새 이름으로 인식
    hidden = {alias.get(n[1:], n[1:]) for n in order if n.startswith("!")} if allow_hide else set()
    order = [alias.get(n.lstrip("!"), n.lstrip("!")) for n in order]
    by = {alias.get(s["name"], s["name"]): s for s in secs}
    first = [by[n] for n in order if n in by]
    out = first + [s for s in secs if alias.get(s["name"], s["name"]) not in order]
    return [s for s in out if alias.get(s["name"], s["name"]) not in hidden]


def render(p: dict, *, for_email: bool = False, site_url: str = "", order: list[str] | None = None) -> str:
    pre = [{"name": SUB_NAME, "items": [], "_sub": True}] if p.get("subscription") else []
    secs = apply_order(pre + p.get("sections", []), order)
    out = []
    a = out.append
    a(f'<table width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;background:#f1f6f5;font-family:'
      f"'Malgun Gothic','Apple SD Gothic Neo',sans-serif;\"><tr><td align=\"center\" style=\"padding:20px 10px;\">")
    a('<table width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;max-width:720px;background:#ffffff;'
      f'border:1px solid #d9eae8;border-radius:8px;">')

    # 머리
    th = THEMES.get(theme_for(p["date"]) or "")
    bg = th["bg"] if th else TEAL_DARK
    a(f'<tr><td class="brief-head" data-theme="{theme_for(p["date"]) or ""}" '
      f'style="background:{bg};padding:22px 26px;border-radius:8px 8px 0 0;color:#ffffff;">')
    if th:
        a(f'<div style="font-size:15px;letter-spacing:3px;text-align:center;margin:-6px 0 10px;">{th["garland"]}</div>')
    a(f'<div style="font-size:12px;color:#cfe9e8;">시장 리서치</div>')
    icon = f' <span style="font-size:24px;">{th["icon"]}</span>' if th else ""
    a(f'<div style="font-size:22px;font-weight:700;margin-top:4px;color:#ffffff;">{escape(p.get("title", "모닝 브리프"))}{icon}</div>')
    if th:
        a(f'<div style="font-size:13px;color:{th["sub"]};margin-top:6px;font-weight:700;">{th["msg"]}</div>')
    a(f'<div style="font-size:13px;color:#e6f4f3;margin-top:8px;">{escape(p["date"])} ({escape(p.get("weekday", ""))}) · '
      f'수집 기간 {escape(p["window"]["label"])} · 총 {p.get("total", 0)}건</div>')
    if for_email and site_url:
        oc = order_code(order)
        a(f'<div style="margin-top:10px;"><a href="{_safe_url(site_url)}?d={escape(p["date"])}{"&amp;o=" + oc if oc else ""}" '
          f'style="color:#ffffff;font-size:12px;text-decoration:underline;">웹에서 보기 · 지난 브리프 →</a></div>')
    a('</td></tr>')

    # 목차
    a('<tr><td id="toc" style="padding:16px 18px 0;">')
    for i, s in enumerate(secs):
        sb = p.get("subscription") or {}
        n = len(sb.get("new", [])) + len(sb.get("closed", [])) if s.get("_sub") else len(s["items"])
        color = TEAL if n else "#aaaaaa"
        a(f'<a href="#kw{i}" data-name="{escape(s["name"])}" style="display:inline-block;margin:0 6px 6px 0;padding:4px 10px;border:1px solid #d9eae8;'
          f'border-radius:12px;font-size:12px;color:#333333;text-decoration:none;">{escape(s["name"])} '
          f'<b style="color:{color};">{n}</b></a>')
    a('</td></tr>')

    a('<tr><td style="padding:0 18px;">')

    # 주요 금융지표
    a(_section_head("주요 금융지표 현황", f'({p.get("market_date", "")} 기준)'))
    th = (f'padding:8px 4px;font-size:12px;color:#555555;font-weight:600;border-bottom:2px solid {TEAL_DARK};')
    a('<div class="tw" style="overflow-x:auto;-webkit-overflow-scrolling:touch;"><table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">')
    a(f'<tr><th style="{th}text-align:left;">주요 지표</th><th style="{th}text-align:right;">수치·종가</th>'
      f'<th style="{th}text-align:right;">전일 대비</th><th style="{th}text-align:right;">1년 전 대비</th></tr>')
    td = f'padding:8px 4px;font-size:13px;border-bottom:1px solid {LINE};'
    nw = 'white-space:nowrap;'
    for m in p.get("markets", []):
        date_note = ""
        # 해외(미국 주가·채권)·유가·SMP는 값의 날짜를 항상 회색으로, 국내 지표는 휴장 등으로 날짜가 다를 때만
        show_d = m.get("value_date") or (m.get("data_date") if (m.get("source") or "") not in ("ECOS", "한국은행 ECOS") else None)
        if show_d:
            date_note = f'<div style="font-size:11px;color:#999999;font-weight:400;">({escape(show_d[5:])})</div>'
        unit = f' <span style="font-size:11px;color:#999999;">({escape(m["unit"])})</span>' if m.get("unit") else ""
        note = ""
        if m.get("note") and m.get("value") == "-":
            note = '<div style="font-size:11px;color:#999999;">수집 실패</div>'
        a(f'<tr><td style="{td}text-align:left;color:#111111;">{_link(m, escape(m["label"]), "#111111")}{unit}{note}</td>'
          f'<td style="{td}{nw}text-align:right;color:#111111;">{_link(m, "<b>" + escape(m["value"]) + "</b>", "#111111")}{date_note}</td>'
          f'<td style="{td}{nw}text-align:right;color:{_dir_color(m["change_dir"])};">{_two_line(m["change"])}</td>'
          f'<td style="{td}{nw}text-align:right;color:{_dir_color(m["yoy_dir"])};">{_two_line(m["yoy"])}</td></tr>')
    a('</table></div>')
    a('<div style="font-size:11px;color:#999999;margin-top:6px;">기준일에 값이 없으면(휴장 등) 직전 값과 날짜를 표시. '
      '국내: 한국은행 ECOS · 미국: FRED · 유가: 한국석유공사 오피넷 · SMP: 전력거래소. 1년 전 대비는 1년 전 같은 날(없으면 직전 거래일) 값과 비교. 지표명·수치를 누르면 시세 페이지로 이동.</div>')

    # 청약 현황 (카테고리와 같은 단계: 접기·순서 바꾸기 대상)
    def sub_block():
        sub = p.get("subscription")
        if sub:
            a(_section_head("청약 현황", f'(청약홈 · {escape(sub.get("base", ""))} 기준)'))
            if sub.get("error"):
                a(f'<div style="font-size:13px;color:#999999;padding:6px 0;">{escape(sub["error"])}</div>')
            else:
                def nm(x: dict) -> str:
                    t = escape(x.get("name") or "-")
                    u = x.get("url") or ""
                    return (f'<a href="{_safe_url(u)}" style="color:#111111;text-decoration:none;"><b>{t}</b></a>'
                            if u.startswith("http") else f"<b>{t}</b>")
                sub_th = f'padding:7px 4px;font-size:12px;color:#555555;font-weight:600;border-bottom:2px solid {TEAL_DARK};'
                a('<div style="font-size:13px;font-weight:700;color:#333333;margin:6px 0 4px;">신규 분양공고</div>')
                if sub.get("new"):
                    a('<div class="tw" style="overflow-x:auto;-webkit-overflow-scrolling:touch;"><table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">')
                    a(f'<tr><th style="{sub_th}text-align:left;">단지</th>'
                      f'<th style="{sub_th}text-align:right;">공급</th><th style="{sub_th}text-align:right;">청약 접수</th></tr>')
                    for x in sub["new"][:10]:
                        hh = f'{int(float(x["households"])):,}세대' if x.get("households") not in (None, "") else "-"
                        info = " · ".join(v for v in [x.get("area") or "", x.get("builder") or ""] if v)
                        builder = f'<div style="font-size:11px;color:#999999;">{escape(info)}</div>' if info else ""
                        a(f'<tr><td style="{td}">{nm(x)}{builder}</td>'
                          f'<td style="{td}{nw}text-align:right;">{hh}</td>'
                          f'<td style="{td}{nw}text-align:right;color:#555555;">{escape(re.sub(r"\d{4}-", "", x.get("receipt") or "")).replace(" ~ ", "<br>~ ")}</td></tr>')
                    a('</table></div>')
                else:
                    a('<div style="font-size:13px;color:#999999;padding:4px 0 8px;">기준일에 새로 나온 APT 분양공고가 없습니다.</div>')
                a('<div style="font-size:13px;font-weight:700;color:#333333;margin:12px 0 4px;">최근 1주 접수 마감 · 1순위 경쟁률</div>')
                if sub.get("closed"):
                    a('<div class="tw" style="overflow-x:auto;-webkit-overflow-scrolling:touch;"><table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">')
                    a(f'<tr><th style="{sub_th}text-align:left;">단지</th>'
                      f'<th style="{sub_th}text-align:right;">평균</th><th style="{sub_th}text-align:right;">최고</th></tr>')
                    for x in sub["closed"][:10]:
                        avg = f'{x["avg_rate"]:,.2f} : 1' if x.get("avg_rate") is not None else "-"
                        mx = f'{x["max_rate"]:,.2f} : 1' if x.get("max_rate") else "-"
                        mt = f'<div style="font-size:11px;color:#999999;">{escape(x.get("max_type") or "")}</div>' if x.get("max_type") else ""
                        meta = (f'<div style="font-size:11px;color:#999999;">{escape(x.get("area") or "")} · 마감 {escape((x.get("end_date") or "")[5:])}'
                                + (f' · 1순위 {x["requests"]:,}건 / {x["supply"]:,}세대' if x.get("supply") else "") + '</div>')
                        color = UP if (x.get("avg_rate") or 0) >= 1 else DOWN
                        a(f'<tr><td style="{td}">{nm(x)}{meta}</td>'
                          f'<td style="{td}{nw}text-align:right;color:{color};"><b>{avg}</b></td>'
                          f'<td style="{td}{nw}text-align:right;">{mx}{mt}</td></tr>')
                    a('</table></div>')
                    if any(x.get("cmpet_error") for x in sub["closed"][:10]):
                        a('<div style="font-size:11px;color:#d63031;margin-top:4px;">경쟁률 조회 실패: 공공데이터포털에서 '
                          "'청약접수 경쟁률' API 활용 승인이 아직 반영되지 않았거나 신청되지 않았습니다.</div>")
                else:
                    a('<div style="font-size:13px;color:#999999;padding:4px 0 8px;">최근 1주 사이 접수를 마감한 APT 단지가 없습니다.</div>')
                a('<div style="font-size:11px;color:#999999;margin-top:6px;">출처: 한국부동산원 청약홈(공공데이터포털). APT 일반공급 기준이며, '
                  '평균 경쟁률은 1순위 접수 건수 ÷ 일반공급 세대수(1 미만이면 미달, 파란색). 단지명을 누르면 청약홈 공고로 이동.</div>')


    # 키워드별 기사
    a('<div id="secs">')
    for i, s in enumerate(secs):
        if s.get("_sub"):
            a(f'<div class="sec" data-name="{escape(SUB_NAME)}"><a name="kw{i}" id="kw{i}"></a>')
            sub_block()
            a('</div>')
            continue
        a(f'<div class="sec" data-name="{escape(s["name"])}"><a name="kw{i}" id="kw{i}"></a>')
        a(_section_head(s["name"], f'{len(s["items"])}건'))
        if s.get("error"):
            a(f'<div style="font-size:13px;color:{UP};padding:8px 0;">{escape(s["error"])}</div>')
        if not s["items"] and not s.get("error"):
            a('<div style="font-size:13px;color:#999999;padding:8px 0;">해당 기간에 수집된 기사가 없습니다.</div>')
        if s["items"]:
            a('<table width="100%" cellpadding="0" cellspacing="0">')
            for n, it in enumerate(s["items"], 1):
                spec = (' <span style="font-size:11px;color:#8a5a00;background:#fff4de;border-radius:4px;'
                        'padding:1px 5px;margin-left:4px;">전문지</span>') if it.get("specialist") else ""
                multi = ""
                if it.get("outlet_count", 1) >= 2:
                    multi = f' · <b style="color:{TEAL};">{it["outlet_count"]}개 언론 보도</b>'
                a(f'<tr class="it" data-cat="{escape(s["name"])}" data-outlet="{escape(it.get("outlet") or "")}" '
                  f'data-link="{_safe_url(it["link"])}" data-date="{escape(p["date"])}">'
                  f'<td style="padding:9px 0;border-bottom:1px solid {LINE};">'
                  f'<div style="font-size:15px;line-height:1.45;"><span style="color:#999999;margin-right:6px;">{n}.</span>'
                  f'<a href="{_safe_url(it["link"])}" target="_blank" style="color:#111111;text-decoration:none;">'
                  f'{escape(it["title"])}</a>{spec}</div>'
                  f'<div style="font-size:12px;color:#888888;margin-top:3px;padding-left:20px;">'
                  f'{escape(it.get("outlet") or "")} · {escape(it.get("published_label", ""))}{multi}</div></td></tr>')
            a('</table>')
        a('</div>')
    a('</div>')

    a('</td></tr>')
    a(f'<tr><td style="padding:22px 26px;font-size:11px;color:#999999;border-top:1px solid {LINE};">'
      f'출처: Google News RSS · 순위: 같은 소식을 다룬 언론사 수 → 주요 언론사 → 관련도 · '
      f'생성 {escape(p.get("generated_at", "")[:16].replace("T", " "))} KST</td></tr>')
    a('</table></td></tr></table>')
    return "".join(out)


def _link(m: dict, inner: str, color: str) -> str:
    url = m.get("link") or ""
    if not url.startswith("https://"):
        return inner
    return (f'<a href="{escape(url)}" target="_blank" style="color:{color};text-decoration:none;'
            f'border-bottom:1px dotted #9cc;">{inner}</a>')


def _two_line(v: str) -> str:
    """'▲432.69 (+0.86%)' → 두 줄로 (좁은 메일 화면에서 표가 넘치지 않게)"""
    v = str(v or "")
    if " (" in v:
        a, b = v.split(" (", 1)
        return f'{escape(a)}<div style="font-size:11px;">({escape(b)}</div>'
    return escape(v)


def _section_head(name: str, sub: str) -> str:
    return (f'<div style="font-size:17px;font-weight:700;color:{TEAL_DARK};border-left:4px solid {TEAL};'
            f'padding-left:9px;margin:26px 0 6px;">{escape(name)} '
            f'<span style="font-size:12px;font-weight:400;color:#888888;">{escape(sub)}</span></div>')


def write_page(date: str) -> Path:
    p = json.loads((DATA_DIR / f"{date}.json").read_text(encoding="utf-8"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{date}.html"
    path.write_text(render(p), encoding="utf-8")
    return path


if __name__ == "__main__":
    print(write_page(sys.argv[1]))
