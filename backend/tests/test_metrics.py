"""Tests for basic per-route metric emission via HTTP middleware."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import app


def _metric_patches():
    return (
        patch("backend.main.sentry_sdk.metrics.count"),
        patch("backend.main.sentry_sdk.metrics.distribution"),
    )


def test_metrics_emitted_for_route():
    """Every route hit emits a request count and latency distribution."""
    count_patch, distribution_patch = _metric_patches()
    with count_patch as mock_count, distribution_patch as mock_distribution:
        response = TestClient(app).get("/api/example_chart_data")

    assert response.status_code == 200
    mock_count.assert_called_once()
    assert mock_count.call_args.args == ("api.request", 1)

    attributes = mock_count.call_args.kwargs["attributes"]
    assert attributes == {
        "route": "/api/example_chart_data",
        "method": "GET",
        "status_code": 200,
    }

    mock_distribution.assert_called_once()
    assert mock_distribution.call_args.args[0] == "api.request.duration"
    assert mock_distribution.call_args.args[1] >= 0
    assert mock_distribution.call_args.kwargs["unit"] == "millisecond"
    assert mock_distribution.call_args.kwargs["attributes"] == attributes


def test_metrics_emitted_for_unmatched_route():
    """404s are also counted, with a low-cardinality 'unmatched' route label."""
    count_patch, distribution_patch = _metric_patches()
    with count_patch as mock_count, distribution_patch as mock_distribution:
        response = TestClient(app).get("/api/does_not_exist")

    assert response.status_code == 404
    mock_count.assert_called_once_with(
        "api.request",
        1,
        attributes={
            "route": "unmatched",
            "method": "GET",
            "status_code": 404,
        },
    )
    assert mock_distribution.call_args.kwargs["attributes"]["status_code"] == 404


def test_metrics_emitted_when_route_raises():
    """Metrics are still emitted with a 500 status when a route raises."""
    count_patch, distribution_patch = _metric_patches()
    with count_patch as mock_count, distribution_patch as mock_distribution:
        response = TestClient(app, raise_server_exceptions=False).get("/api/test_2")

    assert response.status_code == 500
    mock_count.assert_called_once_with(
        "api.request",
        1,
        attributes={
            "route": "/api/test_2",
            "method": "GET",
            "status_code": 500,
        },
    )
    assert mock_distribution.call_args.kwargs["attributes"]["status_code"] == 500
