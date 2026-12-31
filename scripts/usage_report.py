"""사용 통계 리포트: 구글 시트 usage 탭(방문·기사 열람, 익명 기기ID) → reports/usage.json

숫자와 기사 제목(공개 뉴스)만 저장하고, 기기ID는 저장하지 않음.
환경변수: FEEDBACK_KEY
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import feedback_report  # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))


def kst_day(ts: str) -> str:
    try:
        return dt.datetime.fromisoformat(feedback_report.ts_key(ts)).astimezone(KST).date().isoformat()
    except ValueError:
        return str(ts)[:10]


def build(rows: list[dict], today: dt.date) -> dict:
    for r in rows:
        r["day"] = kst_day(r.get("ts", ""))
    days60 = [(today - dt.timedelta(days=i)).isoformat() for i in range(59, -1, -1)]
    by_day_dev: dict[str, set] = collections.defaultdict(set)
    by_day_open: collections.Counter = collections.Counter()
    last: dict[str, dict] = {}
    active_days: dict[str, set] = collections.defaultdict(set)
    for r in sorted(rows, key=lambda x: x["day"]):
        uid = r.get("uid") or ""
        if not uid:
            continue
        by_day_dev[r["day"]].add(uid)
        active_days[uid].add(r["day"])
        if r.get("t") == "open":
            by_day_open[r["day"]] += 1
        last[uid] = r

    def devices(n: int) -> set:
        since = (today - dt.timedelta(days=n - 1)).isoformat()
        return {u for d, us in by_day_dev.items() if d >= since for u in us}

    d7, d30 = devices(7), devices(30)
    recent14 = (today - dt.timedelta(days=13)).isoformat()
    regulars = sum(1 for u in d30 if len({d for d in active_days[u] if d >= recent14}) >= 3)
    app = sum(1 for u in d30 if last[u].get("app"))
    mob = sum(1 for u in d30 if last[u].get("mob"))

    since7 = (today - dt.timedelta(days=6)).isoformat()
    since30 = (today - dt.timedelta(days=29)).isoformat()
    art: dict[str, dict] = {}
    cat_open: collections.Counter = collections.Counter()
    for r in rows:
        if r.get("t") != "open":
            continue
        if r["day"] >= since30:
            cat_open[r.get("cat") or "기타"] += 1
        if r["day"] >= since7 and r.get("link"):
            a = art.setdefault(r["link"], {"title": r.get("title", ""), "cat": r.get("cat", ""), "link": r["link"], "users": set()})
            a["users"].add(r.get("uid"))
    top = sorted(art.values(), key=lambda a: -len(a["users"]))[:15]
    week_dau = [len(by_day_dev.get(d, ())) for d in days60[-7:]]
    return {
        "generated_at": dt.datetime.now(KST).isoformat(timespec="minutes"),
        "first_day": min(by_day_dev) if by_day_dev else None,
        "devices_total": len(last), "wau": len(d7), "mau": len(d30), "regulars": regulars,
        "dau_today": len(by_day_dev.get(today.isoformat(), ())),
        "dau_avg7": round(sum(week_dau) / 7, 1),
        "app_share": round(app / len(d30) * 100) if d30 else 0, "mobile_share": round(mob / len(d30) * 100) if d30 else 0,
        "daily": [{"d": d, "devices": len(by_day_dev.get(d, ())), "opens": by_day_open.get(d, 0)} for d in days60],
        "categories": [{"name": k, "opens": v} for k, v in cat_open.most_common()],
        "top_articles": [{"title": a["title"], "cat": a["cat"], "link": a["link"], "users": len(a["users"])} for a in top],
    }


def main() -> None:
    cfg = json.loads((ROOT / "config" / "queries.json").read_text(encoding="utf-8"))
    url = cfg["brief"].get("feedback_url", "")
    key = os.environ.get("FEEDBACK_KEY", "").strip()
    if not url or not key:
        print("[SKIP] 사용 통계: 주소나 키가 없음")
        return
    today = dt.datetime.now(KST).date()
    import urllib.parse
    import urllib.request
    q = urllib.parse.urlencode({"key": key, "what": "usage", "since": (today - dt.timedelta(days=90)).isoformat()})
    with urllib.request.urlopen(urllib.request.Request(f"{url}?{q}", headers={"User-Agent": "morning-brief"}), timeout=90) as r:
        data = json.loads(r.read().decode("utf-8"))
    if "usage" not in data:
        print(f"[WARN] 사용 통계 읽기 실패(스크립트 업데이트 필요?): {str(data)[:120]}")
        return
    rep = build(data["usage"], today)
    out = ROOT / "reports" / "usage.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[DONE] 사용 통계: 오늘 {rep['dau_today']}대, 7일 {rep['wau']}대, 30일 {rep['mau']}대 → reports/usage.json")


if __name__ == "__main__":
    main()
