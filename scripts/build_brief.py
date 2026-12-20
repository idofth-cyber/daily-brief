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
    cfg_path = ROOT / "config" / "queries.json"
    with cfg_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(text).strip()


def fetch_naver_news(keyword: str, limit: int) -> list[dict]:
    client_id = os.getenv("NAVER_CLIENT_ID", "").strip()
    client_secret = os.getenv("NAVER_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return []

    query = urllib.parse.quote(keyword)
    url = f"https://openapi.naver.com/v1/search/news.json?query={query}&display={limit}&sort=date"
    req = urllib.request.Request(
        url,
        headers={
            "X-Naver-Client-Id": client_id,
            "X-Naver-Client-Secret": client_secret,
        },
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
        pub_date = row.get("pubDate", "")
        if title:
            items.append({
                "source": "Naver",
                "keyword": keyword,
                "title": title,
                "link": link,
                "date": pub_date,
            })
    return items


def fetch_google_rss(keyword: str, limit: int) -> list[dict]:
    query = urllib.parse.quote(f"{keyword} when:1d")
    url = f"https://news.google.com/rss/search?q={query}&hl=ko&gl=KR&ceid=KR:ko"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes)
    except Exception as exc:
        print(f"[WARN] Google RSS failed ({keyword}): {exc}")
        return []

    items = []
    for node in root.findall(".//item")[:limit]:
        title = clean_text(node.findtext("title", ""))
        link = (node.findtext("link") or "#").strip()
        pub_date = (node.findtext("pubDate") or "").strip()
        if title:
            items.append({
                "source": "GoogleRSS",
                "keyword": keyword,
                "title": title,
                "link": link,
                "date": pub_date,
            })
    return items


def normalize_title(title: str) -> str:
    # 언론사 꼬리표/특수문자 제거 후 중복 비교
    base = re.sub(r"\s*[-–|]\s*[^-–|]+$", "", title)
    return re.sub(r"[^0-9a-zA-Z가-힣]", "", base).lower()


def main() -> None:
    cfg = load_config()
    keywords = [k.strip() for k in cfg.get("keywords", []) if k.strip()]
    boost_words = [w.strip().lower() for w in cfg.get("boost_words", []) if w.strip()]
    exclude_words = [w.strip().lower() for w in cfg.get("exclude_words", []) if w.strip()]
    limit = int(cfg.get("limit_per_keyword", 3))

    raw_items = []
    for kw in keywords:
        raw_items.extend(fetch_naver_news(kw, limit))
        raw_items.extend(fetch_google_rss(kw, limit))

    seen = set()
    scored = []
    for item in raw_items:
        title_low = item["title"].lower()
        if any(ex in title_low for ex in exclude_words):
            continue

        norm = normalize_title(item["title"])
        if not norm or norm in seen:
            continue
        seen.add(norm)

        score = sum(1 for bw in boost_words if bw in title_low)
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    final_items = [item for _, item in scored]

    today = dt.datetime.now(KST).strftime("%Y-%m-%d")
    data_dir = ROOT / "docs" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    today_path = data_dir / f"{today}.json"
    today_path.write_text(json.dumps(final_items, ensure_ascii=False, indent=2), encoding="utf-8")

    dates_path = data_dir / "dates.json"
    if dates_path.exists():
        dates = json.loads(dates_path.read_text(encoding="utf-8"))
    else:
        dates = []

    if today not in dates:
        dates.append(today)
    dates = sorted(set(dates), reverse=True)  # 항상 최신 날짜가 0번
    dates_path.write_text(json.dumps(dates, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[OK] Saved {len(final_items)} items to {today_path}")


if __name__ == "__main__":
    main()
