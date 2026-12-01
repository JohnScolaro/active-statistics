import re

REQUIRED_SCOPES = {"read", "activity:read"}


def has_required_scopes(scope: str | None) -> bool:
    """Check the scopes Strava granted in the OAuth callback.

    Strava used to return a comma-delimited string (e.g. "read,activity:read"),
    but as of April 2026 returns a space-delimited string (e.g.
    "read activity:read"). Accept either format, in any order.
    """
    if not scope:
        return False
    granted_scopes = set(filter(None, re.split(r"[,\s]+", scope)))
    return REQUIRED_SCOPES.issubset(granted_scopes)
