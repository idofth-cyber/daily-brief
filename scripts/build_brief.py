import datetime as dt
import html
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config" / "queries.json"


def load_config() -> dict:
    with CONFIG_FILE.open("r", encoding="utf-8") as f:
        return json.load(f)


def clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(text).strip()


def extract_outlet(title: str, pattern: str) -> tuple[str, str]:
    m = re.match(pattern, title.strip())
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return title.strip(), ""


def direction_of(diff: float, dirs: dict) -> str:
    if diff > 0:
        return dirs["up"]
    if diff < 0:
        return dirs["down"]
    return dirs["flat"]


def arrow_of(diff: float, arrows: dict) -> str:
    if diff > 0:
        return arrows["up"]
    if diff < 0:
        return arrows["down"]
    return arrows["flat"]


def fetch_yahoo_indicator(ind: dict, col: dict) -> dict | None:
    symbol = ind.get("symbol")
    if not symbol:
        return None
    params = urllib.parse.urlencode({
        "interval": col["chart_interval"],
        "range": col["chart_range"],
    })
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": col["user_agent"]})
    try:
        with urllib.request.urlopen(req, timeout=col["request_timeout_sec"]) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        result = data["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0]["close"]
        pairs = [(t, c) for t, c in zip(timestamps, closes) if c is not None]
        if not pairs:
            return None

        tz = ZoneInfo(col.get("timezone", "Asia/Seoul"))
        dirs = col["directions"]
        arrows = col["arrows"]

        curr_t, curr = pairs[-1]
        prev = pairs[-2][1] if len(pairs) >= 2 else curr
        diff_prev = curr - prev

        target_t = curr_t - (col["yoy_days"] * 24 * 3600)
        yoy_t, yoy_val = min(pairs, key=lambda x: abs(x[0] - target_t))
        diff_yoy = curr - yoy_val
        pct_yoy = (diff_yoy / yoy_val * 100) if yoy_val else 0.0

        unit = ind.get("unit", "")
        return {
            "label": ind["label"],
            "value": f"{curr:,.2f}{unit}",
            "change_abs": f"{arrow_of(diff_prev, arrows)} {abs(diff_prev):,.2f}",
            "yoy_text": f"{arrow_of(diff_yoy, arrows)} {abs(diff_yoy):,.2f} ({pct_yoy:+.2f}%)",
            "yoy_date": dt.datetime.fromtimestamp(yoy_t, tz).strftime(col["date_format"]),
            "dir": direction_of(diff_prev, dirs),
            "yoy_dir": direction_of(diff_yoy, dirs),
        }
    except Exception as exc:
        print(f"[WARN] Yahoo indicator failed ({symbol}): {exc}")
        return None


def fetch_rate_fallback_from_rss(ind: dict, col: dict) -> dict:
    query = ind.get("query") or ind["label"]
    q = urllib.parse.quote(f"{query} {col['rate_window']}")
    url = f"https://news.google.com/rss/search?q={q}&{col['rss_locale']}"
    req = urllib.request.Request(url, headers={"User-Agent": col["user_agent"]})
    missing = col["missing_value"]
    flat_dir = col["directions"]["flat"]
    try:
        with urllib.request.urlopen(req, timeout=col["request_timeout_sec"]) as resp:
            root = ET.fromstring(resp.read())
        for node in root.findall(".//item")[: col["rate_scan_limit"]]:
            title = clean_text(node.findtext("title", ""))
            m = re.search(col["rate_regex"], title)
            if m:
                return {
                    "label": ind["label"],
                    "value": f"{m.group(1)}%",
                    "change_abs": col["fallback_change_label"],
                    "yoy_text": missing,
                    "yoy_date": "",
                    "dir": flat_dir,
                    "yoy_dir": flat_dir,
                }
    except Exception as exc:
        print(f"[WARN] Rate fallback failed ({query}): {exc}")
    return {
        "label": ind["label"],
        "value": missing,
        "change_abs": missing,
        "yoy_text": missing,
        "yoy_date": "",
        "dir": flat_dir,
        "yoy_dir": flat_dir,
    }


def fetch_google_rss(query: str, category: str, fetch_limit: int, col: dict) -> list[dict]:
    q = urllib.parse.quote(f"{query} {col['rss_window']}")
    url = f"https://news.google.com/rss/search?q={q}&{col['rss_locale']}"
    req = urllib.request.Request(url, headers={"User-Agent": col["user_agent"]})
    try:
        with urllib.request.urlopen(req, timeout=col["request_timeout_sec"]) as resp:
            root = ET.fromstring(resp.read())
    except Exception as exc:
        print(f"[WARN] Google RSS failed ({query}): {exc}")
        return []

    items = []
    for node in root.findall(".//item")[:fetch_limit]:
        raw_title = clean_text(node.findtext("title", ""))
        title, outlet = extract_outlet(raw_title, col["outlet_split_regex"])
        link = (node.findtext("link") or col["fallback_link"]).strip()
        if title:
            items.append({
                "source": col["source_label"],
                "outlet": outlet,
                "category": category,
                "keyword": query,
                "title": title,
                "link": link,
                "date": (node.findtext("pubDate") or "").strip(),
            })
    return items


def main() -> None:
    cfg = load_config()
    repo = cfg["repo"]
    col = dict(cfg["collector"])
    col["timezone"] = repo["timezone"]
    col["date_format"] = repo["date_format"]

    default_max = int(col["default_max_items"])
    multiplier = int(col["fetch_multiplier"])
    strip_re = re.compile(col["title_strip_regex"])

    markets = [
        fetch_yahoo_indicator(ind, col) or fetch_rate_fallback_from_rss(ind, col)
        for ind in cfg.get("market_indicators", [])
    ]

    seen = set()
    sections = []
    for cat in cfg.get("categories", []):
        cat_name = cat["name"]
        query = (cat.get("query") or cat_name).strip()
        cat_max = int(cat["max_items"]) if "max_items" in cat and cat["max_items"] is not None else default_max
        boost_words = [w.strip().lower() for w in cat.get("boost_words", []) if w.strip()]
        exclude_words = [w.strip().lower() for w in cat.get("exclude_words", []) if w.strip()]

        raw_items = fetch_google_rss(query, cat_name, cat_max * multiplier, col)
        scored = []
        for item in raw_items:
            t_low = item["title"].lower()
            if any(ex in t_low for ex in exclude_words):
                continue
            norm = strip_re.sub("", item["title"]).lower()
            if not norm or norm in seen:
                continue
            seen.add(norm)
            score = sum(1 for bw in boost_words if bw in t_low)
            scored.append((score, item))

        scored.sort(key=lambda x: x[0], reverse=True)
        sections.append({"name": cat_name, "items": [it for _, it in scored[:cat_max]]})

    tz = ZoneInfo(repo["timezone"])
    now = dt.datetime.now(tz)
    today = now.strftime(repo["date_format"])

    payload = {
        "date": today,
        "updated_at": now.strftime(repo["updated_at_format"]),
        "markets": markets,
        "sections": sections,
    }

    data_dir = ROOT / repo["data_dir"]
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / f"{today}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    dates_path = data_dir / repo["dates_file"]
    dates = json.loads(dates_path.read_text(encoding="utf-8")) if dates_path.exists() else []
    if today not in dates:
        dates.append(today)
    dates = sorted(set(dates), reverse=True)
    dates_path.write_text(json.dumps(dates, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
