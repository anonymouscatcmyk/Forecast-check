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
- A forecast counts as a hit when it is within 2 °C of the observation.

## Daily schedule

GitHub starts scheduled runs late, often by 20–60 minutes, so the times below are
when a run is requested, not when its data arrive. Each step has a backup run an
hour later that only adds what is still missing.

| Sofia time (winter) | UTC | What |
|---|---|---|
| 08:30 / 09:30 | 06:30 / 07:30 | Night minimum (06 UTC report) |
| 11:30 / 12:30 / 13:30 | 09:30 / 10:30 / 11:30 | Next-day forecast (runs before 12:30 Sofia collect observations only) |
| 17:30 / 18:30 | 15:30 / 16:30 | Provisional maximum (15 UTC report) |
| 20:30 / 21:30 | 18:30 / 19:30 | Maximum (18 UTC report) |
| 23:30 / 00:30 | 21:30 / 22:30 | Whole-day extremes, after the last report of the day (21 UTC) |

The schedule is in UTC. In summer (UTC+3) the forecast runs fall at 12:30, 13:30
and 14:30 Sofia time, so the 12:30 Sofia run is the 09:30 UTC one.

Every observation run also fills values still missing for the last few days.
Running a step twice changes nothing.

## Sources

- **Forecasts (meteo.bg):** the town table (`/bg/forecast/gradove`), the mountain
  table (`/bg/forecast/planini`) and the Black Sea table (`/bg/forecast/moreto`).
- **Observations (Stringmeteo):** the monthly table of daily extremes, and each
  station's daily page of reports for the 06, 15 and 18 UTC values.

Values that cannot be temperatures (outside −60…60 °C) are not stored.

## Files

| File | Contents |
|---|---|
| `data/days.json` | One entry per forecast day: forecast `f` as `[min, max]`, whole-day observations `o` as `[min, max]`, and report values `o06_18` as `{tmin06, tmax15, tmax18}`, per station |
| `data/forecasts.csv` | Every next-day value published in the three tables, with its capture time, including points that cannot be verified |
| `data/observations.csv` | Whole-day observations: `date, station, tmin, tmax` |
| `data/observations_terms.csv` | Both kinds side by side: `date, station, tmin24, tmax24, tmin06, tmax15, tmax18` |
| `archive/raw/<date>/` | The raw pages as downloaded, so every value can be checked later |
| `archive/maps/` | NIMH's forecast map image for each day |

## Running it by hand

Actions tab → *Daily NIMH forecast capture* → *Run workflow*. Choose
"forecasts and observations" or "observations only". The optional date field
fills missing report values from that date on.

## If something breaks

- **Run is red at "Check the parsers"**: a code change broke the parsers; undo it.
- **Run is red at "Collect"**: open the run log. Usually meteo.bg or Stringmeteo
  changed their page layout or refused the request. The archived raw page shows
  what arrived.
- **"meteo.bg not updated yet"**: the forecast was not published at run time;
  the backup run tries again, or start the workflow by hand later.

## Test locally (optional)

```
pip install -r requirements.txt pytest
python -m pytest -q tests
python scripts/collect.py --offline tests/fixtures --today 2026-11-08   # uses saved pages, no internet
```
