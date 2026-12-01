import pytest

from backend.utils.scopes import has_required_scopes


@pytest.mark.parametrize(
    "scope",
    [
        # Legacy comma-delimited format.
        "read,activity:read",
        "activity:read,read",
        # New space-delimited format introduced by Strava in April 2026.
        "read activity:read",
        "activity:read read",
        "read  activity:read",
    ],
)
def test_has_required_scopes_accepts_supported_formats(scope: str):
    assert has_required_scopes(scope)


@pytest.mark.parametrize(
    "scope",
    [
        None,
        "",
        "read",
        "activity:read",
        "read,activity:write",
    ],
)
def test_has_required_scopes_rejects_missing_scopes(scope: str | None):
    assert not has_required_scopes(scope)
