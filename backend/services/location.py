"""Where the user was, and therefore what day it is for him.

The app has always answered "what day is it" with Europe/London. That is
right most of the time and silently wrong exactly when it matters: a dinner
eaten at 7pm in New York is midnight in London, so it lands on tomorrow's
food log, against tomorrow's calorie goal, on tomorrow's diary page.

This module turns raw fixes into the one fact the rest of the app needs — the
IANA zone a given day's boundaries should be computed in — and the rollup
that makes a day readable.

The day-timezone rule
---------------------
**Destination wins after arrival.** An event is filed under the zone that was
in effect *at that moment* — the zone of the most recent fix at or before it.
So on a London→New York day, breakfast at 08:30 BST and dinner at 19:00 EDT
both land on the same calendar date, which is how the day is actually lived
and described.

That means a day can span two zones, and its UTC window is bounded by a
different zone at each end: it starts at midnight in the zone he woke in and
ends at midnight in the zone he went to bed in. A westbound travel day is
genuinely 29 hours long and an eastbound one genuinely 19. Pretending
otherwise is what puts a New York dinner on tomorrow's food log.

`location_days.primary_tz` is the zone at the END of the day — where he ended
up — because that is the one "today" should mean while the day is still
running, and the one tomorrow starts from. `start_tz` records where it began.

A day with no fixes at all carries the last known zone forward rather than
falling back to London, because the traveller who forgot to charge his phone
in Tokyo is still in Tokyo.

Names and weather
-----------------
Turning a coordinate into a town name and asking what the weather was there
both need the network, and neither is allowed anywhere near the paragraph
above: a day boundary has to be decidable when every external service is
down. Both happen only in `rollup_day`, both are cached, and both fail to
None rather than failing the rollup.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt
from typing import Optional

logger = logging.getLogger(__name__)

# The zone used before any location data exists at all. Every other fallback
# prefers a zone that was actually observed.
BOOTSTRAP_TZ = "Europe/London"

# A fix this far off is a cell-tower guess, not a position. Kept in the raw
# table (it is what the phone said) but ignored when deciding a day's zone.
MAX_TRUSTED_ACCURACY_M = 5000

_tz_finder = None


def _finder():
    """The offline timezone shapefile lookup, loaded once.

    Offline on purpose: a network geocoder in the day-boundary path means an
    outage changes what day it is.
    """
    global _tz_finder
    if _tz_finder is None:
        from timezonefinder import TimezoneFinder
        _tz_finder = TimezoneFinder()
    return _tz_finder


def timezone_at(lat: float, lon: float) -> Optional[str]:
    """IANA zone for a coordinate, or None mid-ocean."""
    try:
        return _finder().timezone_at(lat=lat, lng=lon)
    except Exception:
        logger.exception("location: timezone lookup failed for %s,%s", lat, lon)
        return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km."""
    r = 6371.0
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    a = (sin(dlat / 2) ** 2
         + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2)
    return 2 * r * asin(sqrt(a))


# A fix older than this no longer says where he is, only where he last was.
STALE_FIX_HOURS = 36
_stale_warned: set = set()   # warn once per person per process


def _device_zone(conn, user_id, since_utc, not_after_utc):
    """The zone his phone or browser reported (user_time_zones), when it
    reported it after `since_utc` and at or before `not_after_utc`.

    Location tracking can stop (HUD-432: the last fix was Oct 26, in New York,
    and every later day was carried as New York for twelve days after he flew
    home). The app sends the device's zone on every request, so a zone
    reported after the newest fix is newer evidence than the fix. Never
    raises.
    """
    try:
        conn.execute("SAVEPOINT device_zone")
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT tz, updated_at FROM user_time_zones WHERE user_id = %s",
            (user_id,)).fetchone()
        conn.execute("RELEASE SAVEPOINT device_zone")
        if not row or not row["tz"]:
            return None
        at = row["updated_at"]
        if at.tzinfo is not None:
            at = at.astimezone(timezone.utc).replace(tzinfo=None)
        if at > not_after_utc or (since_utc is not None and at <= since_utc):
            return None
        from zoneinfo import ZoneInfo
        ZoneInfo(row["tz"])
        return row["tz"]
    except Exception:
        # Roll back to the savepoint only: the caller may hold uncommitted
        # writes (a rollup), and a whole-connection rollback would drop them.
        try:
            conn.execute("ROLLBACK TO SAVEPOINT device_zone")
        except Exception:
            pass
        return None


def _latest_fix_ts(conn, user_id, before_utc):
    row = conn.execute(
        "SELECT ts_utc FROM location_fixes "
        "WHERE user_id = %s AND ts_utc <= %s "
        "  AND (accuracy_m IS NULL OR accuracy_m <= %s) "
        "ORDER BY ts_utc DESC LIMIT 1",
        (user_id, before_utc, MAX_TRUSTED_ACCURACY_M)).fetchone()
    return row["ts_utc"] if row else None


def _carried_zone(conn, user_id, base, as_of_utc):
    """`base`, unless the device reported a newer zone than the newest fix."""
    fix_ts = _latest_fix_ts(conn, user_id, as_of_utc)
    dev = _device_zone(conn, user_id, fix_ts, as_of_utc)
    if dev and dev != base:
        if user_id not in _stale_warned:
            _stale_warned.add(user_id)
            logger.warning("location: no fix for over %dh (user %s); using the "
                           "device-reported zone %s instead of the carried %s",
                           STALE_FIX_HOURS, user_id, dev, base)
        return dev
    return base


def last_known_tz(conn, user_id: str, before_utc: datetime) -> Optional[str]:
    """The most recent day-tz decided before this moment."""
    row = conn.execute(
        "SELECT primary_tz FROM location_days "
        "WHERE user_id = %s AND primary_tz IS NOT NULL AND day < %s::date "
        "ORDER BY day DESC LIMIT 1",
        (user_id, before_utc.date()),
    ).fetchone()
    return row["primary_tz"] if row else None


def tz_at(conn, user_id: str, ts_utc: datetime) -> str:
    """The zone in effect at a single moment.

    This is the primitive the whole design rests on: the zone of the most
    recent trusted fix at or before `ts_utc`. Everything that asks "what local
    day is this timestamp" should go through here, because that is what makes
    a New York evening a New York evening.
    """
    row = conn.execute(
        "SELECT lat, lon, ts_utc FROM location_fixes "
        "WHERE user_id = %s AND ts_utc <= %s "
        "  AND (accuracy_m IS NULL OR accuracy_m <= %s) "
        "ORDER BY ts_utc DESC LIMIT 1",
        (user_id, ts_utc, MAX_TRUSTED_ACCURACY_M),
    ).fetchone()
    if row:
        tz = timezone_at(row["lat"], row["lon"])
        if tz:
            if row["ts_utc"] < ts_utc - timedelta(hours=STALE_FIX_HOURS):
                return _carried_zone(conn, user_id, tz, ts_utc)
            return tz
    return _carried_zone(conn, user_id,
                         last_known_tz(conn, user_id, ts_utc) or BOOTSTRAP_TZ,
                         ts_utc)


def local_date_of(conn, user_id: str, ts_utc: datetime) -> str:
    """The calendar date a UTC instant belongs to, for this user."""
    from zoneinfo import ZoneInfo
    z = ZoneInfo(tz_at(conn, user_id, ts_utc))
    return ts_utc.replace(tzinfo=timezone.utc).astimezone(z).date().isoformat()


def _midnight_utc(tz_name: str, day: str) -> datetime:
    from zoneinfo import ZoneInfo
    local = datetime.fromisoformat(f"{day}T00:00:00").replace(tzinfo=ZoneInfo(tz_name))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def resolve_day_tz(conn, user_id: str, day: str) -> tuple[str, str, str]:
    """(start_tz, end_tz, how_it_was_decided) for one calendar day.

    start_tz is the zone he woke in — yesterday's ending zone. end_tz is the
    zone of the last trusted fix that still falls on this local date, which is
    where the day ended up. They differ only on a travel day.
    """
    nominal = datetime.fromisoformat(f"{day}T00:00:00")
    carried = last_known_tz(conn, user_id, nominal) or BOOTSTRAP_TZ
    # A carried-over zone can be stale (HUD-432); the device's newer report
    # replaces it from the moment it was made.
    carried = _carried_zone(conn, user_id, carried, _midnight_utc(carried, day))
    start_tz = carried

    # Scan wide enough to contain the whole day under either zone: a 29-hour
    # westbound day starting at midnight in the origin zone still ends inside
    # this window.
    scan_from = _midnight_utc(start_tz, day) - timedelta(hours=2)
    fixes = conn.execute(
        "SELECT ts_utc, lat, lon FROM location_fixes "
        "WHERE user_id = %s AND ts_utc >= %s AND ts_utc < %s "
        "  AND (accuracy_m IS NULL OR accuracy_m <= %s) "
        "ORDER BY ts_utc",
        (user_id, scan_from, scan_from + timedelta(hours=52),
         MAX_TRUSTED_ACCURACY_M),
    ).fetchall()

    if not fixes:
        end_of_day = _midnight_utc(
            start_tz, (date.fromisoformat(day) + timedelta(days=1)).isoformat())
        carried = _carried_zone(conn, user_id, carried, end_of_day)
        return start_tz, carried, "carried"

    from zoneinfo import ZoneInfo
    end_tz = start_tz
    found = False
    for f in fixes:
        tz = timezone_at(f["lat"], f["lon"])
        if not tz:
            continue
        # Does this fix still belong to `day`, judged in its OWN zone? That
        # test is what lets the day follow him west and stop at the right
        # place rather than swallowing the next morning.
        local = f["ts_utc"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz))
        if local.date().isoformat() == day:
            end_tz = tz
            found = True
        elif found:
            break

    return start_tz, end_tz, ("fix" if found else "carried")


def day_bounds_utc(conn, user_id: str, day: str) -> tuple[datetime, datetime]:
    """The UTC interval [start, end) covering one local calendar day.

    Bounded by a different zone at each end when he travelled: midnight where
    he woke, to midnight where he slept.
    """
    start_tz, end_tz, _ = resolve_day_tz(conn, user_id, day)
    next_day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    return _midnight_utc(start_tz, day), _midnight_utc(end_tz, next_day)


# ---------------------------------------------------------------------------
# Reverse geocoding
#
# Nothing above this line touches the network. Nothing below it may be called
# from the day-boundary path.
# ---------------------------------------------------------------------------

# "nominatim" or "none". Setting it to none turns naming off entirely and
# leaves every place NULL — which the rest of the app has to survive anyway,
# because the geocoder can be down.
GEOCODER = (os.getenv("GEOCODER") or "nominatim").strip().lower()
NOMINATIM_URL = (os.getenv("NOMINATIM_URL")
                 or "https://nominatim.openstreetmap.org/reverse")

# Nominatim's usage policy requires an identifiable agent with a way to reach
# the operator, and no more than one request a second. Both are honored here;
# breaking either gets the whole IP blocked, not just this feature.
NOMINATIM_MIN_INTERVAL_S = 1.1
GEOCODER_USER_AGENT = (
    os.getenv("GEOCODER_USER_AGENT")
    or f"Autome/1.0 ({os.getenv('GEOCODER_CONTACT') or 'self-hosted'})"
)

# The cache key: the coordinate rounded to this many decimals. Two decimals is
# an ~1.1 x 0.7 km cell at London's latitude — big enough that a week of GPS
# jitter inside one house is a single lookup, small enough that two places we
# would name differently do not land in the same cell. See m093 for the full
# argument.
GEOCODE_CELL_DP = 2

# How many live lookups one rollup may make. A day of dwelling has one or two
# uncached cells; a day that wants more than this is a road trip, and the rest
# will be named by the next rollup rather than holding a request open for a
# minute at one request a second.
MAX_LOOKUPS_PER_ROLLUP = 6

# For UK places, drop the country suffix ("Brighton" instead of
# "Brighton, United Kingdom"). Other countries keep their suffix.
HOME_COUNTRY_CODE = "gb"

# Most specific first: the settlement is what a day is named after. County and
# state are last-resort answers for somewhere with no settlement at all.
_PLACE_KEYS = (
    "village", "town", "city", "municipality", "hamlet",
    "suburb", "neighbourhood", "city_district", "county", "state",
)

_geocode_lock = threading.Lock()
_geocode_last_call = 0.0


class _Budget:
    """A mutable count of network lookups left in this rollup."""

    __slots__ = ("left",)

    def __init__(self, left: int):
        self.left = left

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def geocode_cell(lat: float, lon: float) -> tuple[float, float]:
    """The cache key for a coordinate."""
    return round(lat, GEOCODE_CELL_DP), round(lon, GEOCODE_CELL_DP)


def _format_place(addr: dict, country_code: str) -> Optional[str]:
    """The address breakdown, as the name a day is called by."""
    name = next((addr[k] for k in _PLACE_KEYS if addr.get(k)), None)
    if not name:
        return None
    # OSM names the New York City relation "City of New York"; nobody says it.
    for prefix in ("City of ", "Borough of "):
        if name.startswith(prefix):
            name = name[len(prefix):]

    if country_code == "us":
        # "New York, NY" — the state code comes out of the ISO subdivision,
        # so we never have to carry a table of state abbreviations.
        iso = addr.get("ISO3166-2-lvl4") or ""
        code = iso.split("-")[-1] if "-" in iso else ""
        if code and len(code) == 2:
            return f"{name}, {code}"
        state = addr.get("state")
        return f"{name}, {state}" if state and state != name else name

    if country_code == HOME_COUNTRY_CODE:
        return name

    country = addr.get("country")
    return f"{name}, {country}" if country and country != name else name


def _nominatim_reverse(lat: float, lon: float) -> dict:
    """One reverse lookup. Raises on any transport failure — the caller has to
    tell "there is no name here" (cacheable) from "we could not ask" (not)."""
    global _geocode_last_call
    import httpx

    with _geocode_lock:
        wait = NOMINATIM_MIN_INTERVAL_S - (time.monotonic() - _geocode_last_call)
        if wait > 0:
            time.sleep(wait)
        _geocode_last_call = time.monotonic()

    with httpx.Client(timeout=15.0) as client:
        r = client.get(NOMINATIM_URL, params={
            "lat": lat, "lon": lon,
            "format": "jsonv2",
            # zoom 14 is the settlement level — the town, not the building.
            "zoom": 14,
            "addressdetails": 1,
            # American English throughout the app, place names included.
            "accept-language": "en-US,en",
        }, headers={"User-Agent": GEOCODER_USER_AGENT})
        _record_lookup("reverse")
        r.raise_for_status()
        return r.json() or {}


def reverse_geocode(conn, lat: float, lon: float,
                    budget: Optional[_Budget] = None) -> Optional[str]:
    """A coordinate's place name, from the cache or from the geocoder.

    Returns None when there is no name, when the budget is spent, or when the
    geocoder could not be reached — the three are indistinguishable to the
    caller on purpose, because a missing name is never worth failing over.
    """
    la, lo = geocode_cell(lat, lon)
    row = conn.execute(
        "SELECT place FROM geocode_cache WHERE lat_key = %s AND lon_key = %s",
        (la, lo),
    ).fetchone()
    if row:
        # A cached NULL is an answer: this cell has no name. Don't ask again.
        return row["place"]

    if GEOCODER != "nominatim" or (budget is not None and not budget.take()):
        return None

    try:
        payload = _nominatim_reverse(la, lo)
    except Exception:
        # Deliberately not cached: a timeout is not evidence about the cell,
        # and caching it would make one bad minute permanent.
        logger.warning("location: reverse geocode failed for %s,%s", la, lo,
                       exc_info=True)
        return None

    addr = payload.get("address") or {}
    country_code = (addr.get("country_code") or "").lower()
    place = _format_place(addr, country_code)

    import json
    # DO NOTHING, not DO UPDATE: a cell is only looked up when it is missing,
    # so a conflict is two lookups of the same cell racing, with the same
    # answer. Insert-only keeps the app's role off UPDATE on a table that is
    # a grid of places people have been (HUD-438, app_rls.APP_WRITES_SHARED).
    conn.execute("""
        INSERT INTO geocode_cache
            (lat_key, lon_key, place, locality, region, country, country_code,
             provider, raw, looked_up_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, CURRENT_TIMESTAMP)
        ON CONFLICT (lat_key, lon_key) DO NOTHING
    """, (la, lo, place,
          next((addr[k] for k in _PLACE_KEYS if addr.get(k)), None),
          addr.get("state") or addr.get("county"),
          addr.get("country"), country_code or None,
          "nominatim", json.dumps(payload)))
    return place


# How long a summary fetched while the day was still running stays good
# before it is worth asking again.
WEATHER_REFRESH_HOURS = 3

# Once the day has been over this long, Open-Meteo's numbers stop moving and
# the summary is final — so re-rolling an old day costs no network at all.
WEATHER_SETTLE_HOURS = 6


def _weather_needs_refresh(summary: Optional[dict], cell: str,
                           end_utc: datetime) -> bool:
    """Whether to ask about this day's weather again.

    A summary fetched mid-day is partly a forecast, so it is re-asked; one
    fetched after the day has settled is a fact and is never re-asked. That
    split is what keeps `rollup_day` cheap to re-run over a year of history.
    """
    if not summary or not isinstance(summary, dict):
        return True
    if summary.get("cell") != cell:
        return True  # he was somewhere else than the summary is about

    raw = summary.get("fetched_at")
    if not raw:
        return True
    try:
        fetched = datetime.fromisoformat(raw)
    except ValueError:
        return True
    fetched = (fetched.astimezone(timezone.utc).replace(tzinfo=None)
               if fetched.tzinfo else fetched)

    if fetched >= end_utc + timedelta(hours=WEATHER_SETTLE_HOURS):
        return False
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return now - fetched >= timedelta(hours=WEATHER_REFRESH_HOURS)


def forward_geocode(query: str, user_id=None):
    """(lat, lon, display_name) for a free-text place, or None.

    The daily-note location override only recognised places in a hardcoded
    table, so an unlisted place name stored no coordinates and every reader
    fell back to the primary address — which is how a diary written while
    traveling came out labelled with a home postcode.

    Same Nominatim client, rate limit and user agent as the reverse
    direction; GEOCODER=none disables it as it does everywhere else.
    """
    global _geocode_last_call
    import httpx

    if not query or not query.strip():
        return None
    if os.getenv("GEOCODER", "").lower() == "none":
        return None
    try:
        with _geocode_lock:
            wait = NOMINATIM_MIN_INTERVAL_S - (time.monotonic() - _geocode_last_call)
            if wait > 0:
                time.sleep(wait)
            _geocode_last_call = time.monotonic()

        with httpx.Client(timeout=15.0) as client:
            r = client.get(NOMINATIM_URL.replace("/reverse", "/search"), params={
                "q": query.strip(),
                "format": "jsonv2",
                "limit": 1,
                "accept-language": "en-US,en",
            }, headers={"User-Agent": GEOCODER_USER_AGENT})
            _record_lookup("search", user_id)
            r.raise_for_status()
            hits = r.json() or []
        if not hits:
            return None
        h = hits[0]
        return float(h["lat"]), float(h["lon"]), h.get("display_name") or query
    except Exception:
        logger.exception("location: forward geocode failed for %r", query)
        return None


# An open visit (no departure reported) is treated as still current only for
# this long after its arrival. Before this, every visit the phone never
# closed — 85 of them going back five weeks — "overlapped" every later
# window and a day summary listed places from a month ago.
OPEN_VISIT_MAX_AGE = timedelta(hours=36)


def visits_window_sql(placeholder: str = "%s") -> str:
    """The visits overlapping a UTC window, with an unreported departure
    closed implicitly by the next visit's arrival.

    A visit is in the window when it arrived before the window ends and
    either its reported departure is at or after the window starts, or it
    has no reported departure, arrived within OPEN_VISIT_MAX_AGE of the
    window start, and the visit after it (if any) arrived at or after the
    window starts. An unreported departure is then shown as the next
    visit's arrival, flagged inferred. An open visit older than that is
    stale. Otherwise a missed departure can keep a visit visible for weeks.

    Parameters, in order: user_id, end_utc, start_utc, start_utc minus
    OPEN_VISIT_MAX_AGE, start_utc. Columns: id, resolved_place,
    arrival_utc, departure_utc (as stored), effective_departure_utc,
    departure_inferred, lat, lon, source."""
    ph = placeholder
    return f"""
        SELECT id, resolved_place, arrival_utc, departure_utc, lat, lon, source,
               COALESCE(departure_utc, next_arrival) AS effective_departure_utc,
               (departure_utc IS NULL AND next_arrival IS NOT NULL) AS departure_inferred
        FROM (
            SELECT id, resolved_place, arrival_utc, departure_utc, lat, lon, source,
                   LEAD(arrival_utc) OVER (ORDER BY arrival_utc, id) AS next_arrival
            FROM visits WHERE user_id = {ph}
        ) v
        WHERE arrival_utc < {ph}
          AND ((departure_utc IS NOT NULL AND departure_utc >= {ph})
               OR (departure_utc IS NULL AND arrival_utc >= {ph}
                   AND (next_arrival IS NULL OR next_arrival >= {ph})))
        ORDER BY arrival_utc, id
    """


def visits_window_params(user_id, start_utc: datetime, end_utc: datetime) -> tuple:
    return (user_id, end_utc, start_utc, start_utc - OPEN_VISIT_MAX_AGE, start_utc)


def _usage():
    """services/usage, or None. Imported late and allowed to fail: this
    module is also imported on its own, outside the package, by tests of its
    pure half (test_location_merge.py), and cost accounting (HUD-38) must
    never be why a rollup or a lookup fails."""
    try:
        from . import usage
        return usage
    except Exception:  # noqa: BLE001
        return None


def _record_lookup(endpoint: str, user_id=None) -> None:
    u = _usage()
    if u is not None:
        u.record_external("nominatim", endpoint, user_id)


def rollup_day(conn, user_id: str, day: str,
               geocode: bool = True, weather: bool = True) -> dict:
    """Build or refresh one `location_days` row (see _rollup_day), with any
    geocoding or weather it does attributed to `user_id` for cost
    accounting (HUD-38)."""
    u = _usage()
    if u is None:
        return _rollup_day(conn, user_id, day, geocode=geocode, weather=weather)
    with u.acting_for(user_id):
        return _rollup_day(conn, user_id, day, geocode=geocode, weather=weather)


def _rollup_day(conn, user_id: str, day: str,
                geocode: bool = True, weather: bool = True) -> dict:
    """Build or refresh one `location_days` row. Idempotent.

    `geocode` and `weather` are the network. Turn them off to rebuild a long
    range of days from the raw fixes alone.
    """
    start_tz, tz_name, tz_source = resolve_day_tz(conn, user_id, day)
    start_utc, end_utc = day_bounds_utc(conn, user_id, day)

    fixes = conn.execute(
        "SELECT ts_utc, lat, lon, accuracy_m FROM location_fixes "
        "WHERE user_id = %s AND ts_utc >= %s AND ts_utc < %s ORDER BY ts_utc",
        (user_id, start_utc, end_utc),
    ).fetchall()

    distance = 0.0
    for a, b in zip(fixes, fixes[1:]):
        distance += haversine_km(a["lat"], a["lon"], b["lat"], b["lon"])

    # "Primary" is where the day was spent, not where it started: the last
    # trusted fix of the day beats the first, because arriving somewhere is
    # the thing that makes a day about that place.
    trusted = [f for f in fixes
               if f["accuracy_m"] is None or f["accuracy_m"] <= MAX_TRUSTED_ACCURACY_M]
    anchor = trusted[-1] if trusted else None

    day_visits = conn.execute(
        visits_window_sql("%s"), visits_window_params(user_id, start_utc, end_utc),
    ).fetchall()

    existing = conn.execute(
        "SELECT primary_place, primary_lat, primary_lon, weather_summary, tz_source "
        "FROM location_days WHERE user_id = %s AND day = %s::date",
        (user_id, day),
    ).fetchone()

    # Don't let an empty rollup wipe a migrated legacy day. Those rows are the
    # only record of where he was before the phone started reporting. Nothing
    # above here touches the network, so a legacy day costs nothing to re-run.
    if not fixes and existing and existing["tz_source"] == "legacy":
        return dict(existing) | {"day": day, "skipped": "legacy row preserved"}

    # Name the visits that have no name yet, then read the day's places back
    # out of them. Doing it in this order means a visit named on an earlier
    # rollup is never looked up twice.
    budget = _Budget(MAX_LOOKUPS_PER_ROLLUP if geocode else 0)
    resolved: dict[int, str] = {}
    try:
        for v in day_visits:
            if v["resolved_place"]:
                continue
            name = reverse_geocode(conn, v["lat"], v["lon"], budget)
            if name:
                resolved[v["id"]] = name
                conn.execute("UPDATE visits SET resolved_place = %s WHERE id = %s",
                             (name, v["id"]))
        conn.commit()
    except Exception:
        # A half-written cache row would poison the transaction the rest of
        # this rollup runs in, so clear it and carry on unnamed.
        logger.exception("location: naming visits failed for %s", day)
        conn.rollback()
        resolved = {}

    places, seen = [], set()
    for v in day_visits:
        name = v["resolved_place"] or resolved.get(v["id"])
        if name and name not in seen:
            seen.add(name)
            places.append(name)

    lat = anchor["lat"] if anchor else (existing["primary_lat"] if existing else None)
    lon = anchor["lon"] if anchor else (existing["primary_lon"] if existing else None)

    # A day of driving can end somewhere no visit was ever recorded, so fall
    # back to naming the anchor fix itself.
    place = places[-1] if places else None
    if not place and lat is not None and lon is not None:
        try:
            place = reverse_geocode(conn, lat, lon, budget)
        except Exception:
            logger.exception("location: naming the anchor failed for %s", day)
            conn.rollback()
            place = None
        if place and place not in seen:
            places.append(place)
    if not place:
        place = existing["primary_place"] if existing else None

    summary = existing["weather_summary"] if existing else None
    if weather and lat is not None and lon is not None:
        la, lo = geocode_cell(lat, lon)
        cell = f"{la},{lo}"
        if _weather_needs_refresh(summary, cell, end_utc):
            from . import weather_sync
            fresh = weather_sync.summarize_day(conn, user_id, day, lat, lon, place)
            if fresh:
                # Keyed by where he was, not by where the fetch was filed:
                # summarize_day may snap to a nearby stored address's label.
                summary = fresh | {"cell": cell}

    import json
    conn.execute("""
        INSERT INTO location_days
            (user_id, day, primary_tz, start_tz, primary_place, primary_lat,
             primary_lon, places_visited, distance_km, weather_summary,
             tz_source, fix_count, updated_at)
        VALUES (%s, %s::date, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s, %s,
                CURRENT_TIMESTAMP)
        ON CONFLICT (user_id, day) DO UPDATE SET
            primary_tz = EXCLUDED.primary_tz,
            start_tz = EXCLUDED.start_tz,
            primary_place = COALESCE(EXCLUDED.primary_place, location_days.primary_place),
            primary_lat = COALESCE(EXCLUDED.primary_lat, location_days.primary_lat),
            primary_lon = COALESCE(EXCLUDED.primary_lon, location_days.primary_lon),
            places_visited = EXCLUDED.places_visited,
            distance_km = EXCLUDED.distance_km,
            -- A geocoder or weather outage leaves the old value in place
            -- rather than blanking a day that was already correct.
            weather_summary = COALESCE(EXCLUDED.weather_summary, location_days.weather_summary),
            tz_source = EXCLUDED.tz_source,
            fix_count = EXCLUDED.fix_count,
            updated_at = CURRENT_TIMESTAMP
    """, (user_id, day, tz_name, start_tz, place, lat, lon,
          json.dumps(places), round(distance, 2),
          json.dumps(summary) if summary else None, tz_source, len(fixes)))
    conn.commit()

    return {
        "day": day, "primary_tz": tz_name, "start_tz": start_tz,
        "tz_source": tz_source,
        "primary_place": place, "places_visited": places,
        "distance_km": round(distance, 2), "fix_count": len(fixes),
        "weather_summary": summary,
    }


def tz_for(conn, user_id: str, day: str = None) -> str:
    """The zone the app should use for this user's day boundaries.

    This is the function every hardcoded `ZoneInfo("Europe/London")` should
    eventually call. Never raises and never returns None — a day boundary has
    to be decidable even when everything else is unavailable.
    """
    try:
        if day is None:
            day = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute(
            "SELECT primary_tz, tz_source FROM location_days "
            "WHERE user_id = %s AND day = %s::date",
            (user_id, day),
        ).fetchone()
        end_of_day = datetime.fromisoformat(f"{day}T00:00:00") + timedelta(days=1)
        if row and row["primary_tz"]:
            if row["tz_source"] == "carried":
                # A stored carry-over can predate the device's newer zone.
                return _carried_zone(conn, user_id, row["primary_tz"], end_of_day)
            return row["primary_tz"]
        carried = last_known_tz(conn, user_id,
                                datetime.fromisoformat(f"{day}T00:00:00"))
        return _carried_zone(conn, user_id, carried or BOOTSTRAP_TZ, end_of_day)
    except Exception:
        # Same reason as backend/utils/day.py::_recover — this runs on the
        # request's connection, and a swallowed failure without a rollback
        # leaves the transaction aborted for whatever the endpoint does next.
        logger.exception("location: tz_for failed; using %s", BOOTSTRAP_TZ)
        try:
            conn.rollback()
        except Exception:
            pass
        return BOOTSTRAP_TZ


# ─── Reading a day's visits ───────────────────────────────────────────────

# Coordinate precision used to tell two unnamed dwells apart: 3 decimal
# places is about 110 m, which is inside the jitter CLVisit reports for one
# building and well short of the distance between two real places.
_VISIT_COORD_DP = 3


def visit_label(place: Optional[str], lat: float, lon: float) -> str:
    """What a visit is called. The place name once geocoding has run, and the
    coordinate until it has — the same fallback the diary renders, so two
    visits that will read identically also group identically."""
    if place:
        return place
    return f"{round(lat, _VISIT_COORD_DP)},{round(lon, _VISIT_COORD_DP)}"


def merge_consecutive_visits(visits: list[dict]) -> list[dict]:
    """Collapse a run of consecutive visits at the same place into one span.

    Merge consecutive town labels for display. Preserve separate return visits.

    Every completed dwell used to arrive TWICE as well, because the ingest
    upsert keyed on the coordinate and CLVisit refines it between the arrival
    report and the departure one. m097 made the arrival the whole key and
    folded the existing pairs together, so that is fixed at the source rather
    than hidden here. Runs that share an arrival still merge, which is what
    keeps this correct against a row written before that migration.

    Expects `visits` ordered by arrival. Returns the same dicts' shape.
    """
    merged: list[dict] = []
    for v in visits:
        label = visit_label(v.get("place"), v["lat"], v["lon"])
        if merged and merged[-1]["_label"] == label:
            merged[-1]["_run"].append(v)
        else:
            merged.append({"_label": label, "_run": [v]})

    out = []
    for group in merged:
        run = group["_run"]
        first = run[0]
        arrivals = [r["arrival_utc"] for r in run]
        departures = [r["departure_utc"] for r in run if r["departure_utc"]]
        last_arrival = max(arrivals)
        last_departure = max(departures) if departures else None

        # Still there only if nothing closed the LAST arrival in the run. A
        # departure that predates it belongs to an earlier dwell in the same
        # run, and reading it as the end of the whole span would say he left
        # at a time he was still arriving.
        if last_departure is not None and last_departure < last_arrival:
            last_departure = None

        # Whether the span's END was observed or inferred belongs to the row
        # that SUPPLIED it, not to the first row of the run. `**first` spreads
        # the first row's flag, which would describe a different dwell's
        # departure — true of the wrong one, and invisible either way.
        inferred = False
        if last_departure is not None:
            for r in run:
                if r["departure_utc"] == last_departure:
                    inferred = bool(r.get("departure_inferred"))
                    break

        out.append({
            **first,
            "arrival_utc": min(arrivals),
            "departure_utc": last_departure,
            "departure_inferred": inferred,
            # How many dwells this line stands for. One means it is a dwell.
            "visit_count": len(run),
        })
    return out
