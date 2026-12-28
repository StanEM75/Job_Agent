from datetime import date

import pytest

from tools.applications.tracker import Tracker


def test_tracker_upsert_and_follow_up(tmp_path):
    t = Tracker(tmp_path / "suivi.csv")
    t.upsert("o1", title="DS", status="prepared")
    t.upsert("o1", status="chosen", cv_version="B")
    assert len(t.rows()) == 1 and t.rows()[0]["cv_version"] == "B"
    t.mark_applied("o1", date(2026, 12, 1))
    assert t.rows()[0]["follow_up_on"] == "2026-12-08"
    assert t.due_follow_ups(date(2026, 12, 7)) == []
    assert len(t.due_follow_ups(date(2026, 12, 8))) == 1


def test_tracker_rejects_unknown_column_and_status(tmp_path):
    t = Tracker(tmp_path / "s.csv")
    with pytest.raises(ValueError):
        t.upsert("o1", cv_text="secret")
    with pytest.raises(ValueError):
        t.upsert("o1", status="ghosted")
