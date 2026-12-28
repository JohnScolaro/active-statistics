"""Tests that tab errors are reported to Sentry with useful context."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from stravalib.model import DetailedActivity

from backend.exceptions import UserVisibleError
from backend.tabs.tabs import Tab
from backend.utils.environment_variables import EnvironmentVariableManager


class _FailingTab(Tab):
    def __init__(self, name: str, error: Exception):
        super().__init__(name=name, detailed=False)
        self.error = error

    def get_type(self) -> str:
        return "plot"

    def generate_and_return_tab_data(
        self,
        activity_iterator: Iterator[DetailedActivity],
        evm: EnvironmentVariableManager,
        athlete_id: int,
    ) -> Any:
        raise self.error


def _run_failing_tab(error: Exception) -> dict[str, Any]:
    tab_app = FastAPI()
    _FailingTab(name="Pace Timeline", error=error).generate_and_register_route(
        tab_app, MagicMock(), MagicMock(), MagicMock()
    )

    user_row = MagicMock(athlete_id=12345)
    with (
        patch(
            "backend.tabs.tabs.get_user_data_row_for_athlete",
            return_value=user_row,
        ),
        patch("backend.tabs.tabs.get_summary_activities_from_s3", return_value=[]),
    ):
        client = TestClient(tab_app, cookies={"session_token": "valid"})
        response = client.get("/api/data/pace_timeline")
        assert response.status_code == 200
        return response.json()


def test_tab_exception_reported_to_sentry():
    """Unexpected tab errors are captured in Sentry with tab and athlete context."""
    error = AttributeError("'NoneType' object has no attribute 'root'")
    mock_scope = MagicMock()
    mock_scope_cm = MagicMock()
    mock_scope_cm.__enter__.return_value = mock_scope

    with (
        patch("backend.tabs.tabs.sentry_sdk.new_scope", return_value=mock_scope_cm),
        patch("backend.tabs.tabs.sentry_sdk.capture_exception") as mock_capture,
    ):
        body = _run_failing_tab(error)

    assert body["status"] == "Failure"
    assert "message" not in body
    mock_scope.set_tag.assert_called_once_with("tab", "pace_timeline")
    mock_scope.set_extra.assert_called_once_with("athlete_id", 12345)
    mock_capture.assert_called_once_with(error)


def test_user_visible_error_reported_and_message_returned():
    """UserVisibleError is captured in Sentry and its message is surfaced."""
    error = UserVisibleError("No data, so can't generate this plot.")
    with (
        patch("backend.tabs.tabs.sentry_sdk.new_scope"),
        patch("backend.tabs.tabs.sentry_sdk.capture_exception") as mock_capture,
    ):
        body = _run_failing_tab(error)

    assert body["status"] == "Failure"
    assert body["message"] == "No data, so can't generate this plot."
    mock_capture.assert_called_once_with(error)
