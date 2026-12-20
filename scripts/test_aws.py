"""Automatic stations (AWS): parsing of Stringmeteo's single-station page and filling of observations."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect  # noqa: E402

FIX = Path(__file__).with_name("aws_fixture.html")


def test_parse_aws_summary_and_terms():
    value, terms = collect.parse_aws(FIX.read_text(encoding="utf-8"), dt.date(2026, 12, 16))
    assert value == [-4.6, 5.5]
    assert terms == 7  # 03 UTC is missing


def test_parse_aws_other_day():
    value, terms = collect.parse_aws(FIX.read_text(encoding="utf-8"), dt.date(2026, 12, 17))
    assert value is None and terms == 0


def test_fill_aws_stations_offline(tmp_path):
    (tmp_path / "aws_yambol.html").write_text(FIX.read_text(encoding="utf-8"), encoding="utf-8")
    days = [{"d": "2026-12-16", "iss": "2026-12-15", "lead": 1, "f": {"sofia": [0, 5], "yambol": [-3, 6]},
             "o": {"sofia": [-1.0, 4.0]}}]
    collect.fill_aws_stations(dt.date(2026, 12, 18), days, tmp_path)
    assert days[0]["o"]["yambol"] == [-4.6, 5.5]


def test_fill_aws_waits_for_official_observations(tmp_path):
    (tmp_path / "aws_yambol.html").write_text(FIX.read_text(encoding="utf-8"), encoding="utf-8")
    days = [{"d": "2026-12-16", "iss": "2026-12-15", "lead": 1, "f": {"yambol": [-3, 6]}, "o": {}}]
    collect.fill_aws_stations(dt.date(2026, 12, 18), days, tmp_path)
    assert days[0]["o"] == {}


TERMS = Path(__file__).with_name("aws_terms_fixture.html")


def test_parse_aws_terms():
    v = collect.parse_aws_terms(TERMS.read_text(encoding="utf-8"), dt.date(2026, 12, 19))
    assert v == {"tmin06": -2.3, "tmax15": 4.5, "tmax18": 4.5}


def test_parse_aws_terms_other_day():
    v = collect.parse_aws_terms(TERMS.read_text(encoding="utf-8"), dt.date(2026, 12, 18))
    assert v == {"tmin06": None, "tmax15": None, "tmax18": None}


def test_fill_aws_terms_evening(tmp_path):
    (tmp_path / "aws_yambol.html").write_text(TERMS.read_text(encoding="utf-8"), encoding="utf-8")
    days = [{"d": "2026-12-19", "iss": "2026-12-18", "lead": 1, "f": {"sofia": [-7, 3], "yambol": [-2, 9]},
             "o": {}, "o06_18": {"sofia": {"tmin06": -7.7, "tmax15": 2.5, "tmax18": 2.9}}}]
    collect.fill_aws_terms(dt.date(2026, 12, 19), days, tmp_path)
    assert days[0]["o06_18"]["yambol"] == {"tmin06": -2.3, "tmax15": 4.5, "tmax18": 4.5}


def test_fill_aws_terms_waits_for_official_terms(tmp_path):
    (tmp_path / "aws_yambol.html").write_text(TERMS.read_text(encoding="utf-8"), encoding="utf-8")
    days = [{"d": "2026-12-19", "iss": "2026-12-18", "lead": 1, "f": {"yambol": [-2, 9]}, "o": {}, "o06_18": {}}]
    collect.fill_aws_terms(dt.date(2026, 12, 19), days, tmp_path)
    assert "yambol" not in days[0]["o06_18"]


def test_day_pages_skip_old_days(tmp_path):
    # an old day without Монтана must not be fetched again (no file offline -> would raise)
    days = [{"d": "2025-10-18", "iss": "2025-10-17", "lead": 1, "f": {"montana": [5, 15]}, "o": {"sofia": [1.0, 9.0]}}]
    assert collect.fill_day_page_stations(dt.date(2026, 12, 20), days, tmp_path) is None
    assert "montana" not in days[0]["o"]
