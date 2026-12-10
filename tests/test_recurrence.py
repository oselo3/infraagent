"""Regression tests for check_recurring_failure's time window.

The window argument was accepted and ignored for the life of the project, so
recurrence counts accumulated over the entire audit log and reached 2,022 in
the July 2026 session. These tests exist so that cannot silently return.
"""
import sys, pathlib
from datetime import datetime, timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "agent"))
import tools


def _write_log(tmp, entries):
    """entries: list of (minutes_ago, failure_mode, suffix_format)."""
    now = datetime.utcnow()
    lines = []
    for mins, mode, fmt in entries:
        stamp = now - timedelta(minutes=mins)
        ts = stamp.strftime("%Y-%m-%dT%H:%M:%SZ") if fmt == "Z" else stamp.isoformat()
        lines.append(f"{ts} | {mode} | EXECUTED: something | SUCCESS | reason\n")
    tmp.write_text("".join(lines))
    tools.AUDIT_LOG = str(tmp)


def test_window_excludes_old_entries(tmp_path):
    log = tmp_path / "audit.log"
    _write_log(log, [(m, "FM-02", "Z") for m in (1, 5, 10, 30, 45)]
                  + [(m, "FM-02", "Z") for m in (120, 180, 240)])
    assert tools.check_recurring_failure("FM-02", window_minutes=60)["occurrences"] == 5
    assert tools.check_recurring_failure("FM-02", window_minutes=300)["occurrences"] == 8


def test_both_timestamp_formats_parse(tmp_path):
    """Playbooks write `...Z`; the agent writes bare isoformat. Both must count."""
    log = tmp_path / "audit.log"
    _write_log(log, [(5, "FM-01", "Z"), (6, "FM-01", "iso"), (500, "FM-01", "iso")])
    assert tools.check_recurring_failure("FM-01", window_minutes=60)["occurrences"] == 2


def test_other_modes_not_counted(tmp_path):
    log = tmp_path / "audit.log"
    _write_log(log, [(1, "FM-01", "Z"), (2, "FM-03", "Z")])
    r = tools.check_recurring_failure("FM-04", window_minutes=60)
    assert r["occurrences"] == 0 and r["escalate"] is False


def test_escalates_at_two(tmp_path):
    log = tmp_path / "audit.log"
    _write_log(log, [(1, "FM-02", "Z")])
    assert tools.check_recurring_failure("FM-02", 60)["escalate"] is False
    _write_log(log, [(1, "FM-02", "Z"), (2, "FM-02", "Z")])
    assert tools.check_recurring_failure("FM-02", 60)["escalate"] is True


def test_malformed_lines_are_skipped(tmp_path):
    log = tmp_path / "audit.log"
    log.write_text("garbage\n"
                   "not-a-date | FM-02 | x | y | z\n"
                   f"{datetime.utcnow().isoformat()} | FM-02 | x | y | z\n")
    tools.AUDIT_LOG = str(log)
    assert tools.check_recurring_failure("FM-02", 60)["occurrences"] == 1


def test_missing_log_is_not_fatal(tmp_path):
    tools.AUDIT_LOG = str(tmp_path / "nope.log")
    assert tools.check_recurring_failure("FM-02", 60)["occurrences"] == 0


if __name__ == "__main__":
    import tempfile, traceback
    fails = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_"):
            continue
        with tempfile.TemporaryDirectory() as d:
            try:
                fn(pathlib.Path(d)); print(f"  PASS  {name}")
            except Exception:
                fails += 1; print(f"  FAIL  {name}"); traceback.print_exc()
    print("ALL PASS" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)
