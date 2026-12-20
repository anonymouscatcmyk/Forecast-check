# NIMH forecast check – daily data collector

Collects the next-day minimum and maximum temperature forecasts published by
NIMH (meteo.bg) and the temperatures measured at the same stations
(Stringmeteo), so the forecasts can be checked against what happened.
Runs on GitHub Actions; everything is stored in this repository.

## What is checked

- **Forecast:** only the next-day forecast, as published after NIMH's 12:00
  (Sofia time) update. A forecast captured before 12:00 does not count; if one
  is stored, the first capture from 12:00 on replaces it.
- **Observations**, two ways for each day:
  - **06/18 UTC:** the minimum from the 06 UTC report and the maximum from the
    18 UTC report. Until the 18 UTC report arrives, the 15 UTC maximum is stored
    as a provisional value.
  - **Whole day (24 h):** the daily extremes from Stringmeteo's monthly table.
    Montana is not in that table, so its whole-day extremes come from the
    station's day page (see *Stations*), fetched for the last 10 days only.
- A forecast counts as a hit when it is within 2 °C of the observation.

## Stations

22 points that are in NIMH's forecast tables and have a synoptic station in
Stringmeteo:

- **Towns:** Видин, Монтана, Враца, Плевен, Русе, Силистра, В. Търново, Варна,
  София, Сливен, Бургас, Пловдив, Сандански, Кърджали
- **Mountains:** вр. Ботев, вр. Мургаш, Черни връх, вр. Мусала, Рожен
- **Black Sea:** н. Шабла, н. Калиакра, Ахтопол

The other forecast points have no synoptic station in Stringmeteo and are not
checked, except the three below.

**Automatic stations (marked * on the page).** Ямбол and Благоевград are
checked against unofficial automatic stations in Stringmeteo's archive
(`AWS` in `scripts/collect.py`): АОП-Ямбол (`yambol`, 2.5 km from the NIMH station)
and Благоевград-Център (`blagoevgrad1`, 1.8 km). Шумен is not checked: its only
automatic station, Висока поляна, is 25 km away and 273 m higher than the NIMH station. The script reads each station's day from
`aut_stats_terms.php` (single-station view) and uses the minimum and maximum of the
day's synoptic summary ("синопт. обобщ."), only when at least 7 of the 8
observation times (00–21 UTC) have data and the maximum is above the minimum. It
does this after the official observations of the day are in, for the last 10 days.
In the evening the same page also gives the report values, so these stations are
scored like the others before the whole-day values come: the 06 UTC minimum ("Мин."
of the 06 UTC row) and the 15/18 UTC maximum ("Макс." of the 15 and 18 UTC rows),
stored in `o06_18` for today and the last 3 days once the official 06 UTC values of
the day are in (`fill_aws_terms`).
The page leaves these stations out of its totals unless the reader includes them.
Ямбол is not in the meteo.bg table, so its forecast is read from the map: from the
video bulletins until 13 Nov 2026, then from the archived meteo.bg map
(`archive/maps/*_PrognozaBG_1.png`). The values before 18 Dec 2026 were put on the page
directly; `days.json` holds them only from 19 Dec 2026 on.

Монтана was added on 18 Dec 2026. Its forecasts for 6–13 Nov 2026 were read from
NIMH's maps "Прогноза за …" (the evening video bulletins; for 7 Nov the map
stamped 06.11) and are listed in `EXTRA_FORECASTS` in `scripts/collect.py`. For
later days the script took them from the stored forecast tables. The same
mechanism fills a station added later in all older entries; existing values are
never changed.

## Forecasts before 6 Nov 2026 (video bulletins)

Our own captures start on 6 Nov 2026. For 4 Mar – 5 Nov 2026 the forecasts were read from the map
"Прогноза за …" shown in NIMH's evening bulletins on YouTube (one bulletin per issue day, all
published between 14:00 and 20:30 Sofia time). They are in `data/video_forecasts.csv`, one row per
town and day, with the video and its publication time. Values the presenter partly covered are
marked `unsure`; values that could not be read are left empty.

At each observation run the script adds an entry to `days.json` (`"src": "video"`) for every
day of that file that has no entry yet, for the towns that are stations; existing entries are never
changed. The whole-day observations for those days are then filled from Stringmeteo like any other
day. Their 06/15/18 UTC report values are not fetched automatically (about 5,000 day pages); to fill
them, start the workflow by hand with a date in the backfill field, a month at a time.

## Daily schedule

GitHub starts scheduled runs late, often by 20–60 minutes, so the times below are
when a run is requested, not when its data arrive. Each step has a backup run an
hour later that only adds what is still missing.

| Sofia time (winter) | UTC | What |
|---|---|---|
| 08:23 / 09:23 | 06:23 / 07:23 | Night minimum (06 UTC report) |
| 12:25 / 13:33 | 10:25 / 11:33 | Next-day forecast, plus missing observations |
| 17:23 / 18:23 | 15:23 / 16:23 | Provisional maximum (15 UTC report) |
| 20:23 / 21:23 | 18:23 / 19:23 | Maximum (18 UTC report) |
| 23:23 / 00:23 | 21:23 / 22:23 | Whole-day extremes, after the last report of the day (21 UTC) |

What a run does is decided by the Sofia time at which it actually starts: from
12:00 to 17:59 it collects forecasts and observations, at other times only
observations. A forecast run that GitHub starts after 18:00 therefore collects no
forecast.

The schedule is in UTC. From the last Sunday of March (UTC+3), change the two
forecast lines in `.github/workflows/daily.yml` to `"25 9"` and `"33 10"`, and
back to `"25 10"` and `"33 11"` from the last Sunday of October.

Every observation run also fills values still missing for the last 3 days.
Running a step twice changes nothing.

## Sources

- **Forecasts (meteo.bg):** the town table (`/bg/forecast/gradove`), the mountain
  table (`/bg/forecast/planini`) and the Black Sea table (`/bg/forecast/moreto`).
- **Forecast text and forecaster (meteo.bg):** the main forecast page
  (`/bg/forecast/dnesUtre`) is saved at each forecast run. When it names the
  forecaster, the name is stored as `syn` in that day's entry.
- **Forecast map (info.meteo.bg):** NIMH's map image "Прогноза за …".
- **Observations (Stringmeteo):** the monthly table of daily extremes, and each
  station's day page of reports for the 06, 15 and 18 UTC values (and, for
  Монтана, the whole-day extremes).

Values that cannot be temperatures (outside −60…60 °C) are not stored.

## Files

| File | Contents |
|---|---|
| `data/days.json` | One entry per forecast day: forecast `f` as `[min, max]`, whole-day observations `o` as `[min, max]`, and report values `o06_18` as `{tmin06, tmax15, tmax18}`, per station; `syn` is the forecaster when known |
| `data/forecasts.csv` | Every next-day value published in the three tables, with its capture time, including points that cannot be verified |
| `data/observations.csv` | Whole-day observations from the monthly table: `date, station, tmin, tmax` |
| `data/observations_terms.csv` | Both kinds side by side: `date, station, tmin24, tmax24, tmin06, tmax15, tmax18` |
| `data/video_forecasts.csv` | Forecasts read from NIMH's video bulletins, 18 Oct 2025 – 5 Nov 2026: `valid, issued, point, tmin, tmax, unsure, video_id, published_sofia, map_stamp` |
| `data/forecasters_blitz.csv` | Forecaster names found in blitz.bg weather articles since 1 Dec 2026 (one-off collection; not updated by the daily run) |
| `archive/raw/<date>/` | The raw pages as downloaded (forecast tables, forecast text page, Stringmeteo day pages), so every value can be checked later |
| `archive/text/<date>.txt` | Plain text of the main forecast page |
| `archive/maps/` | NIMH's forecast map image for each day |

## Running it by hand

Actions tab → *Daily NIMH forecast capture* → *Run workflow*. Choose
"forecasts and observations" or "observations only". The optional date field
fills missing report values from that date on.

Before 12:00 Sofia time, a manual run with "forecasts and observations" skips
the forecast and collects only observations.

## If something breaks

- **Run is red at "Check the parsers"**: a code change broke the parsers; undo it.
- **Run is red at "Collect"**: open the run log. Usually meteo.bg or Stringmeteo
  changed their page layout or refused the request. The archived raw page shows
  what arrived.
- **"meteo.bg not updated yet"**: the forecast was not published at run time;
  the backup run tries again, or start the workflow by hand later.
- **"forecaster: not found"** in the log: the forecast page did not name the
  forecaster; the temperatures are still captured.

## Test locally (optional)

```
pip install -r requirements.txt pytest
python -m pytest -q tests
python scripts/collect.py --offline tests/fixtures --today 2026-11-08   # uses saved pages, no internet
```
