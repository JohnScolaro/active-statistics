"""
Tests for download_data handling Strava's ObjectNotFound (404) error.

Regression for the Sentry error:
  ObjectNotFound: Not Found: Record Not Found:
  [{'resource': 'Upload', 'field': 'id', 'code': 'invalid'}]

Strava's GET /athlete/activities can return 404 for an entire page when just one
activity on that page is corrupted server-side. ResilientActivityFetcher bisects
the failing page down to smaller chunks (or MIN_RESOLUTION), skips the
unreadable ones, and continues fetching all remaining activities.
"""

import asyncio
import datetime as dt
from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from stravalib.exc import ObjectNotFound

from backend.main import data_status, download_data
from backend.utils.dynamodb import DownloadStatusItem
from backend.utils.strava import ResilientActivityFetcher

ERROR_MSG = (
    "Not Found: Record Not Found: "
    "[{'resource': 'Upload', 'field': 'id', 'code': 'invalid'}]"
)


class FakeStravaProtocol:
    """Simulates GET /athlete/activities with page/per_page and bad activities."""

    def __init__(self, num_activities: int, bad_ids: set[int]):
        # Activities are returned newest-first, with ids 1000..1000+num-1.
        self.activities = [
            {"id": 1000 + i, "name": f"Activity {1000 + i}"}
            for i in range(num_activities)
        ]
        self.bad_ids = bad_ids
        self.calls: list[tuple[int, int]] = []

    def get(self, url: str, check_for_errors: bool = True, **kwargs):
        assert url == "/athlete/activities"
        assert check_for_errors
        page = kwargs["page"]
        per_page = kwargs["per_page"]
        start = (page - 1) * per_page
        chunk = self.activities[start : start + per_page]
        self.calls.append((start, per_page))
        if any(activity["id"] in self.bad_ids for activity in chunk):
            raise ObjectNotFound(ERROR_MSG)
        return [dict(activity) for activity in chunk]


@contextmanager
def _patched_download(protocol: FakeStravaProtocol, min_resolution: int = 1):
    """Patch download_data's dependencies, pinning min_resolution for determinism."""
    client = MagicMock()
    client.protocol = protocol

    mock_get_athlete_id = MagicMock(return_value=12345)
    mock_get_user_data_row = MagicMock()
    mock_get_user_data_row.return_value.access_token = "valid_access_token"
    mock_save_status = MagicMock()
    mock_save_activities = MagicMock()

    with (
        patch("backend.main.Client", return_value=client),
        patch(
            "backend.main.ResilientActivityFetcher",
            partial(ResilientActivityFetcher, min_resolution=min_resolution),
        ),
        patch("backend.main.save_summary_activities_to_s3", mock_save_activities),
        patch("backend.main.save_download_status_to_dynamo", mock_save_status),
        patch("backend.main.get_athlete_id_from_session_token", mock_get_athlete_id),
        patch("backend.main.get_user_data_row_for_athlete", mock_get_user_data_row),
    ):
        yield mock_save_status, mock_save_activities


def _status_messages(mock_save_status) -> list[str]:
    return [
        call.kwargs.get("status", call.args[3] if len(call.args) > 3 else "")
        for call in mock_save_status.call_args_list
    ]


def test_download_data_skips_single_bad_activity_and_continues():
    """Activity at offset 350 (in page 200-400) breaks; 351-551+ are still fetched."""
    num_activities = 550
    bad_id = 1000 + 350
    protocol = FakeStravaProtocol(num_activities, {bad_id})

    with _patched_download(protocol) as (mock_save_status, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == num_activities - 1
    saved_ids = {activity.id for activity in saved_activities}
    assert bad_id not in saved_ids
    assert 1000 + 351 in saved_ids
    assert 1000 + 549 in saved_ids

    # Status messages report accurate counts, including the skipped activity.
    status_messages = _status_messages(mock_save_status)
    note = "(1 activity could not be downloaded from Strava.)"
    assert f"All 549 activities downloaded. {note}" in status_messages
    assert f"All 549 activities saved to s3. {note}" in status_messages


def test_download_data_skips_multiple_bad_activities_across_pages():
    """Bad activities in different pages are all skipped; the rest are fetched."""
    num_activities = 450
    bad_ids = {1000 + 50, 1000 + 250, 1000 + 399}
    protocol = FakeStravaProtocol(num_activities, bad_ids)

    with _patched_download(protocol) as (_, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == num_activities - len(bad_ids)
    assert not ({a.id for a in saved_activities} & bad_ids)


def test_download_data_skips_two_consecutive_bad_activities():
    """Two adjacent bad activities (offsets 350 and 351) are both isolated."""
    num_activities = 550
    bad_ids = {1000 + 350, 1000 + 351}
    protocol = FakeStravaProtocol(num_activities, bad_ids)

    with _patched_download(protocol) as (_, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == num_activities - len(bad_ids)
    saved_ids = {activity.id for activity in saved_activities}
    assert not (saved_ids & bad_ids)
    assert 1000 + 349 in saved_ids
    assert 1000 + 352 in saved_ids
    assert 1000 + 549 in saved_ids


def test_download_data_skips_two_bad_activities_with_good_one_between():
    """Bad activities at offsets 350 and 352 with a good activity at 351."""
    num_activities = 550
    bad_ids = {1000 + 350, 1000 + 352}
    protocol = FakeStravaProtocol(num_activities, bad_ids)

    with _patched_download(protocol) as (_, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == num_activities - len(bad_ids)
    saved_ids = {activity.id for activity in saved_activities}
    assert not (saved_ids & bad_ids)
    assert 1000 + 351 in saved_ids
    assert 1000 + 353 in saved_ids
    assert 1000 + 549 in saved_ids


def test_download_data_skips_cluster_of_bad_activities_across_page_boundary():
    """A cluster of bad activities spanning the 200-activity page boundary."""
    num_activities = 450
    bad_ids = {1000 + offset for offset in (198, 199, 200, 201)}
    protocol = FakeStravaProtocol(num_activities, bad_ids)

    with _patched_download(protocol) as (_, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == num_activities - len(bad_ids)
    saved_ids = {activity.id for activity in saved_activities}
    assert not (saved_ids & bad_ids)
    assert 1000 + 197 in saved_ids
    assert 1000 + 202 in saved_ids
    assert 1000 + 449 in saved_ids


def test_download_data_with_no_errors_fetches_everything():
    """Normal case: every activity is returned, no partial status message."""
    num_activities = 450
    protocol = FakeStravaProtocol(num_activities, set())

    with _patched_download(protocol) as (mock_save_status, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == num_activities
    assert all(
        "could not be downloaded from Strava" not in msg
        for msg in _status_messages(mock_save_status)
    )


def test_download_data_degrades_gracefully_when_all_activities_unreadable():
    """If Strava 404s for everything, no crash and skip count is reported."""
    protocol = FakeStravaProtocol(50, set(range(1000, 1050)))

    with _patched_download(protocol) as (mock_save_status, mock_save_activities):
        download_data(session_token="dummy_session_token")

    saved_activities = mock_save_activities.call_args.args[2]
    assert len(saved_activities) == 0
    assert any(
        "could not be downloaded from Strava" in msg
        for msg in _status_messages(mock_save_status)
    )


def test_data_status_surfaces_partial_download_message_to_frontend():
    """data_status returns the saved status (not a generic 'Data downloaded.')."""
    status_item = DownloadStatusItem(
        athlete_id=12345,
        last_download_time=dt.datetime.now(dt.timezone.utc),
        status=(
            "All 549 activities saved to s3. "
            "(1 activity could not be downloaded from Strava.)"
        ),
        ttl=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7),
        error=False,
        complete=True,
    )
    request = SimpleNamespace(cookies={"session_token": "dummy_session_token"})

    with (
        patch("backend.main.get_athlete_id_from_session_token", return_value=12345),
        patch(
            "backend.main.get_download_status_item_from_dynamo",
            return_value=status_item,
        ),
    ):
        response = asyncio.run(data_status(request, MagicMock()))

    assert response["downloaded"] is True
    assert response["message"] == status_item.status


def test_min_resolution_skips_whole_chunk_with_fewer_requests():
    """MIN_RESOLUTION=10 skips the failing 10-activity chunk instead of bisecting."""
    protocol = FakeStravaProtocol(550, {1000 + 350})
    client = MagicMock()
    client.protocol = protocol
    fetcher = ResilientActivityFetcher(client, min_resolution=10)

    activities = list(fetcher.iter_activities())

    assert len(activities) == 540
    assert fetcher.skipped == 10
    saved_ids = {activity.id for activity in activities}
    assert not (saved_ids & {1000 + i for i in range(350, 360)})
    assert 1000 + 349 in saved_ids
    assert 1000 + 360 in saved_ids
    assert 1000 + 549 in saved_ids
    assert len(protocol.calls) <= 12


def test_recovery_request_budget_caps_api_calls():
    """A tight recovery budget stops bisecting and skips a block cleanly."""
    protocol = FakeStravaProtocol(550, {1000 + 350})
    client = MagicMock()
    client.protocol = protocol
    fetcher = ResilientActivityFetcher(client, max_recovery_requests=5)

    activities = list(fetcher.iter_activities())

    assert fetcher.recovery_requests <= 5
    assert fetcher.skipped > 0
    assert 1000 + 400 in {activity.id for activity in activities}
    assert 1000 + 549 in {activity.id for activity in activities}
