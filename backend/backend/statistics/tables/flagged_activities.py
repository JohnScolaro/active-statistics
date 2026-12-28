from typing import Iterator

import pandas as pd
from stravalib.model import SummaryActivity

from backend.statistics.utils.strava_links import get_activity_url, get_link


def flagged_activities_table(activities: Iterator[SummaryActivity]) -> pd.DataFrame:
    flagged_activities = [
        activity
        for activity in activities
        if activity.flagged and activity.id is not None
    ]

    activity_names = [activity.name for activity in flagged_activities]
    activity_links = [
        get_link(get_activity_url(activity.id))
        for activity in flagged_activities
        if activity.id is not None
    ]

    return pd.DataFrame(
        {"Activity Names": activity_names, "Activity Links": activity_links}
    )
