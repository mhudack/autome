"""Weekly habits on a rolling 7 days (HUD-481). Pure: no database, no imports
from the app, so the API and the MCP server share one copy.

A habit set to "N times a week" used to be judged Monday to Sunday, so the
count reset every Monday and a day after four active days read as unmet. Now
a day meets the target when the 7 days ending on it hold at least N.
"""

from datetime import date, timedelta
from typing import Mapping, Union

WINDOW_DAYS = 7

DateKey = Union[date, str]


def by_date(completions: Mapping[DateKey, int]) -> dict:
    """Completions keyed by `date`. SQLite hands dates back as ISO strings."""
    out: dict = {}
    for d, count in completions.items():
        key = date.fromisoformat(d[:10]) if isinstance(d, str) else d
        out[key] = out.get(key, 0) + (count or 0)
    return out


def rolling_count(completions: Mapping[date, int], day: date) -> int:
    """Completions in the 7 days ending on `day`, inclusive."""
    return sum(completions.get(day - timedelta(days=i), 0) for i in range(WINDOW_DAYS))


def weekly_streak(completions: Mapping[DateKey, int], target: int, today: date) -> tuple[int, int]:
    """(current, best) streak in days for an "N times a week" habit.

    A day counts when its trailing 7 days hold at least `target`. The current
    streak runs back from today; today not counting yet doesn't break it, the
    same allowance daily habits get. Best is the longest run in the data.
    """
    done = by_date(completions)
    if not done or not target or target <= 0:
        return 0, 0

    def met(day: date) -> bool:
        return rolling_count(done, day) >= target

    day = today if met(today) else today - timedelta(days=1)
    current = 0
    while met(day):
        current += 1
        day -= timedelta(days=1)

    best = run = 0
    day = min(done)
    while day <= today:
        run = run + 1 if met(day) else 0
        best = max(best, run)
        day += timedelta(days=1)

    return current, max(best, current)
