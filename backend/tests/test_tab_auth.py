"""Tests for authentication on dynamically registered tab routes."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from stravalib.model import DetailedActivity

from backend.main import app
from backend.tabs.tabs import Tab
from backend.utils.environment_variables import EnvironmentVariableManager


def test_tab_routes_return_401_without_session_token():
    """Tab routes must reject unauthenticated requests cleanly, not raise KeyError."""
    tab_paths = [
        route.path
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/data/")
    ]
    assert tab_paths, "Expected dynamically registered tab routes"

    client = TestClient(app)
    for path in tab_paths:
        response = client.get(path)
        assert response.status_code == 401, f"{path} did not return 401"
        assert response.json() == {"detail": "Unauthorized"}


class _DummyTab(Tab):
    def get_type(self) -> str:
        return "table"

    def generate_and_return_tab_data(
        self,
        activity_iterator: Iterator[DetailedActivity],
        evm: EnvironmentVariableManager,
        athlete_id: int,
    ) -> Any:
        return {"athlete_id": athlete_id}


def test_tab_route_works_with_session_token():
    """Authenticated requests still reach the tab's data hook."""
    tab_app = FastAPI()
    _DummyTab(name="Dummy Tab", detailed=False).generate_and_register_route(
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
        response = client.get("/api/data/dummy_tab")

    assert response.status_code == 200
    assert response.json() == {
        "key": "dummy_tab",
        "type": "_DummyTab",
        "status": "Success",
        "tab_data": {"athlete_id": 12345},
    }
