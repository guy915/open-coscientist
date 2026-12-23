from __future__ import annotations

from co_scientist.orchestration.repository import events
from co_scientist.platform.db import runs


def test_an_old_report_event_is_listed_without_its_report_copy(isolated_db: str) -> None:
    run_id = runs.create_run(
        "Study report events",
        "standard",
        "engine",
        {},
        options=runs.RunCreateOptions(db_path=isolated_db),
    ).id
    events.append_event(
        run_id,
        "report",
        {"report_id": "r1", "idea_count": 4, "sections": ["x" * 200_000]},
        db_path=isolated_db,
    )
    events.append_event(run_id, "status", {"status": "completed"}, db_path=isolated_db)

    report, status = events.list_events(run_id, db_path=isolated_db)
    assert report["payload"] == {"report_id": "r1", "idea_count": 4, "activity": "other"}
    assert status["payload"]["status"] == "completed"
