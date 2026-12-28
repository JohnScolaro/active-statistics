"""
Helpers for interacting with the Strava API.

This is an almost entirely AI generated file. It purpose is to help me handle an issue
where if I download a chunk of 200 activities, and a single one of those activities is
corrupted, then we get a 404 error. This handles the 404, and attempts to download
smaller chunks to get valid activities around the corrupt one.
"""

import logging
from collections.abc import Iterator

from stravalib.client import Client
from stravalib.exc import ObjectNotFound
from stravalib.model import SummaryActivity

logger = logging.getLogger(__name__)

# Strava's default (and maximum) page size for GET /athlete/activities.
ACTIVITY_PAGE_SIZE = 200

# Smallest failing chunk we bother bisecting further. If a chunk of this size
# returns 404, we skip the entire chunk instead of narrowing down to individual
# activities. For example, if it's set to 10, we skip 9 extra good activities per
# bad chunk). Must be one of the chunk sizes in _PAGE_SPLIT_FACTORS or 1.
MIN_RESOLUTION = 10

# Hard cap on API calls spent recovering from 404s across the whole download.
# Strava's rate limit is 100 requests / 15 minutes; leaving ~25 headroom for
# normal pagination keeps recovery from exhausting it (and from sleeping inside
# a Lambda). ~17 calls per isolated bad activity, so this handles ~4 bads fully
# and then degrades to skipping whole failing chunks.
MAX_RECOVERY_REQUESTS = 50

# Split factors used to narrow down a failing page into smaller aligned chunks.
# Every resulting page size is a divisor of 200, so start_offset stays aligned
# with Strava's 1-based `page` parameter (page = start_offset / page_size + 1).
_PAGE_SPLIT_FACTORS: dict[int, int] = {
    200: 2,  # -> 100
    100: 2,  # -> 50
    50: 5,  # -> 10
    10: 5,  # -> 2
    2: 2,  # -> 1
}


class ResilientActivityFetcher:
    """Fetches an athlete's activities, skipping individual corrupted activities.

    Strava's GET /athlete/activities can return 404 "Record Not Found" for an
    entire page if just one activity on that page is corrupted server-side
    (e.g. "resource: Upload, field: id, code: invalid"). Instead of aborting the
    whole download, we bisect the failing page into smaller chunks until we
    isolate the offending activity/activities (or reach MIN_RESOLUTION), skip
    them, and continue fetching the rest of the athlete's activities.

    Recovery work is bounded by MAX_RECOVERY_REQUESTS so we cannot exhaust
    Strava's rate limits while working around their bug.
    """

    def __init__(
        self,
        client: Client,
        min_resolution: int = MIN_RESOLUTION,
        max_recovery_requests: int = MAX_RECOVERY_REQUESTS,
    ):
        self.client = client
        self.min_resolution = min_resolution
        self.max_recovery_requests = max_recovery_requests
        self.skipped = 0
        self.recovery_requests = 0

    def _fetch_chunk(
        self, start_offset: int, page_size: int
    ) -> list[SummaryActivity] | None:
        """Fetch activities at offsets [start_offset, start_offset + page_size).

        Returns None if Strava returns 404 for the chunk.
        """
        assert start_offset % page_size == 0
        page = start_offset // page_size + 1
        try:
            raw_results = self.client.protocol.get(
                "/athlete/activities", page=page, per_page=page_size
            )
        except ObjectNotFound:
            return None
        return [
            SummaryActivity.model_validate({**raw, "bound_client": self.client})
            for raw in raw_results
        ]

    def _skip_chunk(self, start_offset: int, page_size: int, reason: str) -> None:
        self.skipped += page_size
        logger.warning(
            "Skipping chunk of %d activities at offset %d (%s).",
            page_size,
            start_offset,
            reason,
        )

    def iter_activities(self) -> Iterator[SummaryActivity]:
        """Yield all activities (newest first), skipping unreadable ones."""
        offset = 0
        while True:
            batch = self._fetch_chunk(offset, ACTIVITY_PAGE_SIZE)
            if batch is not None:
                yield from batch
                # A short page means we've reached the end of the athlete's activities.
                if len(batch) < ACTIVITY_PAGE_SIZE:
                    return
            else:
                # Count the failed base-page request against the recovery budget.
                self.recovery_requests += 1
                yield from self._split_failing_block(offset, ACTIVITY_PAGE_SIZE)
            offset += ACTIVITY_PAGE_SIZE

    def _split_failing_block(
        self, start_offset: int, page_size: int
    ) -> Iterator[SummaryActivity]:
        """Isolate bad activity/activities in a 404ing block and yield the good ones."""
        if page_size <= self.min_resolution:
            self._skip_chunk(start_offset, page_size, "minimum resolution reached")
            return

        if self.recovery_requests >= self.max_recovery_requests:
            self._skip_chunk(
                start_offset, page_size, "recovery request budget exhausted"
            )
            return

        factor = _PAGE_SPLIT_FACTORS[page_size]
        sub_size = page_size // factor
        for sub_offset in range(start_offset, start_offset + page_size, sub_size):
            if self.recovery_requests >= self.max_recovery_requests:
                remaining = start_offset + page_size - sub_offset
                self._skip_chunk(
                    sub_offset, remaining, "recovery request budget exhausted"
                )
                return

            self.recovery_requests += 1
            batch = self._fetch_chunk(sub_offset, sub_size)
            if batch is not None:
                yield from batch
            else:
                yield from self._split_failing_block(sub_offset, sub_size)
