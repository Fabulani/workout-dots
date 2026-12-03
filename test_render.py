import os
from datetime import date, timedelta

os.environ.setdefault("DB_PATH", ":memory:")

from bot import DONE, LATER, MISS, db, mark_sent, missed_days, render_month, render_week, was_sent  # noqa: E402

PPL = [("Yasmina", {"2026-12-01", "2026-12-02"}), ("Alex", {"2026-11-30"})]
NOW = date(2026, 12, 3)  # Thursday


def test_week_row():
    out = render_week(PPL, NOW)
    assert f"Yasmina {MISS} {DONE} {DONE} {MISS} {LATER} {LATER} {LATER}  2" in out
    assert f"Alex    {DONE} {MISS} {MISS} {MISS} {LATER} {LATER} {LATER}  1" in out


def test_month_side_by_side():
    out = render_month(PPL, NOW)
    assert "Yasmina   Alex" in out
    # Mon 30 Nov is outside December, so it renders blank
    assert f" {DONE}{DONE}{MISS}{LATER}{LATER}{LATER}    {MISS}{MISS}{MISS}{LATER}{LATER}{LATER}" in out
    assert "2/31" in out and "Σ 2" in out


def test_mark_sent_idempotent():
    assert not was_sent(1, NOW)
    mark_sent(1, NOW)
    mark_sent(1, NOW)
    assert was_sent(1, NOW)


def test_missed_days():
    uid = 99
    assert missed_days(uid, NOW) == [date(2026, 11, 26) + timedelta(i) for i in range(7)]
    db.execute("INSERT INTO checkins VALUES(?,?)", (uid, "2026-12-01"))
    db.commit()
    out = missed_days(uid, NOW)
    assert len(out) == 6 and date(2026, 12, 1) not in out and out[0] == date(2026, 11, 26)
    assert NOW not in out  # today is never offered
