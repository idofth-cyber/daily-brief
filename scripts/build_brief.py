import datetime as dt
import html
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
ROOT = Path(__file__).resolve().parent.parent


def load_config() -> dict:
    with (ROOT / "config" / "queries.json").open("r", encoding="utf-8") as f:
        return json.load(f)


def clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(text).strip()


def extract_outlet(title: str) -> tuple[str, str]:
    """Google RSS 제목 끝의 ' - 언론사' 형태를 분리합니다."""
    m = re.match(r"^(.*)\s+-\s+([^-]+)$", title.strip())
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return title.strip(), ""


def fetch_market_indicator(ind: dict) -> dict:
    symbol = urllib.parse.quote(ind["symbol"])
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=5d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        result = data["chart"]["result"][0]
        closes = [c for c in result["indicators"]["quote"][0]["close"] if c is not None]
        if len(closes) >= 2:
            prev, curr = closes[-2], closes[-1]
        elif closes:
            prev = curr = closes[-1]
        else:
            return {"label": ind["label"], "value": "-", "change": "-", "dir": "flat"}

        mult = float(ind.get("multiplier", 1))
        curr_v = curr * mult
        prev_v = prev * mult
        diff = curr_v - prev_v
        pct = (diff / prev_v * 100) if prev_v else 0.0
        direction = "up" if diff > 0 else ("down" if diff < 0 else "flat")
        unit = ind.get("unit", "")
        return {
            "label": ind["label"],
            "value": f"{curr_v:,.2f}{unit}",
            "change": f"{diff:+,.2f} ({pct:+.2f}%)",
            "dir": direction,
        }
    except Exception as exc:
        print(f"[WARN] Market fetch failed ({ind['symbol']}): {exc}")
        return {"label": ind["label"], "value": "-", "change": "-", "dir": "flat"}


def fetch_naver_news(keyword: str, category: str, limit: int) -> list[dict]:
    cid = os.getenv("NAVER_CLIENT_ID", "").strip()
    csec = os.getenv("NAVER_CLIENT_SECRET", "").strip()
    if not cid or not csec:
        return []

    q = urllib.parse.quote(keyword)
    url = f"https://openapi.naver.com/v1/search/news.json?query={q}&display={limit}&sort=date"
    req = urllib.request.Request(
        url, headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": csec}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[WARN] Naver API failed ({keyword}): {exc}")
        return []

    items = []
    for row in data.get("items", []):
        title = clean_text(row.get("title", ""))
        link = row.get("originallink") or row.get("link") or "#"
        if title:
            items.append({
                "source": "Naver",
                "outlet": "",
                "category": category,
                "keyword": keyword,
                "title": title,
                "link": link,
                "date": row.get("pubDate", ""),
            })
    return items


def fetch_google_rss(keyword: str, category: str, limit: int) -> list[dict]:
    q = urllib.parse.quote(f"{keyword} when:1d")
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            root = ET.fromstring(resp.read())
    except Exception as exc:
        print(f"[WARN] Google RSS failed ({keyword}): {exc}")
        return []

    items = []
    for node in root.findall(".//item")[:limit]:
        raw_title = clean_text(node.findtext("title", ""))
        title, outlet = extract_outlet(raw_title)
        link = (node.findtext("link") or "#").strip()
        if title:
            items.append({
                "source": "GoogleRSS",
                "outlet": outlet,
                "category": category,
                "keyword": keyword,
                "title": title,
                "link": link,
                "date": (node.findtext("pubDate") or "").strip(),
            })
    return items


def normalize_title(title: str) -> str:
    return re.sub(r"[^0-9a-zA-Z가-힣]", "", title).lower()


def main() -> None:
    cfg = load_config()
    boost_words = [w.strip().lower() for w in cfg.get("boost_words", []) if w.strip()]
    exclude_words = [w.strip().lower() for w in cfg.get("exclude_words", []) if w.strip()]
    whitelist = [w.strip().lower() for w in cfg.get("whitelist_outlets", []) if w.strip()]
    limit = int(cfg.get("limit_per_keyword", 3))

    # 1. 금융 지표 수집
    markets = [fetch_market_indicator(ind) for ind in cfg.get("market_indicators", [])]

    # 2. 카테고리별 뉴스 수집
    seen = set()
    sections = []
    for cat in cfg.get("categories", []):
        cat_name = cat.get("name", "기타")
        raw_items = []
        for kw in cat.get("keywords", []):
            raw_items.extend(fetch_naver_news(kw, cat_name, limit))
            raw_items.extend(fetch_google_rss(kw, cat_name, limit))

        scored = []
        for item in raw_items:
            t_low = item["title"].lower()
            if any(ex in t_low for ex in exclude_words):
                continue
            if whitelist and item["outlet"]:
                if not any(w in item["outlet"].lower() for w in whitelist):
                    continue
            norm = normalize_title(item["title"])
            if not norm or norm in seen:
                continue
            seen.add(norm)
            score = sum(1 for bw in boost_words if bw in t_low)
            scored.append((score, item))

        scored.sort(key=lambda x: x[0], reverse=True)
        sections.append({"name": cat_name, "items": [it for _, it in scored]})

    today = dt.datetime.now(KST).strftime("%Y-%m-%d")
    payload = {
        "date": today,
        "updated_at": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "markets": markets,
        "sections": sections,
    }

    data_dir = ROOT / "docs" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / f"{today}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    dates_path = data_dir / "dates.json"
    dates = json.loads(dates_path.read_text(encoding="utf-8")) if dates_path.exists() else []
    if today not in dates:
        dates.append(today)
    dates = sorted(set(dates), reverse=True)
    dates_path.write_text(json.dumps(dates, ensure_ascii=False, indent=2), encoding="utf-8")

    total = sum(len(s["items"]) for s in sections)
    print(f"[OK] Saved {total} items across {len(sections)} sections + {len(markets)} market indicators.")


if __name__ == "__main__":
    main()
