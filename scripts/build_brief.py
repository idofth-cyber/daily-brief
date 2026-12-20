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
HARD_MAX_ITEMS = 5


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
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=1y"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        result = data["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0]["close"]
        pairs = [(t, c) for t, c in zip(timestamps, closes) if c is not None]
        if not pairs:
            return None

        curr_t, curr = pairs[-1]
        prev = pairs[-2][1] if len(pairs) >= 2 else curr
        diff_prev = curr - prev
        dir_prev = "up" if diff_prev > 0 else ("down" if diff_prev < 0 else "flat")
        arrow_prev = "▲" if diff_prev > 0 else ("▼" if diff_prev < 0 else "-")

        target_t = curr_t - (365 * 24 * 3600)
        yoy_t, yoy_val = min(pairs, key=lambda x: abs(x[0] - target_t))
        diff_yoy = curr - yoy_val
        pct_yoy = (diff_yoy / yoy_val * 100) if yoy_val else 0.0
        dir_yoy = "up" if diff_yoy > 0 else ("down" if diff_yoy < 0 else "flat")
        arrow_yoy = "▲" if diff_yoy > 0 else ("▼" if diff_yoy < 0 else "-")
        yoy_date = dt.datetime.fromtimestamp(yoy_t, KST).strftime("%Y-%m-%d")

        unit = ind.get("unit", "")
        return {
            "label": ind["label"],
            "value": f"{curr:,.2f}{unit}",
            "change_abs": f"{arrow_prev} {abs(diff_prev):,.2f}",
            "yoy_text": f"{arrow_yoy} {abs(diff_yoy):,.2f} ({pct_yoy:+.2f}%)",
            "yoy_date": yoy_date,
            "dir": dir_prev,
            "yoy_dir": dir_yoy,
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
                    "yoy_text": "-",
                    "yoy_date": "",
                    "dir": "flat",
                    "yoy_dir": "flat",
                }
    except Exception as exc:
        print(f"[WARN] Rate fallback failed ({query}): {exc}")
    return {
        "label": ind["label"],
        "value": "-",
        "change_abs": "-",
        "yoy_text": "-",
        "yoy_date": "",
        "dir": "flat",
        "yoy_dir": "flat",
    }


def fetch_google_rss(query: str, category: str, fetch_limit: int) -> list[dict]:
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(f'{query} when:1d')}&hl=ko&gl=KR&ceid=KR:ko"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            root = ET.fromstring(resp.read())
    except Exception as exc:
        print(f"[WARN] Google RSS failed ({query}): {exc}")
        return []

    items = []
    for node in root.findall(".//item")[:fetch_limit]:
        raw_title = clean_text(node.findtext("title", ""))
        title, outlet = extract_outlet(raw_title)
        link = (node.findtext("link") or "#").strip()
        if title:
            items.append({
                "source": "GoogleRSS",
                "outlet": outlet,
                "category": category,
                "keyword": query,
                "title": title,
                "link": link,
                "date": (node.findtext("pubDate") or "").strip(),
            })
    return items


def normalize_title(title: str) -> str:
    return re.sub(r"[^0-9a-zA-Z가-힣]", "", title).lower()


def main() -> None:
    cfg = load_config()
    global_cap = min(int(cfg.get("max_items_limit", HARD_MAX_ITEMS)), HARD_MAX_ITEMS)

    markets = []
    for ind in cfg.get("market_indicators", []):
        m = fetch_yahoo_indicator(ind)
        if m is None:
            m = fetch_rate_fallback_from_rss(ind)
        markets.append(m)

    seen = set()
    sections = []
    for cat in cfg.get("categories", []):
        cat_name = cat.get("name", "기타")
        query = (cat.get("query") or cat_name).strip()
        cat_cap = min(int(cat.get("max_items", global_cap)), global_cap, HARD_MAX_ITEMS)
        boost_words = [w.strip().lower() for w in cat.get("boost_words", []) if w.strip()]
        exclude_words = [w.strip().lower() for w in cat.get("exclude_words", []) if w.strip()]

        raw_items = fetch_google_rss(query, cat_name, fetch_limit=cat_cap * 3)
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
        items = [it for _, it in scored[:cat_cap]]
        sections.append({"name": cat_name, "items": items})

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
    print(f"[OK] Saved {total} items across {len(sections)} categories (cap={global_cap}).")


if __name__ == "__main__":
    main()
