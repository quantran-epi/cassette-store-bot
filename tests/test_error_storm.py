"""Owner rule: a lasting outage is ONE incident, not a line per dropped connection."""

import json

import pytest

from src.services import incident
from src.services.error_storm import ErrorStorm


@pytest.fixture
def fake_clock():
    state = {"t": 0.0}

    def clock() -> float:
        return state["t"]

    clock.advance = lambda s: state.__setitem__("t", state["t"] + s)
    return clock


@pytest.fixture
def log_path(tmp_path, monkeypatch):
    path = tmp_path / "incidents.jsonl"
    monkeypatch.setattr(incident, "INCIDENT_LOG", path)
    return path


def _storm(clock, **kw):
    return ErrorStorm("network_degraded", clock=clock, **kw)


def test_below_threshold_files_nothing(fake_clock):
    storm = _storm(fake_clock)
    for _ in range(4):  # threshold is 5
        assert storm.note("NetworkError") is None
        fake_clock.advance(10)
    assert not storm.open


def test_crossing_threshold_files_exactly_one_incident(fake_clock):
    storm = _storm(fake_clock)
    entries = [storm.note("NetworkError") for _ in range(5)]
    fake_clock.advance(10)
    for _ in range(5):
        entries.append(storm.note("NetworkError"))
        fake_clock.advance(10)

    filed = [e for e in entries if e]
    assert len(filed) == 1
    assert filed[0]["stage"] == "network_degraded"
    assert filed[0]["repeats"] == 5 or filed[0]["repeats"] >= 5
    assert filed[0]["resolved"] is False


def test_double_the_threshold_in_one_window_is_still_one_incident(fake_clock):
    storm = _storm(fake_clock)
    filed = [e for e in (storm.note("NetworkError") for _ in range(10)) if e]
    assert len(filed) == 1


def test_dedupe_window_suppresses_a_second_incident(fake_clock):
    storm = _storm(fake_clock)
    for _ in range(5):
        storm.note("NetworkError")
    storm.poll = lambda: None  # pretend the recovery watcher has not run yet

    # Force the tracker closed, then storm again inside the 15-minute dedupe window.
    storm._opened_at = None
    fake_clock.advance(60)
    filed = [e for e in (storm.note("NetworkError") for _ in range(6)) if e]
    assert filed == []


def test_recovery_writes_one_resolved_line_with_duration_and_total(fake_clock):
    storm = _storm(fake_clock)
    for _ in range(7):
        storm.note("NetworkError")
        fake_clock.advance(10)

    assert storm.poll() is None  # still failing, or just stopped seconds ago
    fake_clock.advance(200)  # quiet longer than quiet=120s
    entry = storm.poll()

    assert entry is not None
    assert entry["stage"] == "resolved"
    assert entry["resolves_stage"] == "network_degraded"
    assert entry["total_errors"] == 7
    assert entry["duration_seconds"] > 0
    assert not storm.open
    assert storm.poll() is None  # only once


def test_storm_entries_land_in_the_incident_log(fake_clock, log_path):
    storm = _storm(fake_clock)
    for _ in range(5):
        entry = storm.note("NetworkError")
        if entry:
            incident.append_incident_entry(entry)
    fake_clock.advance(400)
    resolved = storm.poll()
    incident.append_incident_entry(resolved)

    stages = [json.loads(line)["stage"] for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert stages == ["network_degraded", "resolved"]


def test_logic_errors_open_immediately_then_fold(fake_clock):
    storm = ErrorStorm("unhandled_update", clock=fake_clock, open_on_first=True)
    first = storm.note("ValueError: bad draft")
    assert first is not None
    assert first["repeats"] == 1

    fake_clock.advance(5)
    assert storm.note("ValueError: bad draft") is None
    assert storm.count == 2


def test_bump_open_incident_updates_counter_without_a_new_line(fake_clock, log_path):
    storm = ErrorStorm("unhandled_update", clock=fake_clock, open_on_first=True)
    incident.append_incident_entry(storm.note("ValueError: bad draft"))
    for _ in range(3):
        storm.note("ValueError: bad draft")
    incident.bump_open_incident("unhandled_update", storm.count)

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["repeats"] == 4
