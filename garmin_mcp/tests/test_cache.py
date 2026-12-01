"""Tests for the response cache. Run: pytest garmin_mcp/tests (needs garminconnect)."""

import datetime as dt
import enum
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "rootfs", "opt", "garmin_mcp_ha"))

from garmin_mcp_ha.cache import FOREVER, CachePolicy, ResponseCache, install  # noqa: E402

TODAY = dt.date(2026, 12, 1)
DAY = 86400.0


class Fmt(enum.Enum):
    ORIGINAL = "original"


class FakeGarmin:
    ActivityDownloadFormat = Fmt

    def __init__(self):
        self.calls = []

    def get_sleep_data(self, cdate):
        self.calls.append(("sleep", cdate))
        return {"date": cdate, "score": 80}

    def get_stats_range(self, startdate, enddate):
        self.calls.append(("range", startdate, enddate))
        return [startdate, enddate]

    def get_activities(self, start=0, limit=20):
        self.calls.append(("activities", start, limit))
        return [{"id": start}]

    def get_activity_splits(self, activity_id):
        self.calls.append(("splits", activity_id))
        return {"id": activity_id}

    def download_activity(self, activity_id, dl_fmt=Fmt.ORIGINAL):
        self.calls.append(("download", activity_id, dl_fmt))
        return b"FIT" + str(activity_id).encode()

    def get_hydration_data(self, cdate):
        self.calls.append(("hydration", cdate))
        return {}

    def get_boom(self, cdate):
        self.calls.append(("boom", cdate))
        raise RuntimeError("Garmin said no")

    def upload_activity(self, path):
        self.calls.append(("upload", path))
        return "ok"


@pytest.fixture
def env(tmp_path):
    now = [1_000_000.0]
    cache = ResponseCache(
        str(tmp_path / "c.sqlite3"), 10 * 1024 * 1024, CachePolicy(),
        clock=lambda: now[0], today=lambda: TODAY,
    )
    cls = type("G", (FakeGarmin,), {})
    install(cls, cache)
    return cls(), cache, now


def test_policy_ttls():
    p = CachePolicy(settle_days=3, history_ttl_days=90, activity_ttl_days=30, recent_ttl_seconds=300)
    assert p.ttl_for("download_activity", {"activity_id": 1}, TODAY) == FOREVER
    assert p.ttl_for("get_activity_splits", {"activity_id": 1}, TODAY) == 30 * DAY
    assert p.ttl_for("get_sleep_data", {"cdate": "2026-11-28"}, TODAY) == 90 * DAY
    assert p.ttl_for("get_sleep_data", {"cdate": "2026-11-29"}, TODAY) == 300
    assert p.ttl_for("get_sleep_data", {"cdate": dt.date(2026, 1, 1)}, TODAY) == 90 * DAY
    # A range is only history if its newest date has settled.
    assert p.ttl_for("get_stats_range", {"startdate": "2026-01-01", "enddate": "2026-12-01"}, TODAY) == 300
    # Paging offsets named start/end are not dates.
    assert p.ttl_for("get_activities", {"start": 0, "limit": 20}, TODAY) == 300


def test_old_day_is_cached(env):
    g, cache, now = env
    assert g.get_sleep_data("2026-01-01") == {"date": "2026-01-01", "score": 80}
    assert g.get_sleep_data(cdate="2026-01-01") == {"date": "2026-01-01", "score": 80}
    assert g.calls == [("sleep", "2026-01-01")]
    now[0] += 89 * DAY
    g.get_sleep_data("2026-01-01")
    assert len(g.calls) == 1
    now[0] += 2 * DAY
    g.get_sleep_data("2026-01-01")
    assert len(g.calls) == 2


def test_recent_day_short_ttl(env):
    g, _, now = env
    g.get_sleep_data("2026-12-01")
    g.get_sleep_data("2026-12-01")
    assert len(g.calls) == 1
    now[0] += 301
    g.get_sleep_data("2026-12-01")
    assert len(g.calls) == 2


def test_fit_download_permanent_and_enum_args(env):
    g, _, now = env
    assert g.download_activity(42, dl_fmt=Fmt.ORIGINAL) == b"FIT42"
    now[0] += 10_000 * DAY
    assert g.download_activity(42) == b"FIT42"
    assert len(g.calls) == 1
    g.download_activity(43)
    assert len(g.calls) == 2


def test_errors_not_cached(env):
    g, _, _ = env
    for _ in range(2):
        with pytest.raises(RuntimeError):
            g.get_boom("2026-01-01")
    assert len(g.calls) == 2


def test_empty_result_short_ttl(env):
    g, _, now = env
    g.get_hydration_data("2026-01-01")
    g.get_hydration_data("2026-01-01")
    assert len(g.calls) == 1
    now[0] += 301
    g.get_hydration_data("2026-01-01")
    assert len(g.calls) == 2


def test_writes_not_wrapped(env):
    g, _, _ = env
    g.upload_activity("a.fit")
    g.upload_activity("a.fit")
    assert len(g.calls) == 2


def test_install_idempotent(env):
    g, cache, _ = env
    assert install(type(g), cache) == []


def test_size_cap_evicts_lru(tmp_path):
    now = [0.0]
    cache = ResponseCache(str(tmp_path / "c.sqlite3"), 3000, CachePolicy(),
                          clock=lambda: now[0], today=lambda: TODAY)
    for i in range(5):
        now[0] += 1
        cache.put(f"k{i}", "m", b"x" * 1000, FOREVER)
    assert cache.stats()["bytes"] <= 3000
    assert cache.get("k4")[0] and not cache.get("k0")[0]


def test_persists_across_instances(tmp_path):
    path = str(tmp_path / "c.sqlite3")
    a = ResponseCache(path, 10**6, CachePolicy(), today=lambda: TODAY)
    a.put("k", "m", {"x": 1}, FOREVER)
    b = ResponseCache(path, 10**6, CachePolicy(), today=lambda: TODAY)
    assert b.get("k") == (True, {"x": 1})


def test_real_garmin_class_wraps_reads_only(tmp_path):
    garminconnect = pytest.importorskip("garminconnect")
    cls = type("G", (garminconnect.Garmin,), {})
    cache = ResponseCache(str(tmp_path / "c.sqlite3"), 10**6, CachePolicy())
    wrapped = install(cls, cache)
    assert "download_activity" in wrapped and "get_sleep_data" in wrapped
    assert all(n.startswith(("get_", "download_", "count_", "search_")) for n in wrapped)
    assert not any(n.startswith(("upload_", "add_", "delete_", "set_", "create_")) for n in wrapped)
