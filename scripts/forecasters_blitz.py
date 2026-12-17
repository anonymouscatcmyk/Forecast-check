"""One-off: find the names of NIMH duty forecasters in blitz.bg weather articles.

blitz.bg republishes the NIMH forecast most days and often names the duty forecaster
("прогнозата на дежурния синоптик Калин Петров в сайта на НИМХ"). Not every article
is from NIMH, and not every NIMH article names the forecaster, so this script only
writes a table for review; it does not change days.json.

Only articles published from 12:00 Sofia are read: those retell the 24-hour forecast that
NIMH issues at 12:00. Morning articles are left out.

Output: data/forecasters_blitz.csv with one row per name found:
  published     – article time, Sofia (YYYY-MM-DD HH:MM)
  issue         – the day of the NIMH 12:00 issue the article retells (its publication day)
  forecaster    – the name as written
  nimh          – yes if "НИМХ" is mentioned within 250 characters of the name
  sentence      – the sentence with the name
  title, url

Run:  python scripts/forecasters_blitz.py --since 2026-11-05
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect  # noqa: E402  (shared HTTP session, headers and decoding)

LIST_URL = "https://blitz.bg/prognoza-za-vremeto"
OUT = collect.DATA / "forecasters_blitz.csv"
NAME = r"[А-Я][а-яё]+(?:-[А-Я][а-яё]+)?"
FORECASTER_RE = re.compile(
    r"(?i:синоптик(?:ът|а|ът на НИМХ|ът от НИМХ)?|дежурн(?:ия|ият)\s+синоптик|дежурен\s+синоптик)"
    r"\s*[:,–—-]?\s*(?:от\s+НИМХ\s*[,–—-]?\s*)?(" + NAME + r"\s+" + NAME + r")"
)
ARTICLE_RE = re.compile(r'href="(?:https://blitz\.bg)?(/prognoza-za-vremeto/[^"#?]+_news\d+\.html)"')


def get(url: str) -> str:
    return collect.fetch_html("blitz", url, None, attempts=3)


def published(soup: BeautifulSoup) -> dt.datetime | None:
    for attrs in ({"property": "article:published_time"}, {"itemprop": "datePublished"}, {"name": "pubdate"}):
        m = soup.find("meta", attrs=attrs)
        if m and m.get("content"):
            try:
                return dt.datetime.fromisoformat(m["content"].replace("Z", "+00:00")).astimezone(collect.TZ)
            except ValueError:
                pass
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except ValueError:
            continue
        for d in data if isinstance(data, list) else [data]:
            if isinstance(d, dict) and d.get("datePublished"):
                try:
                    return dt.datetime.fromisoformat(d["datePublished"].replace("Z", "+00:00")).astimezone(collect.TZ)
                except ValueError:
                    pass
    return None


def article_text(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside"]):
        tag.decompose()
    body = soup.find("article") or soup.find(itemprop="articleBody") or soup.body or soup
    return re.sub(r"\s+", " ", body.get_text(" ")).strip()


def find_names(text: str) -> list[tuple[str, bool, str]]:
    """(name, NIMH mentioned nearby, sentence) for each forecaster name in the text."""
    out = []
    for m in FORECASTER_RE.finditer(text):
        name = m.group(1)
        near = text[max(0, m.start() - 250): m.end() + 250]
        a = text.rfind(".", 0, m.start()) + 1
        b = text.find(".", m.end())
        sentence = text[a: b + 1 if b >= 0 else len(text)].strip()
        if not any(n == name for n, _, _ in out):
            out.append((name, "НИМХ" in near, sentence))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="oldest article date to read (YYYY-MM-DD)")
    ap.add_argument("--max-pages", type=int, default=20)
    args = ap.parse_args()
    since = dt.date.fromisoformat(args.since)

    urls: list[str] = []
    for page in range(1, args.max_pages + 1):
        html = get(LIST_URL if page == 1 else f"{LIST_URL}?page={page}")
        found = [u for u in ARTICLE_RE.findall(html) if u not in urls]
        urls += found
        # stop once this page reaches articles older than --since (checked on its last article)
        if found:
            last = BeautifulSoup(get("https://blitz.bg" + found[-1]), "html.parser")
            p = published(last)
            print(f"list page {page}: {len(found)} articles, last one {p:%Y-%m-%d %H:%M}" if p else
                  f"list page {page}: {len(found)} articles")
            if p and p.date() < since:
                break
        time.sleep(1)

    rows = []
    for u in urls:
        url = "https://blitz.bg" + u
        try:
            soup = BeautifulSoup(get(url), "html.parser")
        except Exception as e:  # noqa: BLE001
            print(f"skip {url}: {e}")
            continue
        p = published(soup)
        if p is None or p.date() < since:
            continue
        if p.time() < dt.time(12, 0):
            # morning articles retell an earlier forecast, not the 24-hour forecast issued at 12:00
            continue
        title = (soup.find("meta", property="og:title") or {}).get("content") or (soup.title.string if soup.title else "")
        for name, nimh, sentence in find_names(article_text(soup)):
            rows.append([f"{p:%Y-%m-%d %H:%M}", p.date().isoformat(), name, "yes" if nimh else "no",
                         sentence, title.strip(), url])
        time.sleep(1)

    rows.sort()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["published", "issue", "forecaster", "nimh", "sentence", "title", "url"])
        w.writerows(rows)
    print(f"{len(urls)} articles read; {len(rows)} names written to {OUT.relative_to(collect.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
