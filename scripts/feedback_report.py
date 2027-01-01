"""'도움됐어요' 기록 → 카테고리별 리포트 (reports/feedback.json, 관리자 '피드백' 탭에서 봄)

해석 원칙
  - '도움됐어요'가 눌린 기사 = 업무 연관성 높음 / '별로예요' = 연관성 낮음(강한 신호)
  - 누군가 피드백을 남긴 날(활성일)에 노출됐는데 아무도 안 누른 기사 = 연관성 낮을 가능성
  - 그런 기사 제목에 자주 나오고, 눌린 기사에는 안 나오는 단어 → 제외어 후보 (자동 반영 X, 관리자가 판단)

환경변수: FEEDBACK_KEY (Apps Script 스크립트 속성 READ_KEY와 같은 값)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import boolexpr  # noqa: E402

STOP = {"신규", "기대", "우려", "있다", "없다", "한다", "된다", "했다", "나선다", "추진", "개최", "발표", "전망", "가능", "확대", "강화", "지원", "계획", "예정",
        "본격", "첫", "최대", "최초", "역대", "돌파", "나서", "위한", "대해", "따른", "가운데", "이후", "올해도", "하는", "되는", "이상", "이하",
        "기자", "단독", "종합", "속보", "포토", "사진", "영상", "오늘", "내년", "올해", "지난해", "관련", "위해", "통해", "대한", "이번",
        "에서", "으로", "까지", "부터", "했다", "한다", "있다", "없다", "추진", "발표", "개최", "진행", "확대", "강화", "지원"}


def ts_key(ts: str) -> str:
    """시트 시각은 ISO 또는 'Thu Dec 24 2026 08:51:23 GMT+0900 (…)' 형태로 옴 → 정렬 가능한 ISO로"""
    ts = str(ts or "")
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(dt.timezone.utc).isoformat()
    except ValueError:
        pass
    m = re.match(r"\w{3} (\w{3}) (\d{1,2}) (\d{4}) (\d{2}:\d{2}:\d{2}) GMT([+-]\d{4})", ts)
    if m:
        d = dt.datetime.strptime(f"{m[1]} {m[2]} {m[3]} {m[4]} {m[5]}", "%b %d %Y %H:%M:%S %z")
        return d.astimezone(dt.timezone.utc).isoformat()
    return ts


def day_key(v) -> str:
    """시트가 날짜로 바꿔 버린 값('Thu Dec 24 2026 00:00:00 GMT+0900 …')도 YYYY-MM-DD(KST)로"""
    v = str(v or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", v):
        return v
    iso = ts_key(v)
    try:
        return dt.datetime.fromisoformat(iso).astimezone(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
    except ValueError:
        return v[:10]


def words(title: str) -> set[str]:
    # 숫자가 들어간 말(15명, 1등, 3분기, 2027년)은 제외어로 쓸모가 없어 뺌
    toks = [t for t in boolexpr.normalize(title).split() if len(t) >= 2 and not re.search(r"\d", t)]
    # 조사 떼기(간단): 끝의 은/는/이/가/을/를/에/의/도/와/과/로
    toks = [re.sub(r"(은|는|이|가|을|를|에|의|도|와|과|로)$", "", t) if len(t) > 2 else t for t in toks]
    toks = [t for t in toks if len(t) >= 2 and t not in STOP]
    return set(toks) | {f"{a} {b}" for a, b in zip(toks, toks[1:])}


def main() -> None:
    cfg = json.loads((ROOT / "config" / "queries.json").read_text(encoding="utf-8"))
    url = cfg["brief"].get("feedback_url", "")
    key = os.environ.get("FEEDBACK_KEY", "").strip()
    if not url or not key:
        print("[SKIP] feedback_url 또는 FEEDBACK_KEY가 없어 리포트를 만들지 않습니다.")
        return
    fcfg = cfg.get("feedback", {})
    window = int(fcfg.get("window_days", 60))
    min_cnt = int(fcfg.get("min_word_count", 3))

    data = fetch(url, key)
    if "rows" not in data:
        sys.exit(f"[ERROR] 피드백 읽기 실패: {data}")
    today = dt.date.today()
    report = build(cfg, data["rows"], (today - dt.timedelta(days=window)).isoformat(), today.isoformat(), min_cnt)
    report["window_days"] = window
    out = ROOT / "reports" / "feedback.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[DONE] 활성일 {report['active_days']}일, 참여 기기 {report['users']}, 👍 {report['total_likes']} / 👎 {report['total_dislikes']} → reports/feedback.json")
    sync_requests(url, key)


def fetch(url: str, key: str, what: str = "") -> dict:
    q = {"key": key, **({"what": what} if what else {})}
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(q)}", headers={"User-Agent": "morning-brief"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def sync_requests(url: str, key: str) -> None:
    """개선 요청을 받아 수신자 목록과 같은 키(RECIPIENTS_KEY)로 암호화해 reports/requests.enc 에 저장 (관리자만 열람)"""
    rkey = os.environ.get("RECIPIENTS_KEY", "").strip()
    if not rkey:
        print("[SKIP] RECIPIENTS_KEY가 없어 개선 요청을 저장하지 않습니다.")
        return
    try:
        data = fetch(url, key, "requests")
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 개선 요청 읽기 실패: {exc}")
        return
    if "requests" not in data:
        print(f"[WARN] 개선 요청 읽기 실패(스크립트 업데이트 필요?): {data}")
        return
    import base64
    import hashlib
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    reqs = []
    for r in data["requests"]:
        rid = hashlib.sha1(f"{r.get('ts')}|{r.get('text')}".encode("utf-8")).hexdigest()[:12]
        reqs.append({"id": rid, "ts": ts_key(r.get("ts", "")), "name": r.get("name", ""), "text": r.get("text", "")})
    reqs.sort(key=lambda x: x["ts"], reverse=True)
    iv = os.urandom(12)
    ct = AESGCM(base64.b64decode(rkey)).encrypt(iv, json.dumps(reqs, ensure_ascii=False).encode("utf-8"), None)
    out = ROOT / "reports" / "requests.enc"
    old = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    if old.get("n") == len(reqs) and old.get("last") == (reqs[0]["id"] if reqs else ""):
        print(f"[DONE] 개선 요청 변화 없음 ({len(reqs)}건)")
        return
    out.write_text(json.dumps({"n": len(reqs), "last": reqs[0]["id"] if reqs else "",
                               "iv": base64.b64encode(iv).decode(), "data": base64.b64encode(ct).decode()}), encoding="utf-8")
    print(f"[DONE] 개선 요청 {len(reqs)}건 → reports/requests.enc")


def build(cfg: dict, rows: list, since: str, until: str, min_cnt: int = 3) -> dict:
    # 기기별 마지막 상태만 인정: like / dislike / (취소되면) 없음
    state: dict[tuple, str | None] = {}
    for row in sorted(rows, key=lambda x: ts_key(x.get("ts", ""))):
        k, t = (row.get("uid"), day_key(row.get("d")), row.get("link")), row.get("t")
        if t in ("like", "dislike"):
            state[k] = t
        elif t in ("unlike", "undislike") and state.get(k) == t[2:]:
            state[k] = None
    likes: Counter = Counter()
    dislikes: Counter = Counter()
    users = set()
    for (uid, d, link), t in state.items():
        if t == "like":
            likes[(d, link)] += 1
        elif t == "dislike":
            dislikes[(d, link)] += 1
        if t:
            users.add(uid)
    active = sorted({d for (d, _l), n in (likes + dislikes).items() if n and since <= d <= until})
    by_cat = defaultdict(lambda: {"shown": 0, "liked": 0, "likes": 0, "disliked": 0, "liked_items": [], "unliked_items": [],
                                  "disliked_items": [], "w_un": Counter(), "w_li": Counter(), "w_dis": Counter(),
                                  "out_shown": Counter(), "out_liked": Counter(), "out_dis": Counter()})
    for d in active:
        f = ROOT / "docs" / "data" / f"{d}.json"
        if not f.exists():
            continue
        for sec in json.loads(f.read_text(encoding="utf-8"))["sections"]:
            c = by_cat[sec["name"]]
            for it in sec["items"]:
                n = likes.get((d, it["link"]), 0)
                bad = dislikes.get((d, it["link"]), 0)
                ws = words(it["title"])
                c["shown"] += 1
                c["out_shown"][it["outlet"]] += 1
                rec = {"d": d, "title": it["title"], "outlet": it["outlet"], "link": it["link"], "likes": n, "dislikes": bad}
                if n > bad:
                    c["liked"] += 1
                    c["likes"] += n
                    c["out_liked"][it["outlet"]] += 1
                    c["w_li"].update(ws)
                    c["liked_items"].append(rec)
                elif bad:
                    c["disliked"] += 1
                    c["out_dis"][it["outlet"]] += 1
                    c["w_dis"].update(ws)
                    c["disliked_items"].append(rec)
                else:
                    c["w_un"].update(ws)
                    c["unliked_items"].append(rec)

    cats = []
    for kw in cfg["keywords"]:
        name = kw["name"]
        c = by_cat.get(name)
        if not c or not c["shown"]:
            cats.append({"name": name, "shown": 0, "liked": 0, "rate": None})
            continue
        own = {w for g in _groups(kw) for w in g}

        def not_own(w: str) -> bool:
            return w not in own and not any(w in o or o in w for o in own)

        # 👎가 붙은 기사 단어 = 강한 신호(1건부터), 아무도 안 누른 기사 단어 = 약한 신호(min_cnt건 이상)
        strong = [{"word": w, "disliked": n, "unliked": c["w_un"][w], "strength": "강"} for w, n in c["w_dis"].most_common()
                  if c["w_li"][w] == 0 and not_own(w)][:10]
        weak = [{"word": w, "disliked": 0, "unliked": n, "strength": "약"} for w, n in c["w_un"].most_common()
                if n >= min_cnt and c["w_li"][w] == 0 and c["w_dis"][w] == 0 and not_own(w)][:10]
        weak_outlets = [{"outlet": o, "shown": n, "disliked": c["out_dis"][o]} for o, n in c["out_shown"].most_common()
                        if n >= 5 and c["out_liked"][o] == 0][:8]
        cats.append({
            "name": name, "shown": c["shown"], "liked": c["liked"], "likes": c["likes"], "disliked": c["disliked"],
            "rate": round(c["liked"] / c["shown"] * 100, 1),
            "bad_rate": round(c["disliked"] / c["shown"] * 100, 1),
            "top_liked": sorted(c["liked_items"], key=lambda x: -x["likes"])[:5],
            "top_disliked": sorted(c["disliked_items"], key=lambda x: -x["dislikes"])[:8],
            "exclude_candidates": strong + weak,
            "weak_outlets": weak_outlets,
            "unliked_sample": c["unliked_items"][-8:],
        })

    in_range = {k: v for k, v in state.items() if since <= (k[1] or "") <= until}
    return {
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="minutes"),
        "since": since, "until": until, "active_days": len(active), "first_day": active[0] if active else None,
        "users": len({k[0] for k, v in in_range.items() if v}),
        "total_likes": sum(1 for v in in_range.values() if v == "like"),
        "total_dislikes": sum(1 for v in in_range.values() if v == "dislike"), "categories": cats,
    }


def _groups(kw: dict) -> list[list[str]]:
    try:
        return boolexpr.positive_groups(kw.get("search") or kw["name"])
    except boolexpr.ExprError:
        return [[kw["name"].lower()]]


if __name__ == "__main__":
    main()
