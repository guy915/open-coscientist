from __future__ import annotations

import pytest

from tests._client import make_client

_HEADERS = {"Content-Type": "application/json"}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/runs", rb'{"research_goal": "\ud800"}'),
        ("/api/runs", rb'{"tier": "\ud800"}'),
        ("/api/interviews", rb'{"research_challenge": "\ud83d"}'),
        ("/api/feedback", rb'{"message": "\ud800", "category": "\ud800"}'),
    ],
)
def test_half_a_surrogate_pair_is_bad_input_not_a_server_error(path: str, body: bytes) -> None:
    response = make_client().post(path, content=body, headers=_HEADERS)

    assert response.status_code == 422
    assert "broken character" in response.json()["detail"]


def test_ordinary_validation_errors_keep_their_field_list() -> None:
    response = make_client().post("/api/runs", content=b"{}", headers=_HEADERS)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "research_goal"]


def test_log_cursor_larger_than_sqlite_can_hold_is_refused() -> None:
    response = make_client().get("/api/logs", params={"after_id": 2**63})

    assert response.status_code == 422
