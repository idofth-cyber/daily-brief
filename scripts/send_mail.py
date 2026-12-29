"""브리프 메일 발송.

python scripts/send_mail.py --date 2026-12-14            # 수신자 전체 (숨은참조)
python scripts/send_mail.py --date 2026-12-14 --test     # 보내는 사람(SMTP_USER)에게만

환경변수: SMTP_USER, SMTP_PASSWORD, RECIPIENTS_KEY (수신자 목록 복호화 키)
수신자 목록: config/recipients.enc  (관리자 페이지에서 AES-GCM으로 암호화해 저장)
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import smtplib
import sys
import time
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import render_brief  # noqa: E402


def load_recipients() -> list[dict]:
    enc_path = ROOT / "config" / "recipients.enc"
    key_b64 = os.environ.get("RECIPIENTS_KEY", "").strip()
    if not enc_path.exists():
        print("[WARN] 수신자 목록(config/recipients.enc)이 아직 없습니다.")
        return []
    if not key_b64:
        print("[WARN] RECIPIENTS_KEY Secret이 없어 수신자 목록을 열 수 없습니다.")
        return []
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    blob = json.loads(enc_path.read_text(encoding="utf-8"))
    raw = AESGCM(base64.b64decode(key_b64)).decrypt(
        base64.b64decode(blob["iv"]), base64.b64decode(blob["data"]), None)
    out = []
    for x in json.loads(raw.decode("utf-8")):
        r = {"email": x, "name": "", "order": []} if isinstance(x, str) else x
        if "@" in r.get("email", ""):
            out.append({"email": r["email"].strip(), "name": r.get("name", ""), "order": r.get("order") or []})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()

    user = os.environ.get("SMTP_USER", "").strip()
    pw = os.environ.get("SMTP_PASSWORD", "")
    if not user or not pw:
        sys.exit("[ERROR] SMTP_USER / SMTP_PASSWORD Secret이 없습니다.")

    cfg = json.loads((ROOT / "config" / "queries.json").read_text(encoding="utf-8"))
    p = json.loads((ROOT / "docs" / "data" / f"{args.date}.json").read_text(encoding="utf-8"))
    title = cfg["brief"]["title"]
    site = cfg["brief"].get("site_url", "")

    if not args.test and not p.get("total"):
        # 기사 0건(수집 실패) 브리프는 본부원에게 보내지 않고 관리자에게만 알림
        notice = EmailMessage()
        notice["Subject"] = f"[모닝 브리프] {args.date} 수집 실패 — 본부원 메일 보류"
        notice["From"] = formataddr(("모닝 브리프 알림", user))
        notice["To"] = user
        errs = sorted({(sec.get("error") or "")[:120] for sec in p.get("sections", []) if sec.get("error")})[:3]
        notice.set_content("오늘 브리프 기사가 0건이라 본부원에게 메일을 보내지 않았습니다.\n"
                           "관리자 페이지 → 수동 실행(기준일 비움, 발송: 전체)으로 다시 돌려 주세요.\n\n" + "\n".join(errs))
        with smtplib.SMTP("smtp.naver.com", 587, timeout=30) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(notice)
        print("[SKIP] 기사 0건 → 본부원 발송 보류, 관리자에게 알림")
        return
    rcpts = [] if args.test else load_recipients()
    if not args.test and not rcpts:
        print("[WARN] 수신자가 없어 보내는 사람에게만 발송합니다.")
    prefix = "[테스트] " if args.test else ""
    subject = f"{prefix}[{title}] {p['date']} ({p['weekday']})"

    def build(to: str, bcc: list[str], order: list[str] | None) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = formataddr((title, user))
        msg["To"] = to
        if bcc:
            msg["Bcc"] = ", ".join(bcc)
        code = render_brief.order_code(order)
        link = f"{site}?d={p['date']}" + (f"&o={code}" if code else "")
        msg.set_content(f"{title} {p['date']} — HTML 메일을 지원하는 프로그램에서 보거나 웹에서 확인하세요: {link}")
        body = render_brief.render(p, for_email=True, site_url=site, order=order)
        msg.add_alternative(f'<!doctype html><html><body style="margin:0;">{body}</body></html>', subtype="html")
        return msg

    default = [r["email"] for r in rcpts if not r["order"]]
    custom = [r for r in rcpts if r["order"]]
    messages = [build(user, default, None)]                       # 기본 순서: 한 통 (나 + 숨은참조)
    messages += [build(r["email"], [], r["order"]) for r in custom]  # 맞춤 순서: 각자 한 통

    sent, failed = 0, []
    with smtplib.SMTP("smtp.naver.com", 587, timeout=30) as s:
        s.starttls()
        s.login(user, pw)
        for m in messages:
            try:
                s.send_message(m)
                sent += 1
                time.sleep(1)
            except smtplib.SMTPException as exc:
                failed.append(f"{m['To']}: {exc}")
    print(f"[DONE] 기본 순서 1통(받는 사람 {user} + 숨은참조 {len(default)}명), 맞춤 순서 {len(custom)}통 중 {sent}통 발송")
    if failed:
        sys.exit("[ERROR] 일부 실패: " + " / ".join(failed))


if __name__ == "__main__":
    main()
