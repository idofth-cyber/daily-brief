"""프로본부 모닝 브리프 수집기.

사용법:
  python scripts/build_brief.py                # 실행 시각 기준 직전 24시간
  python scripts/build_brief.py --date 2026-12-14   # 그날(KST 00:00~24:00) 기사, 지표는 그날 기준

결과: docs/data/YYYY-MM-DD.json, docs/data/dates.json
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import email.utils
import html
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import boolexpr  # noqa: E402
CONFIG_FILE = ROOT / "config" / "queries.json"
DATA_DIR = ROOT / "docs" / "data"
KST = ZoneInfo("Asia/Seoul")
WEEKDAYS = "월화수목금토일"
UA = "Mozilla/5.0 (compatible; morning-brief/1.0)"


# ---------------------------------------------------------------- 공통

def http_get(url: str, timeout: int, retries: int = 2) -> bytes:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (429, 503):   # 일시 차단(요청 과다) → 더 길게 쉬었다가 재시도
                time.sleep((8, 20, 40)[min(attempt, 2)])
            else:
                time.sleep(1.5 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{type(last).__name__}: {last}")


def domain_of(url: str) -> str:
    host = urllib.parse.urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def fmt_kst(d: dt.datetime) -> str:
    return d.astimezone(KST).strftime("%m-%d %H:%M")


# ---------------------------------------------------------------- 뉴스 수집

def fetch_rss(query: str, scope: str, timeout: int) -> list[dict]:
    q = urllib.parse.quote(f"{query} {scope}")
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    root = ET.fromstring(http_get(url, timeout))
    items = []
    for rank, node in enumerate(root.findall(".//item")):
        raw_title = html.unescape(node.findtext("title", "")).strip()
        src = node.find("source")
        outlet = (src.text or "").strip() if src is not None else ""
        src_url = src.get("url", "") if src is not None else ""
        title = raw_title
        if outlet and title.endswith(f" - {outlet}"):
            title = title[: -len(outlet) - 3].strip()
        elif " - " in title and not outlet:
            title, outlet = title.rsplit(" - ", 1)
        pub = node.findtext("pubDate") or ""
        try:
            published = email.utils.parsedate_to_datetime(pub)
        except Exception:  # noqa: BLE001
            published = None
        items.append({
            "title": title.strip(),
            "outlet": outlet.strip(),
            "domain": domain_of(src_url),
            "link": (node.findtext("link") or "").strip(),
            "published": published,
            "rank": rank,
        })
    return items


def build_filters(cfg: dict):
    f = cfg.get("filters", {})
    # 광고성 + 홍보성(수상·표창·봉사·기부 등) 제목 패턴 — 모든 카테고리 공통
    ad_res = [re.compile(p, re.I) for p in f.get("ad_title_patterns", []) + f.get("promo_title_patterns", [])]
    bad_domains = [d.lower() for d in f.get("excluded_domains", [])]
    bad_outlets = {o.lower() for o in f.get("excluded_outlets", [])}

    min_len = int(f.get("min_title_length", 12))
    ok_tld2 = {"kr", "co", "tv", "io", "me", "ai"}

    def blocked(item: dict, exclude_words: list[str]) -> bool:
        t = item["title"]
        if len(norm_title(t)) < min_len or t.startswith("사진="):
            return True
        tld = item["domain"].rsplit(".", 1)[-1]
        if len(tld) == 2 and tld not in ok_tld2:
            return True
        if any(r.search(t) for r in ad_res):
            return True
        dom = item["domain"]
        if any(dom == d or dom.endswith("." + d) for d in bad_domains):
            return True
        if item["outlet"].lower() in bad_outlets:
            return True
        tl = t.lower()
        return any(w and w.lower() in tl for w in exclude_words)

    return blocked


_TAG_RE = re.compile(r"[\[\(【<〈][^\]\)】>〉]{1,12}[\]\)】>〉]")
_NONWORD_RE = re.compile(r"[^0-9a-zA-Z가-힣]")


def norm_title(t: str) -> str:
    t = _TAG_RE.sub("", t)
    return _NONWORD_RE.sub("", t).lower()


def bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def kw_queries(kw: dict) -> list[str]:
    return boolexpr.to_google_queries(kw.get("search") or kw["name"])


def kw_terms(kw: dict) -> list[list[str]]:
    """제목 매칭 가산점용 검색어 묶음 (검색 조건식의 '포함' 검색어들)"""
    try:
        return [g for g in boolexpr.positive_groups(kw.get("search") or kw["name"]) if g]
    except boolexpr.ExprError:
        return [[kw["name"].lower()]]


def outlet_allowed_fn(kw: dict, majors: list[str]):
    mode = kw.get("outlet_mode", "all")
    if mode == "major":
        allow = majors
    elif mode == "custom":
        allow = [a.strip().lower() for a in kw.get("allowed_outlets", []) if a.strip()]
    else:
        return lambda item: True

    def ok(item: dict) -> bool:
        o, d = item["outlet"].lower(), item["domain"]
        for a in allow:
            if "." in a and (d == a or d.endswith("." + a)):
                return True
            if o == a or o.startswith(a):
                return True
        return False

    return ok


# ---------------------------------------------------------------- 오래된 기사 걸러내기
# 구글 뉴스가 몇 년 전 기사를 새 날짜로 다시 띄우는 경우가 있음 → 혼자 보도된(1개 언론) 기사만 원문을 열어 실제 게재일 확인
_STALE_CACHE: dict[str, bool] = {}
_STALE_BUDGET = {"until": 0.0, "n": 0}
_DATE_PATTERNS = [
    r'(?:article:published_time|datePublished|og:regDate|pubdate|article:published)["\'][^>]{0,40}?(?:content=)?["\']?\s*["\']?(20\d{2})[-./](\d{1,2})[-./](\d{1,2})',
    r'"datePublished"\s*:\s*"(20\d{2})-(\d{2})-(\d{2})',
    r'(?:입력|등록|기사입력|승인|게재)\s*[:：]?\s*(20\d{2})[-./](\d{1,2})[-./](\d{1,2})',
    r'(?:created|publish|regdate|reg_date|writedate|pubdate|pub_date|issued)[\w"\'\s.:=-]{0,40}?(20\d{2})[-./](\d{1,2})[-./](\d{1,2})',
]


def article_is_stale(link: str, start: dt.datetime, timeout: int) -> bool:
    """원문 게재일이 수집 기간 시작보다 3일 넘게 이전이면 True. 확인 못 하면 False(그대로 둠)"""
    if link in _STALE_CACHE:
        return _STALE_CACHE[link]
    if not _STALE_BUDGET["until"]:
        _STALE_BUDGET["until"] = time.time() + 300   # 한 번 실행에 최대 5분만 확인
    if time.time() > _STALE_BUDGET["until"] or _STALE_BUDGET["n"] >= 200:
        return False
    _STALE_BUDGET["n"] += 1
    stale = False
    try:
        url = link
        if "news.google.com" in link:
            from googlenewsdecoder import gnewsdecoder  # Actions에서 설치
            r = gnewsdecoder(link, interval=0)
            url = r.get("decoded_url") if r.get("success") else None
        if url:
            html = http_get(url, min(timeout, 8)).decode("utf-8", "ignore")[:300000]
            for pat in _DATE_PATTERNS:
                m = re.search(pat, html, re.I)
                if m:
                    d = dt.date(int(m[1]), int(m[2]), int(m[3]))
                    stale = d < (start.astimezone(KST).date() - dt.timedelta(days=3))
                    break
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 게재일 확인 실패: {exc}", file=sys.stderr)
    _STALE_CACHE[link] = stale
    if stale:
        print(f"[INFO] 오래된 기사 제외: {link}", file=sys.stderr)
    return stale


def collect_news(cfg: dict, start: dt.datetime, end: dt.datetime, manual_date: str | None):
    col = cfg["collector"]
    timeout = int(col.get("request_timeout_sec", 20))
    thr = float(col.get("similarity_threshold", 0.5))
    blocked = build_filters(cfg)
    majors = [m.lower() for m in cfg.get("major_outlets", [])]

    def is_major(item: dict) -> bool:
        o, d = item["outlet"].lower(), item["domain"]
        for m in majors:
            if "." in m:
                if d == m or d.endswith("." + m):
                    return True
            elif o == m or o.startswith(m):
                return True
        return False

    if manual_date:
        d = dt.date.fromisoformat(manual_date)
        scope = f"after:{d - dt.timedelta(days=1)} before:{d + dt.timedelta(days=1)}"
    else:
        scope = "when:1d"

    keywords = [k for k in cfg["keywords"] if k.get("enabled", True)]   # 관리자가 끈 카테고리는 수집하지 않음
    errors: dict[int, list[str]] = {}
    articles: list[dict] = []
    seen_links: dict[str, int] = {}

    title_filters = {}
    queries_of = {}
    for ki, kw in enumerate(keywords):
        try:
            queries_of[ki] = kw_queries(kw)
        except boolexpr.ExprError as exc:
            queries_of[ki] = []
            errors.setdefault(ki, []).append(f"검색 조건식 오류: {exc}")
        tf = (kw.get("title_filter") or "").strip()
        if tf:
            try:
                tree = boolexpr.parse(tf)
                title_filters[ki] = tree
            except boolexpr.ExprError as exc:
                errors.setdefault(ki, []).append(f"제목 조건식 오류: {exc}")

    for ki, kw in enumerate(keywords):
        excl = kw.get("exclude_words", [])
        tf = title_filters.get(ki)
        for q in queries_of[ki]:
            try:
                fetched = fetch_rss(q, scope, timeout)
            except Exception as exc:  # noqa: BLE001
                errors.setdefault(ki, []).append(f"'{q}' 수집 실패: {exc}")
                print(f"[WARN] {kw['name']} / {q}: {exc}", file=sys.stderr)
                continue
            n = max(len(fetched), 1)
            for it in fetched:
                if not it["title"] or it["published"] is None:
                    continue
                if not (start <= it["published"] < end):
                    continue
                if blocked(it, excl):
                    continue
                if tf is not None and not boolexpr.evaluate(tf, it["title"]):
                    continue
                key = it["link"] or (it["outlet"] + it["title"])
                score = it["rank"] / n
                if key in seen_links:
                    a = articles[seen_links[key]]
                    a["kw_rank"][ki] = min(a["kw_rank"].get(ki, 9), score)
                    continue
                it["kw_rank"] = {ki: score}
                it["norm"] = norm_title(it["title"])
                it["grams"] = bigrams(it["norm"])
                it["major"] = is_major(it)
                seen_links[key] = len(articles)
                articles.append(it)
            time.sleep(0.3)

    # 전문지 넓은 검색: 카테고리에 specialist_search 가 있으면 전문지 사이트별로 넓은 조건으로 한 번 더 검색
    # (전문지 기사는 넓은 키워드만 맞아도 후보가 됨. 다른 언론사 기사는 여기서 받지 않음)
    domains = {k: v.lower() for k, v in cfg.get("outlet_domains", {}).items()}
    for ki, kw in enumerate(keywords):
        broad = (kw.get("specialist_search") or "").strip()
        specs = [x.strip() for x in kw.get("specialist_outlets", []) if x.strip()]
        if not broad or not specs:
            continue
        try:
            bq = boolexpr.to_google_queries(broad)
        except boolexpr.ExprError as exc:
            errors.setdefault(ki, []).append(f"전문지 넓은 검색어 오류: {exc}")
            continue
        or_q = bq[0] if len(bq) == 1 else "(" + " OR ".join(bq) + ")"
        tf = title_filters.get(ki)
        for sp in specs:
            dom = sp.lower() if "." in sp else domains.get(sp)
            if not dom:
                continue
            try:
                fetched = fetch_rss(f"{or_q} site:{dom}", scope, timeout)
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] {kw['name']} / 전문지 {sp}: {exc}", file=sys.stderr)
                continue
            n = max(len(fetched), 1)
            for it in fetched:
                d = it["domain"]
                if not (d == dom or d.endswith("." + dom)):
                    continue
                if not it["title"] or it["published"] is None or not (start <= it["published"] < end):
                    continue
                if blocked(it, kw.get("exclude_words", [])):
                    continue
                if tf is not None and not boolexpr.evaluate(tf, it["title"]):
                    continue
                key = it["link"] or (it["outlet"] + it["title"])
                score = 0.5 + it["rank"] / n / 2   # 본 검색보다 한 단계 낮은 관련도
                if key in seen_links:
                    a = articles[seen_links[key]]
                    a["kw_rank"][ki] = min(a["kw_rank"].get(ki, 9), score)
                    continue
                it["kw_rank"] = {ki: score}
                it["norm"] = norm_title(it["title"])
                it["grams"] = bigrams(it["norm"])
                it["major"] = is_major(it)
                seen_links[key] = len(articles)
                articles.append(it)
            time.sleep(0.3)

    # 같은 소식 묶기: 글자 2-gram에 희소도(IDF) 가중치를 주고, 겹치는 비중이 크면 같은 소식으로 봄
    n_art = max(len(articles), 1)
    df: dict[str, int] = {}
    for a in articles:
        for g in a["grams"]:
            df[g] = df.get(g, 0) + 1
    idf = {g: math.log(n_art / c) + 0.1 for g, c in df.items()}
    weight = [sum(idf[g] for g in a["grams"]) for a in articles]
    common = max(3, int(n_art * 0.04))
    index: dict[str, list[int]] = {}
    for ai, a in enumerate(articles):
        for g in a["grams"]:
            if df[g] <= common:
                index.setdefault(g, []).append(ai)
    # 연쇄 병합을 막기 위해 '대표 기사(앞 3건)'와만 비교해서 묶음
    order = sorted(range(len(articles)), key=lambda i: (not articles[i]["major"], min(articles[i]["kw_rank"].values())))
    clusters: list[dict] = []
    owner: dict[int, int] = {}
    leaders: dict[str, list[int]] = {}
    for ai in order:
        a = articles[ai]
        shared: dict[int, float] = {}
        for g in a["grams"]:
            if df[g] <= common:
                for li in leaders.get(g, ()):
                    shared[li] = shared.get(li, 0.0) + idf[g]
        best, best_sim = None, 0.0
        for li, w in shared.items():
            sim = w / min(weight[ai], weight[li])
            if sim >= thr and sim > best_sim:
                best, best_sim = li, sim
        if best is None:
            owner[ai] = len(clusters)
            clusters.append({"items": [a], "leaders": 1})
            for g in a["grams"]:
                if df[g] <= common:
                    leaders.setdefault(g, []).append(ai)
        else:
            ci = owner[best]
            clusters[ci]["items"].append(a)
            if clusters[ci]["leaders"] < 5:
                clusters[ci]["leaders"] += 1
                owner[ai] = ci
                for g in a["grams"]:
                    if df[g] <= common:
                        leaders.setdefault(g, []).append(ai)

    # 2차: 묶음끼리 비교 (묶음 안 기사들의 2-gram 빈도×IDF 벡터 코사인 유사도)
    merge_thr = float(col.get("cluster_merge_threshold", 0.3))

    def profile(c: dict) -> dict[str, float]:
        v: dict[str, float] = {}
        for i in c["items"]:
            for g in i["grams"]:
                if df[g] <= common * 3:
                    v[g] = v.get(g, 0.0) + idf[g]
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {g: x / norm for g, x in v.items()}

    merged = True
    while merged:
        merged = False
        profs = [profile(c) for c in clusters]
        inv: dict[str, list[int]] = {}
        for ci, pv in enumerate(profs):
            for g in pv:
                inv.setdefault(g, []).append(ci)
        absorbed: set[int] = set()
        for ci in range(len(clusters)):
            if ci in absorbed:
                continue
            dots: dict[int, float] = {}
            for g, x in profs[ci].items():
                for cj in inv[g]:
                    if cj > ci and cj not in absorbed:
                        dots[cj] = dots.get(cj, 0.0) + x * profs[cj][g]
            for cj, d in dots.items():
                if d >= merge_thr:
                    clusters[ci]["items"].extend(clusters[cj]["items"])
                    absorbed.add(cj)
                    merged = True
        clusters = [c for ci, c in enumerate(clusters) if ci not in absorbed]

    for c in clusters:
        c["outlets"] = {i["outlet"] for i in c["items"] if i["outlet"]}
        c["has_major"] = any(i["major"] for i in c["items"])
        c["kw_rank"], hits = {}, {}
        for i in c["items"]:
            for ki, r in i["kw_rank"].items():
                c["kw_rank"][ki] = min(c["kw_rank"].get(ki, 9), r)
                hits[ki] = hits.get(ki, 0) + 1
        # 묶음 기사 중 그 키워드로 검색된 비중이 너무 낮으면(본문에 스치듯 언급) 그 키워드에서는 제외
        need = max(1, round(len(c["items"]) * float(col.get("min_keyword_share", 0.2))))
        c["kw_rank"] = {ki: r for ki, r in c["kw_rank"].items() if hits[ki] >= need}
        c["titles"] = " ".join(i["title"] for i in c["items"]).lower()

    default_max = int(col.get("default_max_items", 10))
    per_outlet = int(col.get("max_per_outlet", 2))
    prefer_title = bool(col.get("prefer_title_match", True))
    # 지난 날짜 검색은 구글이 시각 없이 날짜만 주는 기사가 많음(08:00 GMT로 표기) → 그 기사는 시각 표시 생략
    def pub_label(d: dt.datetime) -> str:
        if manual_date and d.astimezone(dt.timezone.utc).strftime("%H:%M:%S") == "08:00:00":
            return d.astimezone(KST).strftime("%m-%d")
        return fmt_kst(d)

    used: set[int] = set()
    sections = []
    for ki, kw in enumerate(keywords):
        limit = int(kw.get("max_items") or default_max)
        cands = [ci for ci, c in enumerate(clusters) if ki in c["kw_rank"] and ci not in used]
        terms = kw_terms(kw)
        allowed = outlet_allowed_fn(kw, majors)

        def in_title(ci: int) -> bool:
            return any(all(w in clusters[ci]["titles"] for w in alt) for alt in terms)

        def score(ci: int) -> float:
            n = len(clusters[ci]["outlets"])
            return n if (not prefer_title or in_title(ci)) else n * 0.5

        cands.sort(key=lambda ci: (-score(ci),
                                   not clusters[ci]["has_major"],
                                   clusters[ci]["kw_rank"][ki]))
        # 전문지 쿼터: 카테고리별 전문지 그룹에서 최소 N자리 먼저 배정 → 나머지는 공통 목록(+전문지)에서 순위대로
        spec_list = [x for x in kw.get("specialist_outlets", []) if x.strip()]
        spec_match = spec_list + [domains[x] for x in spec_list if x in domains]
        is_spec = outlet_allowed_fn({"outlet_mode": "custom", "allowed_outlets": spec_match}, majors) \
            if spec_list else (lambda i: False)
        spec_min = min(int(kw.get("specialist_min", 3)) if spec_list else 0, limit)

        def main_ok(i: dict) -> bool:
            return allowed(i) or is_spec(i)

        outlet_count: dict[str, int] = {}
        chosen: list[tuple[int, dict, bool]] = []

        def take(ci: int, ok, prefer_spec: bool) -> bool:
            c = clusters[ci]
            reps = sorted(c["items"], key=lambda i: (not (is_spec(i) if prefer_spec else i["major"]),
                                                    ki not in i["kw_rank"], i["kw_rank"].get(ki, 9), i["published"]))
            rep = next((i for i in reps if ok(i) and outlet_count.get(i["outlet"], 0) < per_outlet), None)
            if rep is None:
                return False
            if len(c["outlets"]) == 1 and article_is_stale(rep["link"], start, timeout):
                used.add(ci)   # 몇 년 전 기사를 구글이 새 날짜로 띄운 것 → 건너뛰고 다음 순위로
                return False
            outlet_count[rep["outlet"]] = outlet_count.get(rep["outlet"], 0) + 1
            used.add(ci)
            chosen.append((ci, rep, is_spec(rep)))
            return True

        def spec_n(ci: int) -> int:
            return len({i["outlet"] for i in clusters[ci]["items"] if is_spec(i)})

        def spec_share(ci: int) -> float:
            # 전문지가 주로 다룬 소식 우선 (대형 언론이 다 쓴 큰 소식은 일반 자리로)
            return round(spec_n(ci) / max(len(clusters[ci]["outlets"]), 1), 1)

        if spec_min:
            spec_cands = sorted((ci for ci in cands if any(is_spec(i) for i in clusters[ci]["items"])),
                                key=lambda ci: (-spec_share(ci), -spec_n(ci), cands.index(ci)))
            got = 0
            for ci in spec_cands:
                if got >= spec_min:
                    break
                got += take(ci, is_spec, True)
        for ci in cands:
            if len(chosen) >= limit:
                break
            if ci not in used:
                take(ci, main_ok, False)

        order = {ci: n for n, ci in enumerate(cands)}
        chosen.sort(key=lambda x: order[x[0]])
        picked = [{
            "title": rep["title"],
            "link": rep["link"],
            "outlet": rep["outlet"],
            "published": rep["published"].astimezone(KST).isoformat(timespec="minutes"),
            "published_label": pub_label(rep["published"]),
            "outlet_count": len(clusters[ci]["outlets"]),
            "specialist": spec,
        } for ci, rep, spec in chosen]
        err = errors.get(ki)
        all_failed = bool(err) and (not queries_of[ki] or len(err) >= len(queries_of[ki]))
        sections.append({
            "name": kw["name"],
            "items": picked,
            "error": "수집 실패: " + "; ".join(err) if all_failed else None,
            "warnings": err if err and not all_failed else [],
        })
    return sections


# ---------------------------------------------------------------- 금융지표

def series_ecos(spec: dict, start: dt.date, end: dt.date, key: str, timeout: int):
    url = (f"https://ecos.bok.or.kr/api/StatisticSearch/{urllib.parse.quote(key)}/json/kr/1/1000/"
           f"{spec['stat']}/D/{start:%Y%m%d}/{end:%Y%m%d}/{spec['item']}")
    data = json.loads(http_get(url, timeout))
    if "StatisticSearch" not in data:
        msg = data.get("RESULT", {}).get("MESSAGE", str(data)[:120])
        raise RuntimeError(f"ECOS: {msg}")
    out = []
    for row in data["StatisticSearch"]["row"]:
        try:
            out.append((dt.datetime.strptime(row["TIME"], "%Y%m%d").date(), float(row["DATA_VALUE"])))
        except (ValueError, KeyError):
            continue
    return out


def series_fred(sid: str, start: dt.date, end: dt.date, key: str | None, timeout: int):
    if key:
        url = ("https://api.stlouisfed.org/fred/series/observations?" + urllib.parse.urlencode({
            "series_id": sid, "api_key": key, "file_type": "json",
            "observation_start": start.isoformat(), "observation_end": end.isoformat()}))
        data = json.loads(http_get(url, timeout))
        rows = [(o["date"], o["value"]) for o in data.get("observations", [])]
    else:
        raw = http_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", 10, retries=0).decode("utf-8")
        if not raw.startswith("observation_date") and not raw.startswith("DATE"):
            raise RuntimeError("FRED CSV 응답 이상")
        rows = list(csv.reader(io.StringIO(raw)))[1:]
    out = []
    for d, v in rows:
        try:
            day = dt.date.fromisoformat(d)
            if start <= day <= end:
                out.append((day, float(v)))
        except ValueError:
            continue
    return out


def series_yahoo(sym: str, start: dt.date, end: dt.date, timeout: int):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?"
           f"range=2y&interval=1d")
    res = json.loads(http_get(url, timeout))["chart"]["result"][0]
    off = int(res["meta"].get("gmtoffset", 0))
    out = []
    for t, c in zip(res.get("timestamp") or [], res["indicators"]["quote"][0]["close"]):
        if c is None:
            continue
        day = dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date()
        if start <= day <= end:
            out.append((day, float(c)))
    return out


_OPINET_CACHE: dict = {}


def series_opinet(col: str, start: dt.date, end: dt.date, timeout: int):
    """한국석유공사 오피넷 국제유가 (일별, $/bbl): dubai / brent / wti"""
    key = (start, end)
    if key not in _OPINET_CACHE:
        body = urllib.parse.urlencode([
            ("TERM", "D"), ("STDDATE", f"{start:%Y%m%d}"), ("ENDDATE", f"{end:%Y%m%d}"),
            ("OILSRTCD", "001"), ("OILSRTCD", "002"), ("OILSRTCD", "003"), ("SEL_DIV", "div_dar"),
            ("OILSRTCD1", "001"), ("OILSRTCD2", "002"), ("OILSRTCD3", "003")]).encode()
        req = urllib.request.Request("https://www.opinet.co.kr/glopcoilSelect.do", data=body,
                                     headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            page = resp.read().decode("utf-8", "ignore")
        i = page.find('id="tbody2"')
        if i < 0:
            raise RuntimeError("오피넷 표를 찾지 못함")
        rows = {}
        for tr in re.findall(r"<tr>(.*?)</tr>", page[i:page.find("</tbody>", i)], re.S):
            cells = [re.sub(r"\s+", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            m = re.match(r"(\d{2})년(\d{2})월(\d{2})일", cells[0] if cells else "")
            if not m or len(cells) < 4:
                continue
            day = dt.date(2000 + int(m[1]), int(m[2]), int(m[3]))
            vals = {}
            for name, c in zip(("dubai", "brent", "wti"), cells[1:4]):
                try:
                    vals[name] = float(c.replace(",", ""))
                except ValueError:
                    pass
            rows[day] = vals
        _OPINET_CACHE[key] = rows
    return sorted((d, v[col]) for d, v in _OPINET_CACHE[key].items() if col in v and v[col] > 0)


def series_kpx_smp(start: dt.date, end: dt.date, timeout: int, weeks_back: int = 0):
    """전력거래소 육지 SMP 일별 가중평균 (원/kWh). 한 번 조회에 기준일 포함 7일치."""
    out = {}
    anchors = [end, one_year_before(end) + dt.timedelta(days=3)] + [end - dt.timedelta(days=7 * k) for k in range(1, weeks_back + 1)]
    for anchor in anchors:
        url = f"https://new.kpx.or.kr/smpInland.es?mid=a10606080100&device=pc&issue_date={anchor}"
        text = re.sub(r"\s+", "", re.sub(r"<[^>]+>", "|", http_get(url, timeout).decode("utf-8", "ignore")))
        heads = re.findall(r"(\d{2})\.(\d{2})\|\((.)\)", text)[:7]
        m = re.search(r"가중평균((?:\|+[\d.,]+){7})", text)
        if not heads or not m:
            raise RuntimeError("전력거래소 SMP 표를 찾지 못함")
        vals = [float(v.replace(",", "")) for v in re.findall(r"[\d.,]+", m[1])][:7]
        for (mm, dd, _), v in zip(heads, vals):
            year = anchor.year - (1 if int(mm) > anchor.month else 0)
            out[dt.date(year, int(mm), int(dd))] = v
    return sorted((d, v) for d, v in out.items() if start <= d <= end)


def last_on_or_before(series, day: dt.date):
    best = None
    for d, v in series:
        if d <= day and (best is None or d > best[0]):
            best = (d, v)
    return best


def one_year_before(day: dt.date) -> dt.date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def fmt_change(cur: float, ref: float, kind: str, dec: int):
    diff = cur - ref
    direction = "up" if diff > 1e-12 else "down" if diff < -1e-12 else "flat"
    arrow = {"up": "▲", "down": "▼", "flat": ""}[direction]
    if kind == "rate":
        text = f"{arrow}{abs(diff):.2f}%p" if direction != "flat" else "0.00%p"
    else:
        pct = diff / ref * 100 if ref else 0.0
        text = (f"{arrow}{abs(diff):,.{dec}f} ({pct:+.2f}%)" if direction != "flat"
                else f"0.00 (0.00%)")
    return text, direction


SERIES_OUT: dict = {}
SMP_WEEKS_BACK = 0
HISTORY_FILE = DATA_DIR / "markets.json"


def update_history(labels: list[str]) -> None:
    """지표별 일별 값을 docs/data/markets.json 에 누적 (기존 값과 합침, 최근 3년 유지)"""
    hist = {}
    if HISTORY_FILE.exists():
        try:
            hist = json.loads(HISTORY_FILE.read_text(encoding="utf-8")).get("series", {})
        except Exception:  # noqa: BLE001
            hist = {}
    cutoff = (dt.date.today() - dt.timedelta(days=365 * 3)).isoformat()
    for label, s in SERIES_OUT.items():
        old = {d: v for d, v in hist.get(label, {}).get("points", [])}
        for d, v in s["points"]:
            if v > 0 or s["kind"] == "rate":
                old[d.isoformat()] = round(v, 4)
        hist[label] = {k: s[k] for k in ("kind", "unit", "decimals")} | {
            "points": sorted([d, v] for d, v in old.items() if d >= cutoff and (v > 0 or s["kind"] == "rate"))}
    ordered = {l: hist[l] for l in labels if l in hist}
    HISTORY_FILE.write_text(json.dumps({"updated": dt.datetime.now(KST).isoformat(timespec="minutes"),
                                        "series": ordered}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def collect_markets(cfg: dict, base: dt.date):
    timeout = int(cfg["collector"].get("request_timeout_sec", 20))
    ecos_key = os.environ.get("ECOS_API_KEY", "").strip()
    fred_key = os.environ.get("FRED_API_KEY", "").strip() or None
    start = one_year_before(base) - dt.timedelta(days=20)
    rows, errors = [], []
    global SERIES_OUT
    SERIES_OUT = {}
    for m in cfg.get("markets", []):
        series, source, tried = None, None, []
        attempts = []
        if m.get("ecos") and ecos_key:
            attempts.append(("ECOS", lambda m=m: series_ecos(m["ecos"], start, base, ecos_key, timeout)))
        elif m.get("ecos"):
            tried.append("ECOS 키 없음")
        if m.get("opinet"):
            attempts.append(("오피넷", lambda m=m: series_opinet(m["opinet"], start, base, timeout)))
        if m.get("kpx_smp"):
            attempts.append(("전력거래소", lambda m=m: series_kpx_smp(start, base, timeout, SMP_WEEKS_BACK)))
        if m.get("fred"):
            attempts.append(("FRED", lambda m=m: series_fred(m["fred"], start, base, fred_key, timeout)))
        if m.get("yahoo"):
            attempts.append(("Yahoo", lambda m=m: series_yahoo(m["yahoo"], start, base, timeout)))
        for name, fn in attempts:
            try:
                s = fn()
                if s:
                    series, source = s, name
                    break
                tried.append(f"{name} 데이터 없음")
            except Exception as exc:  # noqa: BLE001
                tried.append(f"{name} 실패({str(exc)[:80]})")
        row = {"label": m["label"], "kind": m["kind"], "value": "-", "value_date": None,
               "change": "-", "change_dir": "flat", "yoy": "-", "yoy_dir": "flat", "source": source,
               "link": m.get("link") or ""}
        if series:
            SERIES_OUT[m["label"]] = {"kind": m["kind"], "unit": m.get("unit", "%" if m["kind"] == "rate" else ""),
                                      "decimals": int(m.get("decimals", 2)), "source": source, "points": series}
        if not series:
            row["note"] = " / ".join(tried) or "데이터 없음"
            errors.append(f"{m['label']}: {row['note']}")
            rows.append(row)
            continue
        dec = int(m.get("decimals", 2))
        cur = last_on_or_before(series, base)
        if not cur:
            row["note"] = "기준일 이전 값 없음"
            rows.append(row)
            continue
        prev = last_on_or_before(series, cur[0] - dt.timedelta(days=1))
        yoy = last_on_or_before(series, one_year_before(base))
        row["value"] = f"{cur[1]:,.{dec}f}%" if m["kind"] == "rate" else f"{cur[1]:,.{dec}f}"
        row["value_date"] = cur[0].isoformat() if cur[0] != base else None
        row["data_date"] = cur[0].isoformat()   # 해외지표·유가·SMP는 항상 기준일자를 보여 줌
        if prev:
            row["change"], row["change_dir"] = fmt_change(cur[1], prev[1], m["kind"], dec)
        if yoy:
            row["yoy"], row["yoy_dir"] = fmt_change(cur[1], yoy[1], m["kind"], dec)
            row["yoy_date"] = yoy[0].isoformat()
        if source == "Yahoo":
            row["note"] = "대체 출처(Yahoo)"
        if m.get("unit"):
            row["unit"] = m["unit"]
        rows.append(row)
    return rows, errors


# ---------------------------------------------------------------- 검색 색인

# ---------------------------------------------------------------- 청약 현황 (청약홈 · 공공데이터포털)
ODCLOUD = "https://api.odcloud.kr/api"


def _odcloud(path: str, params: dict, key: str, timeout: int) -> list[dict]:
    q = {"page": 1, "perPage": 500, "returnType": "JSON", "serviceKey": key, **params}
    raw = http_get(f"{ODCLOUD}/{path}?" + urllib.parse.urlencode(q), timeout)
    j = json.loads(raw.decode("utf-8"))
    if "data" not in j:
        raise RuntimeError(f"{j.get('code')} {j.get('msg')}")
    return j["data"]


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def collect_subscription(base: dt.date, timeout: int) -> dict:
    """기준일 신규 APT 분양공고 + 최근 1주 청약 접수 마감 단지의 1순위 경쟁률"""
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    out = {"base": base.isoformat(), "new": [], "closed": [], "error": None}
    if not key:
        out["error"] = "공공데이터포털 인증키(DATA_GO_KR_KEY)가 없어 청약 현황을 건너뜀"
        return out
    try:
        rows = _odcloud("ApplyhomeInfoDetailSvc/v1/getAPTLttotPblancDetail",
                        {"cond[RCRIT_PBLANC_DE::GTE]": (base - dt.timedelta(days=60)).isoformat(),
                         "cond[RCRIT_PBLANC_DE::LTE]": base.isoformat()}, key, timeout)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"청약홈 분양정보 수집 실패: {exc}"
        return out

    def info(r: dict) -> dict:
        return {"name": r.get("HOUSE_NM", ""), "area": r.get("SUBSCRPT_AREA_CODE_NM", ""),
                "address": r.get("HSSPLY_ADRES", ""), "households": r.get("TOT_SUPLY_HSHLDCO"),
                "builder": r.get("CNSTRCT_ENTRPS_NM", ""), "developer": r.get("BSNS_MBY_NM", ""),
                "notice_date": r.get("RCRIT_PBLANC_DE", ""), "receipt": f'{r.get("RCEPT_BGNDE", "")} ~ {r.get("RCEPT_ENDDE", "")}',
                "end_date": r.get("RCEPT_ENDDE", ""), "url": r.get("PBLANC_URL", ""),
                "house_no": r.get("HOUSE_MANAGE_NO"), "pblanc_no": r.get("PBLANC_NO")}

    b = base.isoformat()
    out["new"] = [info(r) for r in rows if r.get("RCRIT_PBLANC_DE") == b]
    lo = (base - dt.timedelta(days=6)).isoformat()
    closed = [info(r) for r in rows if lo <= (r.get("RCEPT_ENDDE") or "") <= b]
    closed.sort(key=lambda x: x["end_date"], reverse=True)
    for c in closed[:12]:
        try:
            cm = _odcloud("ApplyhomeInfoCmpetRtSvc/v1/getAPTLttotPblancCmpet",
                          {"cond[HOUSE_MANAGE_NO::EQ]": c["house_no"], "cond[PBLANC_NO::EQ]": c["pblanc_no"]}, key, timeout)
        except Exception as exc:  # noqa: BLE001
            c["cmpet_error"] = str(exc)
            out["closed"].append(c)
            continue
        supply: dict[str, float] = {}
        req = 0.0
        req_ty: dict[str, float] = {}
        best = (0.0, "")
        for r in cm:
            if str(r.get("SUBSCRPT_RANK_CODE", "1")).strip() not in ("1", "1순위"):
                continue
            ty = str(r.get("HOUSE_TY") or r.get("MODEL_NO") or "").strip()
            m_ty = re.match(r"^0*(\d+)(?:\.\d+)?\s*([A-Za-z]*)$", ty)
            if m_ty:
                ty = f"{m_ty[1]}{m_ty[2]}"   # 059.9900B → 59B (전용면적 ㎡ + 타입)
            sup = _num(r.get("SUPLY_HSHLDCO"))
            if sup:
                supply[ty] = max(supply.get(ty, 0), sup)
            rc = _num(r.get("REQ_CNT")) or 0
            req += rc
            req_ty[ty] = req_ty.get(ty, 0) + rc
            rate = _num(r.get("CMPET_RATE"))
            if rate and rate > best[0]:
                best = (rate, ty)
        if not best[0]:   # 공식 경쟁률이 '미달' 등 숫자가 아니면 주택형별 접수÷공급으로 계산
            for ty, sup in supply.items():
                if sup and req_ty.get(ty, 0) / sup > best[0]:
                    best = (round(req_ty[ty] / sup, 2), ty)
        tot = sum(supply.values())
        c.update({"supply": int(tot) if tot else None, "requests": int(req),
                  "avg_rate": round(req / tot, 2) if tot else None,
                  "max_rate": best[0] or None, "max_type": best[1]})
        out["closed"].append(c)
        time.sleep(0.2)
    return out


def write_search_index() -> int:
    """지난 브리프 기사를 월별 파일로 (홈페이지 검색창용, 검색할 때만 최근 달부터 불러옴)
    docs/data/search/YYYY-MM.json = [[날짜, 카테고리, 제목, 언론사, 링크, 보도언론사수], ...]"""
    out_dir = DATA_DIR / "search"
    out_dir.mkdir(exist_ok=True)
    months: dict[str, list] = {}
    for f in sorted(DATA_DIR.glob("20??-??-??.json"), reverse=True):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        rows = months.setdefault(d["date"][:7], [])
        for sec in d.get("sections", []):
            for it in sec.get("items", []):
                rows.append([d["date"], sec["name"], it["title"], it.get("outlet", ""), it["link"], it.get("outlet_count", 1)])
    for m, rows in months.items():
        (out_dir / f"{m}.json").write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out_dir / "months.json").write_text(json.dumps(sorted(months, reverse=True)), encoding="utf-8")
    return sum(len(r) for r in months.values())


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="기준일 YYYY-MM-DD (KST 하루치)")
    args = ap.parse_args()
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))

    now = dt.datetime.now(KST)
    if args.date:
        d = dt.date.fromisoformat(args.date)
        start = dt.datetime.combine(d, dt.time(0, 0), KST)
        end = start + dt.timedelta(days=1)
        issue, market_base, mode = d, d, "manual"
    else:
        end = now.replace(second=0, microsecond=0)
        start = end - dt.timedelta(hours=24)
        issue, market_base, mode = now.date(), now.date() - dt.timedelta(days=1), "auto"

    print(f"[INFO] {issue} ({mode}) 수집 {start:%m-%d %H:%M} ~ {end:%m-%d %H:%M} KST")
    sections = collect_news(cfg, start, end, args.date)
    # 구글 뉴스가 일시적으로 막으면(503 등) 전부 0건이 됨 → 5분 쉬고 최대 2번 다시 수집
    for retry in (1, 2):
        if sum(len(sec["items"]) for sec in sections) > 0:
            break
        print(f"[WARN] 기사 0건(수집 차단 의심) → 5분 후 재수집 {retry}/2", file=sys.stderr)
        time.sleep(300)
        sections = collect_news(cfg, start, end, args.date)
    global SMP_WEEKS_BACK
    try:
        have = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))["series"].get("SMP(육지 가중평균)", {}).get("points", [])
    except Exception:  # noqa: BLE001
        have = []
    SMP_WEEKS_BACK = 52 if len(have) < 60 else 0   # 처음 한 번만 1년치 SMP를 주 단위로 채움
    markets, market_errors = collect_markets(cfg, market_base)
    subscription = collect_subscription(market_base, int(cfg["collector"].get("request_timeout_sec", 20)))
    if mode == "auto":
        update_history([m["label"] for m in cfg.get("markets", [])])

    payload = {
        "title": cfg["brief"]["title"],
        "date": issue.isoformat(),
        "weekday": WEEKDAYS[issue.weekday()],
        "mode": mode,
        "window": {"start": start.isoformat(timespec="minutes"), "end": end.isoformat(timespec="minutes"),
                   "label": f"{fmt_kst(start)} ~ {fmt_kst(min(end, now))} (KST)"},
        "market_date": market_base.isoformat(),
        "markets": markets,
        "market_errors": market_errors,
        "subscription": subscription,
        "sections": sections,
        "total": sum(len(s["items"]) for s in sections),
        "generated_at": now.isoformat(timespec="minutes"),
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / f"{issue}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA_DIR / "site.json").write_text(json.dumps(
        {"request_email": cfg["brief"].get("request_email", ""),
         "feedback_url": cfg["brief"].get("feedback_url", ""),
         "allow_personal_hide": bool(cfg["brief"].get("allow_personal_hide", False))}, ensure_ascii=False) + "\n", encoding="utf-8")
    dates_path = DATA_DIR / "dates.json"
    dates = json.loads(dates_path.read_text(encoding="utf-8")) if dates_path.exists() else []
    dates = sorted(set(dates) | {issue.isoformat()}, reverse=True)
    dates_path.write_text(json.dumps(dates, indent=1), encoding="utf-8")

    write_search_index()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import render_brief
    render_brief.write_page(issue.isoformat())

    for s in sections:
        flag = f"  ⚠ {s['error']}" if s["error"] else ""
        print(f"  {s['name']}: {len(s['items'])}건{flag}")
    for e in market_errors:
        print(f"  [지표] {e}")
    print(f"[DONE] 총 {payload['total']}건 → docs/data/{issue}.json")


if __name__ == "__main__":
    main()
