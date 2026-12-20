"""Daily collector of NIMH next-day temperature forecasts and observations.

GitHub Actions schedule (UTC) – see .github/workflows/daily.yml:

* 21:30 / 22:30  – 24 h extremes (monthly page), after the last synoptic report of the day (21 UTC)
* 06:30 / 07:30  – night minimum (06 UTC term)
* 11:00 / 12:00 UTC – forecasts (13:00 / 14:00 Sofia; only captures from 12:00 Sofia count)
* 15:30          – preliminary maximum (15 UTC)
* 18:30 / 19:30  – confirmed maximum (18 UTC term)

Term values are stored per station as:
  o06_18[station] = {"tmin06": …, "tmax15": …, "tmax18": …}

Every observations run also tries to fill missing term values for the last
few days. A one-shot full backfill is available with
--backfill-terms-from YYYY-MM-DD.

Everything is idempotent.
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
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ARCHIVE = ROOT / "archive"
TZ = ZoneInfo("Europe/Sofia")

URLS = {
    "gradove": "https://meteo.bg/bg/forecast/gradove",
    "planini": "https://meteo.bg/bg/forecast/planini",
    "moreto": "https://meteo.bg/bg/forecast/moreto",
}
MAP_URL = "https://info.meteo.bg/i/meteo/png/0/PrognozaBG_{n}.png"
# Main forecast text page ("Времето в България - 3 дена"); it names the forecaster who issued it.
TEXT_URL = "https://meteo.bg/bg/forecast/dnesUtre"
LEADS = (1,)
STRINGMETEO_URL = "https://www.stringmeteo.com/synop/maxmin_month.php?month={m}&year={y}"
STDAY_URL = "https://www.stringmeteo.com/synop/bg_stday.php?year={y}&month={m}&day={d}&city={code}&int=1"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "bg-BG,bg;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}

STATIONS = {
    "vidin":     {"src": ("gradove", "Видин"),      "obs": "Видин",      "code": "15502"},
    "pleven":    {"src": ("gradove", "Плевен"),     "obs": "Плевен",     "code": "15528"},
    "ruse":      {"src": ("gradove", "Русе"),       "obs": "Русе",       "code": "15535"},
    "silistra":  {"src": ("gradove", "Силистра"),   "obs": "Силистра",   "code": "15550"},
    "vtarnovo":  {"src": ("gradove", "В. Търново"), "obs": "В. Търново", "code": "15530"},
    "varna":     {"src": ("gradove", "Варна"),      "obs": "Варна",      "code": "15552"},
    "sofia":     {"src": ("gradove", "София"),      "obs": "София",      "code": "15614"},
    "burgas":    {"src": ("gradove", "Бургас"),     "obs": "Бургас",     "code": "15655"},
    "plovdiv":   {"src": ("gradove", "Пловдив"),    "obs": "Пловдив",    "code": "15626"},
    "sandanski": {"src": ("gradove", "Сандански"),  "obs": "Сандански",  "code": "15712"},
    "kardzhali": {"src": ("gradove", "Кърджали"),   "obs": "Кърджали",   "code": "15730"},
    "vratsa":    {"src": ("gradove", "Враца"),      "obs": "Враца",      "code": "15505"},
    # Montana is not in Stringmeteo's monthly max/min table; its values come from the station's day page.
    "montana":   {"src": ("gradove", "Монтана"),    "obs": "Монтана",    "code": "15507", "day_page": True},
    "sliven":    {"src": ("gradove", "Сливен"),     "obs": "Сливен",     "code": "15640"},
    "botev":     {"src": ("planini", "вр. Ботев"),  "obs": "вр. Ботев",  "code": "15627"},
    "murgash":   {"src": ("planini", "вр. Мургаш"), "obs": "вр. Мургаш", "code": "15600"},
    "cherni":    {"src": ("planini", "Черни връх"), "obs": "Черни вр.",  "code": "15613"},
    "musala":    {"src": ("planini", "вр. Мусала"), "obs": "вр. Мусала", "code": "15615"},
    "rozhen":    {"src": ("planini", "Рожен"),      "obs": "Рожен",      "code": "15726"},
    "shabla":    {"src": ("moreto",  "н. Шабла"),   "obs": "н. Шабла",   "code": "15561"},
    "kaliakra":  {"src": ("moreto",  "н. Калиакра"),"obs": "н. Калиакра","code": "15562"},
    "ahtopol":   {"src": ("moreto",  "Ахтопол"),    "obs": "Ахтопол",    "code": "15661"},
}

# Forecasts read from NIMH's maps "Прогноза за …" (evening video bulletins; 7 Nov from the map stamped 06.11), for
# stations added later and for days before the towns table is in the archive: (valid, issued) -> values.
EXTRA_FORECASTS = {
    ("2026-11-06", "2026-11-05"): {"montana": [3, 13]},
    ("2026-11-07", "2026-11-06"): {"montana": [2, 9]},
    ("2026-11-08", "2026-11-07"): {"montana": [1, 10]},
    ("2026-11-09", "2026-11-08"): {"montana": [3, 7]},
    ("2026-11-10", "2026-11-09"): {"montana": [1, 7]},
    ("2026-11-11", "2026-11-10"): {"montana": [5, 12]},
    ("2026-11-12", "2026-11-11"): {"montana": [7, 17]},
    ("2026-11-13", "2026-11-12"): {"montana": [15, 25]},
}

# Towns without a NIMH synoptic station on Stringmeteo, checked against unofficial automatic stations
# from Stringmeteo's archive of automatic stations (user, 18 Dec 2026). The page marks them with * and
# leaves them out of the totals unless the reader includes them. Observations: the minimum and maximum
# of the day's synoptic summary, only when at least 7 of the 8 observation times (00-21 UTC) have data
# and the maximum is above the minimum. Yambol is not in the meteo.bg table; its forecast is read from the
# archived map (archive/maps/*_PrognozaBG_1.png) outside this script.
# Шумен is excluded (user, 19 Dec 2026): its only automatic station, Висока поляна (visokapol), is 25 km NNW
# and 273 m above the NIMH station.
AWS = {
    "yambol":      {"src": ("gradove", "Ямбол"),       "st": "yambol"},
    "blagoevgrad": {"src": ("gradove", "Благоевград"), "st": "blagoevgrad1"},
}
AWS_URL = ("https://www.stringmeteo.com/stations/aut_stats_terms.php"
           "?gen=t&year={y}&month={m:02d}&day={d:02d}&int=1&m=s&st={st}")
AWS_MIN_TERMS = 7

MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
RECENT_DAYS_CATCHUP = 3
# Day pages of the stations missing from the monthly table (Монтана) are fetched for the last
# DAY_PAGE_DAYS days only. Older days without a value (Монтана had no data before Nov 2026) were
# otherwise fetched again on every run: 350+ page loads, ~6 minutes per run (20 Dec 2026).
DAY_PAGE_DAYS = 10


# ---------------------------------------------------------------- download

_SESSION: requests.Session | None = None


def get_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        _SESSION = requests.Session()
        _SESSION.headers.update(HEADERS)
    return _SESSION


def decode(raw: bytes, header_charset: str | None) -> str:
    candidates = []
    if header_charset and header_charset.lower() != "iso-8859-1":
        candidates.append(header_charset)
    m = re.search(rb"charset\s*=\s*[\"']?([A-Za-z0-9_-]+)", raw[:4000])
    if m:
        candidates.append(m.group(1).decode("ascii"))
    candidates += ["utf-8", "windows-1251"]
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def solve_superjs(session: requests.Session, challenge_html: str, original_url: str) -> bool:
    if "SuperJS" not in challenge_html and "__SUPERJS_TARGET__" not in challenge_html:
        return True
    m = re.search(r'__SUPERJS_TARGET__\s*=\s*"([^"]+)"', challenge_html)
    if not m:
        return False
    target = m.group(1).replace("\\/", "/")
    calc_ok = sum(range(1, 5001)) == 12502500
    payload = {
        "url": target,
        "calc_ok": calc_ok,
        "plugins_len": 5,
        "canvas_ok": True,
        "mouse_moved": True,
    }
    r = session.post(
        "https://www.stringmeteo.com/__superjs/signal",
        json=payload,
        headers={
            "Content-Type": "application/json",
            "Origin": "https://www.stringmeteo.com",
            "Referer": original_url,
        },
        timeout=30,
    )
    if r.status_code != 200:
        return False
    try:
        data = r.json()
    except Exception:
        return False
    return bool(data.get("ok") and data.get("allowed"))


def fetch_html(name: str, url: str, offline: Path | None, attempts: int | None = None) -> str:
    if offline:
        return decode((offline / f"{name}.html").read_bytes(), None)

    session = get_session()
    if attempts is None:
        attempts = 3 if "meteo.bg" in url else 1
    for attempt in range(1, attempts + 1):
        try:
            r = session.get(url, timeout=60, allow_redirects=True)
        except requests.RequestException as e:
            if attempt == attempts:
                raise
            print(f"{name}: attempt {attempt} failed ({type(e).__name__}), retrying in 60 s")
            time.sleep(60)
            continue
        if r.status_code == 200 or attempt == attempts:
            break
        print(f"{name}: attempt {attempt} got HTTP {r.status_code}, retrying in 60 s")
        time.sleep(60)
    html = decode(r.content, None)

    if "stringmeteo.com" in url and ("SuperJS" in html or len(r.content) < 2000):
        if not solve_superjs(session, html, r.url):
            raise RuntimeError(
                "Stringmeteo SuperJS challenge could not be solved. "
                f"Got {len(r.content)} bytes from {r.url}"
            )
        r = session.get(url, timeout=60)
        html = decode(r.content, None)

    print(f"{name}: HTTP {r.status_code}, {len(r.content)} bytes, {r.headers.get('Content-Type')}")
    return html


_NAME = r"[А-Я][а-яё]+(?:-[А-Я][а-яё]+)?"
_FORECASTER_RES = [
    # "Синоптик: Иван Иванов", "Дежурен синоптик – Иван Иванов", "синоптик Иван Иванов"
    re.compile(r"(?i:дежурен\s+)?(?i:синоптик)\s*[:\-–—]?\s*(" + _NAME + r"(?:\s+" + _NAME + r"){1,2})"),
    # "Прогнозата е изготвена от Иван Иванов"
    re.compile(r"(?i:изготвил[аи]?|изготвена\s+от|автор)\s*[:\-–—]?\s*(" + _NAME + r"(?:\s+" + _NAME + r"){1,2})"),
]


def parse_forecast_text(html: str) -> tuple[str, str | None]:
    """Plain text of the main forecast page and the forecaster's name (None if not found).

    Menu tooltips and links are left out, so only the page's own text is searched."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()
    main = (soup.find(id="content") or soup.find("main") or soup.find(class_=re.compile(r"\bcontent\b"))
            or soup.body or soup)
    for ul in main.find_all("ul", class_=re.compile(r"menu")):
        ul.decompose()
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in main.get_text("\n").splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    for rx in _FORECASTER_RES:
        m = rx.search(text)
        if m:
            return text, m.group(1).strip()
    return text, None


def capture_forecast_text(today: dt.date, offline: Path | None) -> str | None:
    """Save the main forecast text page (raw HTML and plain text) and return the forecaster's name.

    Never raises: the temperature forecast capture must not depend on this page."""
    try:
        if offline and not (offline / "tekst.html").exists():
            return None
        html = fetch_html("tekst", TEXT_URL, offline)
        text, who = parse_forecast_text(html)
    except Exception as e:  # noqa: BLE001
        print(f"forecast text page: not saved ({type(e).__name__}: {e})")
        return None
    if not offline:
        raw = ARCHIVE / "raw" / today.isoformat()
        raw.mkdir(parents=True, exist_ok=True)
        (raw / "tekst.html").write_text(html, encoding="utf-8")
        txt = ARCHIVE / "text"
        txt.mkdir(parents=True, exist_ok=True)
        (txt / f"{today.isoformat()}.txt").write_text(text + "\n", encoding="utf-8")
    print(f"forecast text page: {len(text)} characters; forecaster: {who or 'not found'}")
    return who


def fetch_map(n: int) -> bytes | None:
    h = dict(HEADERS, Referer="https://meteo.bg/bg/forecast/dnesUtre")
    try:
        r = get_session().get(MAP_URL.format(n=n), headers=h, timeout=60)
    except requests.RequestException as e:
        print(f"map {n}: {e}")
        return None
    if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
        print(f"map {n}: HTTP {r.status_code}, not saved")
        return None
    return r.content


# ---------------------------------------------------------------- parsing

DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
PAIR_RE = re.compile(r"^\s*(-?\d+)\s*/\s*(-?\d+)\s*$")
TEMP_PAIR_RE = re.compile(
    r"(-?\d+(?:[.,]\d+)?)\s*[º°]\s*C?\s+(-?\d+(?:[.,]\d+)?)\s*[º°]\s*C?",
    re.IGNORECASE,
)
# Plausibility limits for a thermometer reading at a Bulgarian station (°C).
T_MIN_OK, T_MAX_OK = -60.0, 60.0


def plausible(v: float | None) -> bool:
    return v is not None and T_MIN_OK <= v <= T_MAX_OK


def cell_texts(tr) -> list[str]:
    return [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["td", "th"])]


def parse_forecast_table(html: str) -> dict[str, dict[str, tuple[int, int]]]:
    soup = BeautifulSoup(html, "html.parser")
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        dates = [f"{y}-{m}-{d}" for d, m, y in DATE_RE.findall(" ".join(cell_texts(rows[0])))]
        if len(dates) < 2:
            continue
        out: dict[str, dict[str, tuple[int, int]]] = {d: {} for d in dates}
        for tr in rows[1:]:
            cells = cell_texts(tr)
            if len(cells) < 2 or not cells[0]:
                continue
            name = cells[0].rstrip("*").strip()
            pairs = [PAIR_RE.match(c) for c in cells[1:]]
            pairs = [(int(p.group(1)), int(p.group(2))) for p in pairs if p]
            for date, pair in zip(dates, pairs):
                out[date][name] = pair
        return out
    raise ValueError("no forecast table with dates found")


def num(s: str) -> float | None:
    s = s.strip().replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


TAG_RE = re.compile(r"<[^>]+>")
CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)(?=<t[dh]\b|</tr|$)", re.S | re.I)


def clean(fragment: str) -> str:
    text = TAG_RE.sub(" ", fragment).replace("&nbsp;", " ").replace("&minus;", "-")
    return " ".join(text.split())


def parse_stringmeteo(html: str) -> dict[str, dict[int, list[float | None]]]:
    out: dict[str, dict[int, list[float | None]]] = {}
    station = None
    for chunk in re.split(r"<tr\b", html, flags=re.I)[1:]:
        texts = [clean(c) for c in CELL_RE.findall(chunk)]
        labels = [i for i, t in enumerate(texts) if t.startswith(("Макс", "Мин"))]
        if not labels:
            continue
        i0 = labels[0]
        if i0 >= 1 and texts[i0 - 1] and not re.fullmatch(r"\[?\d+\]?\.?", texts[i0 - 1]):
            station = texts[i0 - 1]
        if station is None:
            continue
        k = 1 if texts[i0].startswith("Макс") else 0
        days = out.setdefault(station, {})
        block1 = texts[i0 + 1:i0 + 16]
        block2 = texts[labels[1] + 1:labels[2]] if len(labels) >= 3 else []
        for day, t in list(enumerate(block1, 1)) + list(enumerate(block2, 16)):
            v = num(t)
            if v is not None:
                days.setdefault(day, [None, None])[k] = v
    if not out:
        visible = clean(html)
        raise ValueError(
            "no station rows found on the Stringmeteo page "
            f"({len(html)} characters, {html.lower().count('<tr')} rows, "
            f"'Макс' appears {html.count('Макс')} times). Page starts with: {visible[:300]!r}"
        )
    return out


def parse_stday(html: str) -> dict[str, float | None]:
    """Parse a single-station day page (bg_stday.php).

    Returns:
      tmin06  – minimum thermometer at 06 UTC (night min)
      tmax15  – preliminary maximum at 15 UTC
      tmax18  – confirmed maximum at 18 UTC (day max)
      tmin24  – 24-hour minimum (summary row)
      tmax24  – 24-hour maximum (summary row)
    """
    soup = BeautifulSoup(html, "html.parser")
    result: dict[str, float | None] = {
        "tmin06": None, "tmax15": None, "tmax18": None,
        "tmin24": None, "tmax24": None,
    }

    def extract_pair(text: str) -> tuple[float | None, float | None]:
        m = TEMP_PAIR_RE.search(text)
        if not m:
            return None, None
        a, b = num(m.group(1)), num(m.group(2))
        if not (plausible(a) and plausible(b)):
            return None, None  # e.g. a list of years caught as "2026 2025"
        return a, b

    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        if len(cells) < 4:
            continue
        # The page is laid out in nested tables: an outer row holds the text of
        # the whole page (menus, year lists, every report). Use only real data
        # rows, and look for the date/time in their own first cells.
        if any(len(c) > 200 for c in cells):
            continue
        head = " ".join(cells[:3])

        is_06 = bool(re.search(r"\d{2}\.\d{2}\.\s*0?6\s*00", head))
        is_15 = bool(re.search(r"\d{2}\.\d{2}\.\s*15\s*00", head))
        is_18 = bool(re.search(r"\d{2}\.\d{2}\.\s*18\s*00", head))
        is_sum = "Ср./суми" in head

        if not (is_06 or is_15 or is_18 or is_sum):
            continue

        # Prefer the cell that is most likely "Макс. Мин." (usually index 3)
        candidates = []
        for idx in (3, 2, 4, 1, 5):
            if idx < len(cells):
                candidates.append(cells[idx])
        candidates.extend(cells)

        pair = None
        for c in candidates:
            a, b = extract_pair(c)
            if a is not None and b is not None:
                pair = (a, b)
                break

        if pair is None:
            continue

        a, b = pair
        if is_06:
            result["tmin06"] = min(a, b)
        elif is_15:
            result["tmax15"] = max(a, b)
        elif is_18:
            result["tmax18"] = max(a, b)
        elif is_sum:
            result["tmin24"] = min(a, b)
            result["tmax24"] = max(a, b)

    return result


# ---------------------------------------------------------------- data files

def load_days() -> list[dict]:
    p = DATA / "days.json"
    days = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    return [e for e in days if e.get("lead") in LEADS]


def save_days(days: list[dict]) -> None:
    days.sort(key=lambda e: (e["d"], e["lead"]))
    (DATA / "days.json").write_text(json.dumps(days, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def append_csv(name: str, header: list[str], rows: list[list]) -> None:
    p = DATA / name
    new = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def short_date(d: dt.date, lang: str) -> str:
    return f"{d:%d.%m}" if lang == "bg" else f"{d.day} {MONTHS_EN[d.month - 1]}"


# ---------------------------------------------------------------- helpers for term values

def _normalize_term(v) -> dict:
    """Accept old list format [tmin06, tmax18] or new dict; always return dict."""
    ok = lambda x: x if plausible(x) else None  # implausible readings become missing
    if isinstance(v, dict):
        return {
            "tmin06": ok(v.get("tmin06")),
            "tmax15": ok(v.get("tmax15")),
            "tmax18": ok(v.get("tmax18")),
        }
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return {"tmin06": ok(v[0]), "tmax15": None, "tmax18": ok(v[1])}
    return {"tmin06": None, "tmax15": None, "tmax18": None}


def _term_filled(o06_18: dict) -> int:
    """Count stations that have at least tmin06 and tmax18."""
    count = 0
    for v in o06_18.values():
        t = _normalize_term(v)
        if t["tmin06"] is not None and t["tmax18"] is not None:
            count += 1
    return count


def _has_implausible(e: dict) -> bool:
    """True if a stored term reading is not a plausible temperature (e.g. 2025)."""
    for v in (e.get("o06_18") or {}).values():
        vals = v.values() if isinstance(v, dict) else (v if isinstance(v, (list, tuple)) else [])
        if any(x is not None and not plausible(x) for x in vals):
            return True
    return False


def _needs_terms(e: dict, min_filled: int | None = None) -> bool:
    o06 = e.get("o06_18") or {}
    if not o06:
        return True
    threshold = min_filled if min_filled is not None else max(1, int(0.8 * len(STATIONS)))
    return _term_filled(o06) < threshold


# ---------------------------------------------------------------- stations added later

def add_missing_forecasts(days: list[dict]) -> None:
    """Give older entries the forecast of stations added to STATIONS later (e.g. Montana, Dec 2026).

    Sources, in order: EXTRA_FORECASTS (video bulletins), data/forecasts.csv (every point of the
    towns table at each capture; the capture at the entry's own time is preferred) and the saved
    towns table archive/raw/<issued>/gradove.html. Existing values are never changed."""
    rows: dict[tuple, list[tuple[str, list[int]]]] = {}
    p = DATA / "forecasts.csv"
    if p.exists():
        with p.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                try:
                    v = [int(float(r["tmin"])), int(float(r["tmax"]))]
                except (TypeError, ValueError):
                    continue
                rows.setdefault((r["issued"], r["valid"], r["table"], r["point"]), []).append((r["captured"], v))
    tables: dict[str, dict] = {}
    added = 0
    for e in days:
        f = e.setdefault("f", {})
        for sid, v in EXTRA_FORECASTS.get((e["d"], e["iss"]), {}).items():
            if sid not in f:
                f[sid] = list(v)
                added += 1
        for sid, info in STATIONS.items():
            if sid in f:
                continue
            table, name = info["src"]
            found = rows.get((e["iss"], e["d"], table, name))
            if found:
                hhmm = (re.match(r"\s*(\d{1,2}:\d{2})", e.get("cap") or "") or [None, None])[1]
                same = [v for cap, v in found if hhmm and cap[11:16] == hhmm.zfill(5)]
                f[sid] = same[0] if same else found[-1][1]
                added += 1
                continue
            raw = ARCHIVE / "raw" / e["iss"] / f"{table}.html"
            if raw.exists():
                if (e["iss"], table) not in tables:
                    try:
                        tables[(e["iss"], table)] = parse_forecast_table(raw.read_text(encoding="utf-8"))
                    except ValueError:
                        tables[(e["iss"], table)] = {}
                v = tables[(e["iss"], table)].get(e["d"], {}).get(name)
                if v:
                    f[sid] = list(v)
                    added += 1
    if added:
        print(f"forecasts added for stations missing from older entries: {added}")


def add_video_entries(days: list[dict]) -> None:
    """Entries for the days before our own captures (3 Mar - 5 Nov 2026), from the forecasts read off
    NIMH's evening video bulletins (data/video_forecasts.csv: the "Прогноза за ..." map of the bulletin
    published on the issue day). An entry that already exists is never changed; its missing
    stations are filled by add_missing_forecasts from EXTRA_FORECASTS and the other sources."""
    p = DATA / "video_forecasts.csv"
    if not p.exists():
        return
    by_day: dict[tuple[str, str], dict] = {}
    with p.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["point"] not in STATIONS:
                continue  # towns without a synoptic station in Stringmeteo (Шумен, Ямбол, Благоевград)
            try:
                v = [int(r["tmin"]) if r["tmin"] else None, int(r["tmax"]) if r["tmax"] else None]
            except ValueError:
                continue
            g = by_day.setdefault((r["valid"], r["issued"]), {"f": {}, "pub": r["published_sofia"]})
            g["f"][r["point"]] = v
    have = {(e["d"], e["iss"]) for e in days}
    added = 0
    for (valid, issued), g in sorted(by_day.items()):
        if (valid, issued) in have:
            continue
        pub = dt.datetime.strptime(g["pub"], "%Y-%m-%d %H:%M")
        days.append({
            "d": valid, "iss": issued, "lead": 1, "src": "video",
            "cap": f"видеобюлетин на НИМХ, {pub:%H:%M} на {short_date(pub.date(), 'bg')}",
            "capEn": f"NIMH video bulletin, {pub:%H:%M} on {short_date(pub.date(), 'en')}",
            "f": g["f"], "o": {}, "o06_18": {},
        })
        added += 1
    if added:
        print(f"entries added from the video bulletins: {added}")


def fill_day_page_stations(today: dt.date, days: list[dict], offline: Path | None) -> Exception | None:
    """Whole-day min/max (and the 06/15/18 UTC readings) of the stations that are not in the
    monthly table (STATIONS[...]['day_page']), from each station's day page. Runs after the
    monthly table has filled an entry (its 'o' is not empty), for past days of the last DAY_PAGE_DAYS days."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    done_utc = now_utc.date() if (now_utc.hour > 21 or (now_utc.hour == 21 and now_utc.minute >= 30)) else None
    error = None
    oldest = today - dt.timedelta(days=DAY_PAGE_DAYS)
    for e in days:
        d = dt.date.fromisoformat(e["d"])
        if not e.get("o") or not (d < today or d == done_utc) or d < oldest:
            continue
        for sid, info in STATIONS.items():
            if not info.get("day_page") or sid not in e.get("f", {}):
                continue
            o = e["o"].get(sid)
            if o and None not in o:
                continue
            name = f"stday_{info['code']}"
            try:
                if offline:
                    html = decode((offline / f"{name}.html").read_bytes(), None)
                else:
                    html = fetch_html(name, STDAY_URL.format(y=d.year, m=d.month, d=d.day, code=info["code"]), None)
                    raw_dir = ARCHIVE / "raw" / e["d"]
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    (raw_dir / f"{name}.html").write_text(html, encoding="utf-8")
                    time.sleep(1.0)
            except Exception as exc:  # noqa: BLE001
                print(f"  {sid} ({info['code']}) day page for {e['d']} failed: {exc!r}")
                error = error or exc
                if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                    return error
                continue
            parsed = parse_stday(html)
            if parsed["tmin24"] is not None and parsed["tmax24"] is not None:
                e["o"][sid] = [parsed["tmin24"], parsed["tmax24"]]
                print(f"filled 24 h observations for {sid} on {e['d']} from the day page")
            terms = e.setdefault("o06_18", {})
            cur = _normalize_term(terms.get(sid))
            for k in ("tmin06", "tmax15", "tmax18"):
                if cur[k] is None and parsed[k] is not None:
                    cur[k] = parsed[k]
            terms[sid] = cur
    write_terms_csv(days)
    return error


_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10, "XI": 11, "XII": 12}


def parse_aws(html: str, day: dt.date) -> tuple[list[float] | None, int]:
    """Day minimum and maximum of an automatic station from Stringmeteo's single-station page
    (aut_stats_terms.php, m=s): the 'синопт. обобщ.' summary row of that day, plus the number of the
    eight 00-21 UTC observation times that have data. Returns ([min, max] or None, terms)."""
    soup = BeautifulSoup(html, "html.parser")
    want = (day.day, day.month, day.year)
    terms, value = 0, None
    for tr in soup.find_all("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 3:
            continue
        head = " ".join(cells[0].get_text(" ").split())
        m = re.search(r"синопт\. обобщ\..*?за деня\s*(\d{1,2})\.([IVX]+)\.(\d{4})", head)
        if m:
            if (int(m.group(1)), _ROMAN.get(m.group(2)), int(m.group(3))) == want:
                nums = [num(x) for x in re.findall(r"-?\d+(?:\.\d+)?", cells[2].get_text(" "))]
                nums = [x for x in nums if x is not None]
                if len(nums) >= 2:
                    value = [nums[1], nums[0]]  # the cell shows the maximum first
            continue
        t = re.search(r"(\d{1,2})\.([IVX]+)\.(\d{4})\s+(\d{2})\s*UTC", " ".join(cells[1].get_text(" ").split()))
        if t and (int(t.group(1)), _ROMAN.get(t.group(2)), int(t.group(3))) == want:
            if "ЛИПСВАТ" not in tr.get_text():
                terms += 1
    return value, terms


def parse_aws_terms(html: str, day: dt.date) -> dict:
    """06 UTC night minimum and 15/18 UTC day maximum of an automatic station from Stringmeteo's
    single-station page, read like the synoptic stations' day pages: the 'Мин.' value of the 06 UTC row
    (lowest since 18 UTC of the previous day) and the 'Макс.' value of the 15 and 18 UTC rows (highest since
    06 UTC). Rows marked 'ЛИПСВАТ ДАННИ' (no data) give nothing."""
    soup = BeautifulSoup(html, "html.parser")
    want = (day.day, day.month, day.year)
    out = {"tmin06": None, "tmax15": None, "tmax18": None}
    for tr in soup.find_all("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 5:
            continue
        t = re.search(r"(\d{1,2})\.([IVX]+)\.(\d{4})\s+(\d{2})\s*UTC", " ".join(cells[1].get_text(" ").split()))
        if not t or (int(t.group(1)), _ROMAN.get(t.group(2)), int(t.group(3))) != want:
            continue
        if "ЛИПСВАТ" in tr.get_text():
            continue
        hour = t.group(4)
        red, blue = cells[4].find(class_="red"), cells[4].find(class_="blue")
        val = lambda el: num(re.sub(r"[^0-9.\-]", "", el.get_text())) if el else None
        if hour == "06":
            out["tmin06"] = val(blue)
        elif hour == "15":
            out["tmax15"] = val(red)
        elif hour == "18":
            out["tmax18"] = val(red)
    return {k: (v if v is None or plausible(v) else None) for k, v in out.items()}


def fill_aws_terms(today: dt.date, days: list[dict], offline: Path | None) -> Exception | None:
    """Evening scoring of the automatic stations (user, 19 Dec 2026): their 06 UTC minimum and 15/18 UTC
    maximum (o06_18), like the synoptic stations', for today and the last RECENT_DAYS_CATCHUP days, once the
    official term values of that day have started to arrive. Only missing values are filled."""
    error = None
    oldest = today - dt.timedelta(days=RECENT_DAYS_CATCHUP)
    for e in days:
        d = dt.date.fromisoformat(e["d"])
        if e.get("lead") != 1 or not (oldest <= d <= today):
            continue
        terms = e.get("o06_18") or {}
        if not any(_normalize_term(v)["tmin06"] is not None for sid, v in terms.items() if sid in STATIONS):
            continue  # the official 06 UTC values of the day are not in yet
        for sid, info in AWS.items():
            if sid not in e.get("f", {}):
                continue
            cur = _normalize_term(terms.get(sid))
            if None not in cur.values():
                continue
            name = f"aws_{info['st']}"
            try:
                if offline:
                    p = offline / f"{name}.html"
                    if not p.exists():
                        continue
                    html = decode(p.read_bytes(), None)
                else:
                    html = fetch_html(name, AWS_URL.format(y=d.year, m=d.month, d=d.day, st=info["st"]), None)
                    raw_dir = ARCHIVE / "raw" / e["d"]
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    (raw_dir / f"{name}.html").write_text(html, encoding="utf-8")
                    time.sleep(1.0)
            except Exception as exc:  # noqa: BLE001
                print(f"  {sid} ({info['st']}) automatic station page for {e['d']} failed: {exc!r}")
                error = error or exc
                if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                    return error
                continue
            parsed = parse_aws_terms(html, d)
            new = {k: (cur[k] if cur[k] is not None else parsed[k]) for k in cur}
            if new != cur:
                e.setdefault("o06_18", {})[sid] = new
                terms = e["o06_18"]
                print(f"filled term (06/15/18) observations for {sid} ({info['st']}) on {e['d']}: {new}")
    return error


def fill_aws_stations(today: dt.date, days: list[dict], offline: Path | None) -> Exception | None:
    """Whole-day min/max of the automatic stations (AWS) for past days whose official observations are
    already in (their 'o' is not empty), within the last RECENT_DAYS_CATCHUP + 7 days."""
    error = None
    oldest = today - dt.timedelta(days=RECENT_DAYS_CATCHUP + 7)
    for e in days:
        d = dt.date.fromisoformat(e["d"])
        if not e.get("o") or not (oldest <= d < today):
            continue
        for sid, info in AWS.items():
            if sid not in e.get("f", {}):
                continue
            cur = e["o"].get(sid)
            if cur and None not in cur:
                continue
            name = f"aws_{info['st']}"
            try:
                if offline:
                    p = offline / f"{name}.html"
                    if not p.exists():
                        continue
                    html = decode(p.read_bytes(), None)
                else:
                    html = fetch_html(name, AWS_URL.format(y=d.year, m=d.month, d=d.day, st=info["st"]), None)
                    raw_dir = ARCHIVE / "raw" / e["d"]
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    (raw_dir / f"{name}.html").write_text(html, encoding="utf-8")
                    time.sleep(1.0)
            except Exception as exc:  # noqa: BLE001
                print(f"  {sid} ({info['st']}) automatic station page for {e['d']} failed: {exc!r}")
                error = error or exc
                if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                    return error
                continue
            value, terms = parse_aws(html, d)
            if value and terms >= AWS_MIN_TERMS and value[1] > value[0]:
                e["o"][sid] = value
                print(f"filled 24 h observations for {sid} ({info['st']}) on {e['d']}: {value} ({terms}/8 times)")
            else:
                print(f"  {sid} ({info['st']}) on {e['d']}: not used ({terms}/8 times, {value})")
    return error


# ---------------------------------------------------------------- steps

# Only forecasts captured from 12:00 Sofia time on count (NIMH updates the next-day forecast at 12:00).
FORECAST_FROM = dt.time(12, 0)


def _cap_ok(e: dict) -> bool:
    """True if the entry was captured at or after FORECAST_FROM (Sofia time) on its issue day."""
    m = re.match(r"\s*(\d{1,2}):(\d{2})", e.get("cap") or "")
    return bool(m) and dt.time(int(m.group(1)), int(m.group(2))) >= FORECAST_FROM


def capture_forecasts(today: dt.date, now: dt.datetime, days: list[dict], offline: Path | None) -> bool:
    if not offline and now.time() < FORECAST_FROM:
        print(f"Sofia time {now:%H:%M} is before {FORECAST_FROM:%H:%M}; forecasts are captured only after NIMH's 12:00 update")
        return True
    if all(any(e["iss"] == today.isoformat() and e["lead"] == n and _cap_ok(e) for e in days) for n in LEADS):
        print(f"forecast issued {today} already captured; nothing to do")
        return True
    tables = {}
    waits = [60, 60, 60, 1800, 1800, 1800, 1800]
    for name, url in URLS.items():
        for attempt in range(1, len(waits) + 2):
            html = fetch_html(name, url, offline)
            try:
                tables[name] = parse_forecast_table(html)
                break
            except ValueError:
                if offline or attempt > len(waits):
                    raise
                wait = waits[attempt - 1]
                print(f"{name}: no forecast table (attempt {attempt}), retrying in {wait // 60} min")
                time.sleep(wait)
        if not offline:
            raw = ARCHIVE / "raw" / today.isoformat()
            raw.mkdir(parents=True, exist_ok=True)
            (raw / f"{name}.html").write_text(html, encoding="utf-8")

    first = min(tables["gradove"])
    if first != today.isoformat():
        print(f"meteo.bg not updated yet: city table starts at {first}, expected {today}")
        return False

    if not offline:
        for n in LEADS:
            png = fetch_map(n)
            if png:
                maps = ARCHIVE / "maps"
                maps.mkdir(parents=True, exist_ok=True)
                (maps / f"{today.isoformat()}_PrognozaBG_{n}.png").write_bytes(png)

    forecaster = capture_forecast_text(today, offline)

    csv_rows = []
    hhmm = now.strftime("%H:%M")
    for lead in LEADS:
        valid = (today + dt.timedelta(days=lead)).isoformat()
        f = {}
        for sid, info in list(STATIONS.items()) + list(AWS.items()):
            table, name = info["src"]
            v = tables.get(table, {}).get(valid, {}).get(name)
            if v:
                f[sid] = list(v)
        for table, by_date in tables.items():
            for row, (lo, hi) in by_date.get(valid, {}).items():
                csv_rows.append([today.isoformat(), valid, lead, table, row, lo, hi, now.isoformat(timespec="minutes")])
        if not f:
            continue
        entry = {
            "d": valid, "iss": today.isoformat(), "lead": lead, "src": "live",
            "cap": f"{hhmm} на {short_date(today, 'bg')} (автоматично)",
            "capEn": f"{hhmm} on {short_date(today, 'en')} (automatic)",
            "f": f, "o": {}, "o06_18": {},
        }
        if forecaster:
            entry["syn"] = forecaster
        old = next((e for e in days if e["d"] == valid and e["iss"] == entry["iss"] and e["lead"] == lead), None)
        if old:
            if _cap_ok(old):
                continue
            # captured before 12:00 Sofia: replace it with this capture
            print(f"replacing forecast for {valid} captured before {FORECAST_FROM:%H:%M} ({old.get('capEn')})")
            days.remove(old)
            _drop_early_csv_rows(today)
        days.append(entry)
        print(f"added forecast for {valid} (lead {lead}): {len(f)} stations")
    if csv_rows:
        append_csv("forecasts.csv", ["issued", "valid", "lead", "table", "point", "tmin", "tmax", "captured"], csv_rows)
    return True


def _drop_early_csv_rows(today: dt.date) -> None:
    """Remove forecasts.csv rows issued today that were captured before FORECAST_FROM."""
    p = DATA / "forecasts.csv"
    if not p.exists():
        return
    with p.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        return
    head, body = rows[0], rows[1:]
    def early(r):
        if len(r) < 8 or r[0] != today.isoformat():
            return False
        try:
            return dt.datetime.fromisoformat(r[7]).time() < FORECAST_FROM
        except ValueError:
            return False
    keep = [r for r in body if not early(r)]
    if len(keep) != len(body):
        with p.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(head)
            w.writerows(keep)


def fill_observations(
    today: dt.date,
    days: list[dict],
    offline: Path | None,
    backfill_from: dt.date | None = None,
) -> Exception | None:
    """Fill classic 24 h extremes and/or term (06/15/18) values.

    Returns the error if Stringmeteo could not be reached (the run then saves
    whatever it did get and is marked as failed), otherwise None.

    - 24 h extremes: only past days.
    - Term values: last RECENT_DAYS_CATCHUP days + today (once the relevant
      UTC observation time has passed) + optional one-shot backfill.
    """
    now_utc = dt.datetime.now(dt.timezone.utc)
    utc_hour = now_utc.hour
    utc_minute = now_utc.minute

    # Today's report values are fetched only while the Sofia date and the UTC date agree.
    # Between 00:00 Sofia and 00:00 UTC the Sofia date is already the next day, but its
    # reports do not exist yet and Stringmeteo still shows the previous day (6 Dec 2026 bug).
    same_day = today == now_utc.date()
    can_do_today_06 = same_day and (utc_hour > 6 or (utc_hour == 6 and utc_minute >= 30))
    can_do_today_15 = same_day and (utc_hour > 15 or (utc_hour == 15 and utc_minute >= 30))
    can_do_today_18 = same_day and (utc_hour > 18 or (utc_hour == 18 and utc_minute >= 30))

    # --- 24 h extremes still missing ---
    # Past days, and the current day once its last synoptic report (21 UTC) is in:
    # from 21:30 UTC on, the day of the UTC date counts as complete.
    day_done_utc = now_utc.date() if (utc_hour > 21 or (utc_hour == 21 and utc_minute >= 30)) else None
    pending_24 = [
        e for e in days
        if (dt.date.fromisoformat(e["d"]) < today or dt.date.fromisoformat(e["d"]) == day_done_utc)
        and not e.get("o")
    ]

    # --- Term values ---
    recent_cutoff = today - dt.timedelta(days=RECENT_DAYS_CATCHUP)
    pending_term = []
    for e in days:
        d = dt.date.fromisoformat(e["d"])
        if d > today:
            continue
        if d == today and not (can_do_today_06 or can_do_today_15 or can_do_today_18):
            continue
        if backfill_from and d >= backfill_from and _needs_terms(e):
            pending_term.append(e)
        elif d >= recent_cutoff and _needs_terms(e):
            pending_term.append(e)
        elif d == today and _needs_terms(e):
            pending_term.append(e)
        elif _has_implausible(e):
            pending_term.append(e)  # re-fetch readings that were not temperatures

    # Deduplicate
    seen_ids = set()
    pending_term_unique = []
    for e in pending_term:
        key = (e["d"], e.get("lead"))
        if key not in seen_ids:
            seen_ids.add(key)
            pending_term_unique.append(e)
    pending_term = pending_term_unique

    if not pending_24 and not pending_term:
        print("No pending observations or term values to fill.")
        return None

    if backfill_from:
        print(f"One-shot term backfill enabled from {backfill_from}")

    # Load monthly extremes pages
    months = sorted({e["d"][:7] for e in pending_24} | {e["d"][:7] for e in pending_term})
    # A failed page no longer stops the run: the 24 h values wait for a later run,
    # the report values (station day pages) are still tried, and the error is returned.
    pages: dict[str, dict] = {}
    error: Exception | None = None
    for ym in months:
        y, m = map(int, ym.split("-"))
        try:
            html = fetch_html("stringmeteo", STRINGMETEO_URL.format(m=m, y=y), offline, attempts=3)
            pages[ym] = parse_stringmeteo(html)
        except Exception as exc:  # noqa: BLE001
            error = error or exc
            print(f"Stringmeteo monthly page {ym} could not be loaded: {exc!r}")
    site_down = False  # set when a station day page cannot even be reached

    # ----- 24 h extremes -----
    for e in pending_24:
        d = dt.date.fromisoformat(e["d"])
        if e["d"][:7] not in pages:
            continue
        page = pages[e["d"][:7]]
        o: dict[str, list[float | None]] = {}
        for sid in e.get("f", STATIONS):
            if sid not in STATIONS:
                continue  # automatic stations (AWS) are filled by fill_aws_stations
            v = page.get(STATIONS[sid]["obs"], {}).get(d.day)
            o[sid] = v if v else [None, None]

        complete = sum(1 for v in o.values() if None not in v)
        # Video-bulletin days (before 6 Nov 2026): many stations were missing from Stringmeteo's
        # data then, so the 80 % rule would never be met. Save whatever points have values
        # (user decision, 18 Dec 2026); points without values stay empty and are not scored.
        if e.get("src") == "video" and complete > 0:
            pass
        elif complete < max(1, int(0.8 * len(o))):
            print(f"{e['d']}: 24 h observations not complete yet ({complete}/{len(o)})")
            continue

        e["o"] = o
        print(f"filled 24 h observations for {e['d']} (lead {e['lead']})")

    # ----- Term values (06 / 15 / 18 UTC) -----
    for e in pending_term:
        if site_down:
            break
        d = dt.date.fromisoformat(e["d"])

        if not e.get("o") and not backfill_from and d < today and e["d"][:7] in pages:
            page = pages.get(e["d"][:7], {})
            ready = sum(
                1 for sid in STATIONS
                if page.get(STATIONS[sid]["obs"], {}).get(d.day)
                and None not in page[STATIONS[sid]["obs"]][d.day]
            )
            if ready < max(1, int(0.8 * len(STATIONS))):
                print(f"{e['d']}: skipping term fetch – monthly page not ready ({ready}/{len(STATIONS)})")
                continue

        o06_18: dict[str, dict] = {}
        # Normalise any existing data
        for sid, v in (e.get("o06_18") or {}).items():
            o06_18[sid] = _normalize_term(v)

        changed = False

        for sid, info in STATIONS.items():
            current = o06_18.get(sid) or {"tmin06": None, "tmax15": None, "tmax18": None}

            # Skip station only if we already have everything that is currently available
            need_06 = current["tmin06"] is None and (d < today or can_do_today_06)
            need_15 = current["tmax15"] is None and (d < today or can_do_today_15)
            need_18 = current["tmax18"] is None and (d < today or can_do_today_18)
            if not (need_06 or need_15 or need_18):
                continue

            code = info["code"]
            stday_name = f"stday_{code}"
            url = STDAY_URL.format(y=d.year, m=d.month, d=d.day, code=code)
            try:
                if offline:
                    html = decode((offline / f"{stday_name}.html").read_bytes(), None)
                else:
                    html = fetch_html(stday_name, url, None)
                    raw_dir = ARCHIVE / "raw" / e["d"]
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    (raw_dir / f"{stday_name}.html").write_text(html, encoding="utf-8")
                    time.sleep(1.0)

                parsed = parse_stday(html)
                if parsed["tmin06"] is not None:
                    current["tmin06"] = parsed["tmin06"]
                if parsed["tmax15"] is not None:
                    current["tmax15"] = parsed["tmax15"]
                if parsed["tmax18"] is not None:
                    current["tmax18"] = parsed["tmax18"]
                o06_18[sid] = current
                changed = True
            except Exception as exc:  # noqa: BLE001
                print(f"  {sid} ({code}) day page failed: {exc!r}")
                if sid not in o06_18:
                    o06_18[sid] = current
                if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                    # The site does not answer at all: stop here instead of waiting
                    # a minute for each of the remaining stations.
                    print("  Stringmeteo does not answer; the remaining day pages are left for a later run.")
                    error = error or exc
                    site_down = True
                    break

        if changed:
            e["o06_18"] = o06_18
            filled = _term_filled(o06_18)
            print(f"filled term (06/15/18) observations for {e['d']}: {filled}/{len(STATIONS)}")


    write_terms_csv(days)
    return error


TERMS_HEADER = ["date", "station", "tmin24", "tmax24", "tmin06", "tmax15", "tmax18"]


def write_terms_csv(days: list[dict]) -> None:
    """Rewrite data/observations_terms.csv so it always matches days.json.

    One row per station and day with every value known so far; a row is
    updated when later values arrive (maximum, 24 h extremes). Rows of an
    older file with 6 columns (no tmax15) are read and kept, and the file
    is written with the 7-column header.
    """
    p = DATA / "observations_terms.csv"
    rows: dict[tuple[str, str], list] = {}
    if p.exists():
        with p.open(encoding="utf-8", newline="") as f:
            for r in csv.reader(f):
                if len(r) < 2 or r[0] == "date":
                    continue
                if len(r) == 6:  # old layout: date, station, tmin24, tmax24, tmin06, tmax18
                    r = r[:5] + [""] + r[5:]
                r = (r + [""] * 7)[:7]
                for i in range(2, 7):  # drop readings that are not temperatures (e.g. 2025)
                    v = num(r[i]) if r[i] else None
                    if v is not None and not plausible(v):
                        r[i] = ""
                rows[(r[0], r[1])] = r
    for e in days:
        terms = e.get("o06_18") or {}
        o24 = e.get("o") or {}
        for sid in set(terms) | set(o24):
            t = _normalize_term(terms.get(sid))
            tmin24, tmax24 = (o24.get(sid) or [None, None])[:2]
            new = [e["d"], sid, tmin24, tmax24, t["tmin06"], t["tmax15"], t["tmax18"]]
            if all(v is None for v in new[2:]):
                continue
            old = rows.get((e["d"], sid), [e["d"], sid] + [""] * 5)
            rows[(e["d"], sid)] = [new[i] if new[i] is not None else old[i] for i in range(7)]
    order = {sid: i for i, sid in enumerate(STATIONS)}
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(TERMS_HEADER)
        for key in sorted(rows, key=lambda k: (k[0], order.get(k[1], 99), k[1])):
            w.writerow(["" if v is None else v for v in rows[key]])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", type=Path, help="read saved pages from this folder instead of the web")
    ap.add_argument("--today", help="pretend today is this date (YYYY-MM-DD)")
    ap.add_argument("--only", choices=["forecasts", "observations"],
                    help="do just this part (default: forecasts, then missing observations)")
    ap.add_argument("--backfill-terms-from", metavar="YYYY-MM-DD",
                    help="one-shot: also fill missing term values from this date onwards")
    args = ap.parse_args()

    now = dt.datetime.now(TZ)
    today = dt.date.fromisoformat(args.today) if args.today else now.date()
    DATA.mkdir(exist_ok=True)

    backfill_from = None
    if args.backfill_terms_from:
        backfill_from = dt.date.fromisoformat(args.backfill_terms_from)
        print(f"Backfill of term values requested from {backfill_from}")

    days = load_days()
    error = None
    if args.only != "observations":
        try:
            if not capture_forecasts(today, now, days, args.offline):
                print("Forecasts not captured on this run; the later run today will try again.")
        except Exception as exc:  # noqa: BLE001
            error = exc
            print(f"Forecast capture failed: {exc!r}")
        save_days(days)
    if args.only != "forecasts":
        add_video_entries(days)
        add_missing_forecasts(days)
        obs_error = fill_observations(today, days, args.offline, backfill_from=backfill_from)
        save_days(days)
        page_error = fill_day_page_stations(today, days, args.offline)
        save_days(days)
        page_error = fill_aws_stations(today, days, args.offline) or page_error
        save_days(days)
        page_error = fill_aws_terms(today, days, args.offline) or page_error
        save_days(days)
        obs_error = obs_error or page_error
        error = error or obs_error
    if error:
        raise error  # everything that was collected is already saved; the run is marked as failed
    return 0


if __name__ == "__main__":
    sys.exit(main())
