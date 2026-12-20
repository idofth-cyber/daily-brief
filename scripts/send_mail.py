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
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import render_brief  # noqa: E402


def load_recipients() -> list[str]:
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
    return [e.strip() for e in json.loads(raw.decode("utf-8")) if "@" in e]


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

    bcc = [] if args.test else load_recipients()
    if not args.test and not bcc:
        print("[WARN] 수신자가 없어 보내는 사람에게만 발송합니다.")

    msg = EmailMessage()
    prefix = "[테스트] " if args.test else ""
    msg["Subject"] = f"{prefix}[{title}] {p['date']} ({p['weekday']})"
    msg["From"] = formataddr((title, user))
    msg["To"] = user
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg.set_content(f"{title} {p['date']} — HTML 메일을 지원하는 프로그램에서 보거나 웹에서 확인하세요: {site}?d={p['date']}")
    body = render_brief.render(p, for_email=True, site_url=site)
    msg.add_alternative(f'<!doctype html><html><body style="margin:0;">{body}</body></html>', subtype="html")

    with smtplib.SMTP("smtp.naver.com", 587, timeout=30) as s:
        s.starttls()
        s.login(user, pw)
        s.send_message(msg)
    print(f"[DONE] 발송 완료: 받는 사람 {user} + 숨은참조 {len(bcc)}명")


if __name__ == "__main__":
    main()
