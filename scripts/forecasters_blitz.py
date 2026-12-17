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

With --maps, each such article that mentions НИМХ is also saved for reading the forecast
map later: archive/blitz/<issue day>/<article id>/article.txt plus the article's own images
(the NIMH forecast map is usually one of them), and data/blitz_articles.csv lists every
saved article, with or without a forecaster name.

The work can be split into date ranges (--since/--until); each run adds its rows to the
tables and replaces only the rows of its own range.

Run:  python scripts/forecasters_blitz.py --since 2026-12-01 --until 2026-12-31
      python scripts/forecasters_blitz.py --since 2026-01-01 --until 2026-11-04 --maps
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
ARTICLES = collect.DATA / "blitz_articles.csv"
SAVED = collect.ARCHIVE / "blitz"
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


def article_images(soup: BeautifulSoup) -> list[str]:
    """Full-size images inside the article body (the lead photo, 1200x675, is left out)."""
    body = soup.find("article") or soup.find(itemprop="articleBody") or soup
    out = []
    for img in body.find_all("img"):
        src = img.get("data-src") or img.get("src") or ""
        if "static.blitz.bg/media/" in src and "1200x675" not in src and src not in out:
            out.append(src if src.startswith("http") else "https:" + src)
    return out


def save_article(issue: dt.date, url: str, text: str, images: list[str]) -> int:
    news_id = re.search(r"_news(\d+)\.html", url).group(1)
    folder = SAVED / issue.isoformat() / news_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "article.txt").write_text(url + "\n\n" + text + "\n", encoding="utf-8")
    n = 0
    for i, src in enumerate(images, 1):
        try:
            r = collect.get_session().get(src, headers={"Referer": url}, timeout=60)
        except Exception as e:  # noqa: BLE001
            print(f"image {src}: {e}")
            continue
        if r.status_code == 200 and r.content:
            ext = src.rsplit(".", 1)[-1].split("?")[0][:5] or "img"
            (folder / f"image{i}.{ext}").write_bytes(r.content)
            n += 1
    return n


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


def write_merged(path: Path, head: list[str], new: list[list], since: dt.date, until: dt.date) -> None:
    """Keep rows from other date ranges, replace this range's rows with the new ones."""
    old = []
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            old = [r for r in list(csv.reader(f))[1:] if r and not (since.isoformat() <= r[0][:10] <= until.isoformat())]
    rows = sorted(old + [[str(x) for x in r] for r in new])
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="oldest article date to read (YYYY-MM-DD)")
    ap.add_argument("--until", help="newest article date to read (YYYY-MM-DD); default: today")
    ap.add_argument("--max-pages", type=int, default=80)
    ap.add_argument("--maps", action="store_true", help="also save NIMH articles with their images")
    args = ap.parse_args()
    since = dt.date.fromisoformat(args.since)
    until = dt.date.fromisoformat(args.until) if args.until else dt.datetime.now(collect.TZ).date()
    print(f"reading articles published {since} to {until}")

    urls: list[str] = []
    for page in range(1, args.max_pages + 1):
        html = get(LIST_URL if page == 1 else f"{LIST_URL}?page={page}")
        found = [u for u in ARTICLE_RE.findall(html) if u not in urls]
        urls += found
        if not found:
            print(f"list page {page}: no new articles, stopping")
            break
        # stop once this page reaches articles older than --since (checked on its last article)
        if found:
            last = BeautifulSoup(get("https://blitz.bg" + found[-1]), "html.parser")
            p = published(last)
            print(f"list page {page}: {len(found)} articles, last one {p:%Y-%m-%d %H:%M}" if p else
                  f"list page {page}: {len(found)} articles")
            if p and p.date() < since:
                break
        time.sleep(1)

    rows, saved = [], []
    for k, u in enumerate(urls, 1):
        url = "https://blitz.bg" + u
        try:
            soup = BeautifulSoup(get(url), "html.parser")
        except Exception as e:  # noqa: BLE001
            print(f"skip {url}: {e}")
            continue
        p = published(soup)
        print(f"[{k}/{len(urls)}] {p:%Y-%m-%d %H:%M} {u[21:80]}" if p else f"[{k}/{len(urls)}] no date {u[21:80]}")
        if p is None or p.date() < since or p.date() > until:
            continue
        if p.time() < dt.time(12, 0):
            # morning articles retell an earlier forecast, not the 24-hour forecast issued at 12:00
            continue
        title = (soup.find("meta", property="og:title") or {}).get("content") or (soup.title.string if soup.title else "")
        imgs = article_images(soup)
        text = article_text(soup)
        if args.maps and "НИМХ" in text:
            n = save_article(p.date(), url, text, imgs)
            saved.append([f"{p:%Y-%m-%d %H:%M}", p.date().isoformat(), n, title.strip(), url])
        for name, nimh, sentence in find_names(text):
            rows.append([f"{p:%Y-%m-%d %H:%M}", p.date().isoformat(), name, "yes" if nimh else "no",
                         sentence, title.strip(), url])
        time.sleep(1)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_merged(OUT, ["published", "issue", "forecaster", "nimh", "sentence", "title", "url"], rows, since, until)
    if args.maps:
        write_merged(ARTICLES, ["published", "issue", "images", "title", "url"], saved, since, until)
        print(f"{len(saved)} NIMH articles saved under {SAVED.relative_to(collect.ROOT)}")
    print(f"{len(urls)} articles read; {len(rows)} names written to {OUT.relative_to(collect.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
