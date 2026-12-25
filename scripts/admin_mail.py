"""관리자(보내는 사람 = SMTP_USER)에게만 가는 알림 메일

1) 메일 수신자가 20명을 넘으면 한 번 알림 (20명 이하로 줄었다가 다시 넘으면 또 알림)
2) 매달 첫 실행 때 지난달 👍👎 피드백 요약 + 개선 요청 건수

상태는 reports/notices.json 에 숫자·날짜만 저장 (메일 주소 등은 저장하지 않음)
환경변수: SMTP_USER, SMTP_PASSWORD, RECIPIENTS_KEY, FEEDBACK_KEY
"""
from __future__ import annotations

import datetime as dt
import json
import os
import smtplib
import sys
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import feedback_report  # noqa: E402
from send_mail import load_recipients  # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))
LIMIT = 20
STATE = ROOT / "reports" / "notices.json"


def send(user: str, pw: str, subject: str, html: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("모닝 브리프 알림", user))
    msg["To"] = user
    msg.set_content("HTML 메일을 지원하는 프로그램에서 확인하세요.")
    msg.add_alternative(f'<!doctype html><html><body style="margin:0;font-family:Malgun Gothic,sans-serif;">{html}</body></html>', subtype="html")
    with smtplib.SMTP("smtp.naver.com", 587, timeout=30) as s:
        s.starttls()
        s.login(user, pw)
        s.send_message(msg)


def box(title: str, body: str) -> str:
    return (f'<div style="max-width:640px;margin:0 auto;padding:20px;">'
            f'<div style="background:#005b5c;color:#fff;padding:14px 18px;border-radius:8px;font-size:17px;font-weight:700;">{title}</div>'
            f'<div style="padding:14px 4px;font-size:14px;line-height:1.6;color:#222;">{body}</div></div>')


def monthly_html(cfg: dict, rep: dict, month: str, n_req: int | None, admin_url: str) -> str:
    th = 'style="text-align:left;padding:6px 8px;border-bottom:2px solid #005b5c;font-size:12px;color:#555;"'
    td = 'style="padding:6px 8px;border-bottom:1px solid #e5eeed;font-size:13px;"'
    rows = []
    for c in rep["categories"]:
        if not c.get("shown"):
            continue
        cand = ", ".join(x["word"] for x in c.get("exclude_candidates", []) if x.get("strength") == "강")[:80]
        rows.append(f'<tr><td {td}>{escape(c["name"])}</td><td {td}>{c["shown"]}</td>'
                    f'<td {td}>{c.get("liked", 0)} ({c.get("rate") or 0}%)</td><td {td}>{c.get("disliked", 0)} ({c.get("bad_rate") or 0}%)</td>'
                    f'<td style="padding:6px 8px;border-bottom:1px solid #e5eeed;font-size:13px;color:#d63031;">{escape(cand)}</td></tr>')
    table = (f'<table width="100%" cellspacing="0" style="border-collapse:collapse;margin:8px 0;"><tr><th {th}>카테고리</th><th {th}>노출</th>'
             f'<th {th}>👍</th><th {th}>👎</th><th {th}>제외어 후보(👎 기준)</th></tr>{"".join(rows)}</table>') if rows else \
        '<p style="color:#888;">지난달에는 피드백이 없었습니다.</p>'
    tops = []
    for c in rep["categories"]:
        for it in c.get("top_disliked", [])[:2]:
            tops.append(f'<li>[{escape(c["name"])}] <a href="{escape(it["link"])}">{escape(it["title"])}</a> — 👎 {it["dislikes"]}</li>')
    worst = f'<p style="margin-top:14px;"><b>👎 많이 받은 기사</b></p><ul style="padding-left:18px;">{"".join(tops[:10])}</ul>' if tops else ""
    req = "" if n_req is None else f' · 개선 요청 누적 <b>{n_req}건</b>'
    return box(f"모닝 브리프 {month} 피드백 요약",
               f'참여 기기 <b>{rep["users"]}</b> · 👍 <b>{rep["total_likes"]}</b> · 👎 <b>{rep["total_dislikes"]}</b> · '
               f'피드백 있는 날 {rep["active_days"]}일{req}{table}{worst}'
               f'<p style="font-size:12px;color:#888;margin-top:16px;">자세한 내용과 개선 요청은 관리자 페이지 → 피드백 / 개선 요청 탭에서 볼 수 있어요. '
               f'<a href="{escape(admin_url)}">관리자 페이지 열기</a></p>')


def main() -> None:
    user = os.environ.get("SMTP_USER", "").strip()
    pw = os.environ.get("SMTP_PASSWORD", "")
    if not user or not pw:
        print("[SKIP] SMTP 설정이 없어 관리자 알림을 건너뜁니다.")
        return
    cfg = json.loads((ROOT / "config" / "queries.json").read_text(encoding="utf-8"))
    site = cfg["brief"].get("site_url", "")
    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    now = dt.datetime.now(KST)

    # 1) 수신자 20명 초과 알림
    try:
        n = len(load_recipients())
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 수신자 수 확인 실패: {exc}")
        n = None
    if n is not None:
        st["recipient_count"] = n
        if n > LIMIT and not st.get("over_limit_notified"):
            send(user, pw, f"[모닝 브리프] 메일 수신자가 {n}명이 되었어요",
                 box("메일 수신자 20명 초과 알림",
                     f"현재 수신자가 <b>{n}명</b>입니다.<br>네이버 개인 메일은 하루 발송량·받는 사람 수에 제한이 있어, 인원이 더 늘면 "
                     "일부 메일이 스팸으로 막히거나 안 갈 수 있어요. 발송 방식(업무용 계정, 발송 전용 서비스 등) 변경을 검토해 주세요.<br>"
                     "<span style='color:#888;font-size:12px;'>이 알림은 20명 이하로 줄었다가 다시 넘을 때만 다시 보냅니다.</span>"))
            st["over_limit_notified"] = now.date().isoformat()
            print(f"[DONE] 수신자 {n}명 → 20명 초과 알림 발송")
        elif n <= LIMIT:
            st["over_limit_notified"] = None

    # 2) 월간 피드백 요약 (달이 바뀐 첫 실행)
    month = now.strftime("%Y-%m")
    if not st.get("monthly_sent"):
        st["monthly_sent"] = month          # 처음엔 기준만 잡고, 다음 달부터 발송
    elif st["monthly_sent"] != month:
        first = now.date().replace(day=1)
        last_end = first - dt.timedelta(days=1)
        last_start = last_end.replace(day=1)
        url = cfg["brief"].get("feedback_url", "")
        key = os.environ.get("FEEDBACK_KEY", "").strip()
        if url and key:
            data = feedback_report.fetch(url, key)
            rep = feedback_report.build(cfg, data.get("rows", []), last_start.isoformat(), last_end.isoformat(),
                                        int(cfg.get("feedback", {}).get("min_word_count", 3)))
            req_f = ROOT / "reports" / "requests.enc"
            n_req = json.loads(req_f.read_text(encoding="utf-8")).get("n") if req_f.exists() else None
            send(user, pw, f"[모닝 브리프] {last_start:%Y-%m} 피드백 요약",
                 monthly_html(cfg, rep, f"{last_start:%Y년 %m월}", n_req, site.rstrip("/") + "/admin.html"))
            print(f"[DONE] {last_start:%Y-%m} 월간 피드백 요약 발송")
        st["monthly_sent"] = month

    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
