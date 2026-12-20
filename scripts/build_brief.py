import datetime as dt
import html
import json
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
    m = re.match(r"^(.*)\s+-\s+([^-]+)$", title.strip())
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return title.strip(), ""


def fetch_yahoo_indicator(ind: dict) -> dict | None:
    symbol = ind.get("symbol")
    if not symbol:
        return None
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=5d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        result = data["chart"]["result"][0]
        closes = [c for c in result["indicators"]["quote"][0]["close"] if c is not None]
        if not closes:
            return None
        curr = closes[-1]
        prev = closes[-2] if len(closes) >= 2 else curr
        diff = curr - prev
        pct = (diff / prev * 100) if prev else 0.0
        direction = "up" if diff > 0 else ("down" if diff < 0 else "flat")
        arrow = "▲" if diff > 0 else ("▼" if diff < 0 else "-")
        unit = ind.get("unit", "")
        return {
            "label": ind["label"],
            "value": f"{curr:,.2f}{unit}",
            "change_abs": f"{arrow} {abs(diff):,.2f}",
            "change_pct": f"{pct:+.2f}%",
            "dir": direction,
        }
    except Exception as exc:
        print(f"[WARN] Yahoo indicator failed ({symbol}): {exc}")
        return None


def fetch_rate_fallback_from_rss(ind: dict) -> dict:
    query = ind.get("query") or ind["label"]
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(f'{query} when:7d')}&hl=ko&gl=KR&ceid=KR:ko"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            root = ET.fromstring(resp.read())
        for node in root.findall(".//item")[:8]:
            title = clean_text(node.findtext("title", ""))
            m = re.search(r"([0-9]+\.[0-9]{1,3})\s*%", title)
            if m:
                return {
                    "label": ind["label"],
                    "value": f"{m.group(1)}%",
                    "change_abs": "보도참고",
                    "change_pct": "-",
                    "dir": "flat",
                }
    except Exception as exc:
        print(f"[WARN] Rate fallback failed ({query}): {exc}")
    return {
        "label": ind["label"],
        "value": "-",
        "change_abs": "-",
        "change_pct": "-",
        "dir": "flat",
    }


def fetch_google_rss(keyword: str, limit: int) -> list[dict]:
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(f'{keyword} when:1d')}&hl=ko&gl=KR&ceid=KR:ko"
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
    keywords = [k.strip() for k in cfg.get("keywords", []) if k.strip()]
    boost_words = [w.strip().lower() for w in cfg.get("boost_words", []) if w.strip()]
    exclude_words = [w.strip().lower() for w in cfg.get("exclude_words", []) if w.strip()]
    limit = int(cfg.get("limit_per_keyword", 3))

    # 1. 금융지표 8종
    markets = []
    for ind in cfg.get("market_indicators", []):
        m = fetch_yahoo_indicator(ind)
        if m is None:
            m = fetch_rate_fallback_from_rss(ind)
        markets.append(m)

    # 2. 원래 15개 키워드 그대로 수집 (카테고리 분리 없음)
    raw_items = []
    for kw in keywords:
        raw_items.extend(fetch_google_rss(kw, limit))

    seen = set()
    scored = []
    for item in raw_items:
        t_low = item["title"].lower()
        if any(ex in t_low for ex in exclude_words):
            continue
        norm = normalize_title(item["title"])
        if not norm or norm in seen:
            continue
        seen.add(norm)
        score = sum(1 for bw in boost_words if bw in t_low)
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    items = [item for _, item in scored]

    today = dt.datetime.now(KST).strftime("%Y-%m-%d")
    payload = {
        "date": today,
        "updated_at": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "markets": markets,
        "sections": [{"name": "전체 스크랩", "items": items}],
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

    print(f"[OK] Saved {len(items)} items + {len(markets)} market indicators.")


if __name__ == "__main__":
    main()
