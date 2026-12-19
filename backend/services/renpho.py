"""RENPHO Health scale history. Keep local wall time, as printed in the export."""
import csv
from datetime import datetime
import io
import math
import re

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 20000


class InvalidExport(ValueError):
    """Fixed text suitable for the user. Never include a field value."""


def _header(value):
    return re.sub(r'[^a-z0-9]', '', value.lower())


def _time(day, clock, order):
    stamp = (day + " " + clock).strip().replace("/", "-").replace(".", "-")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?", stamp):
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            raise InvalidExport("Check the date and time format.") from None
    formats = ["%Y-%m-%d"]
    if order != "dmy":
        formats.append("%m-%d-%Y")
    if order != "mdy":
        formats.append("%d-%m-%Y")
    candidates = set()
    for fmt in formats:
        for suffix in (" %H:%M:%S", " %H:%M", " %I:%M:%S %p", " %I:%M %p", ""):
            try:
                candidates.add(datetime.strptime(stamp.replace("T", " "), fmt + suffix))
                break
            except ValueError:
                continue
    if len(candidates) > 1:
        raise InvalidExport("Choose month first or day first for dates like 03/04/2025.")
    if not candidates:
        raise InvalidExport("Check the date and time format.")
    return candidates.pop()


def parse_export(data: bytes, order: str = "auto") -> list[tuple]:
    if len(data) > MAX_BYTES:
        raise InvalidExport("Choose a CSV under 5 MB.")
    try:
        text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeError:
        raise InvalidExport("Choose the original RENPHO Health CSV.") from None
    if not text.strip() or "\x00" in text:
        raise InvalidExport("Choose a RENPHO Health CSV with readings.")
    header = text.strip().split("\n", 1)[0].split("\r", 1)[0]
    if len(header) > 4096:
        raise InvalidExport("Check the CSV header.")
    delim = max(",;\t", key=header.count)
    reader = csv.reader(io.StringIO(text.strip(), newline=""), delimiter=delim, strict=True)
    try:
        headers = [_header(s) for s in next(reader)]
        if len(set(filter(None, headers))) != len(list(filter(None, headers))):
            raise InvalidExport("The CSV has duplicate columns.")
        date_key = next((k for k in ("date", "datetime", "time") if k in headers), None)
        weights = [k for k in headers if k in ("weightkg", "weightlb", "weightlbs")]
        if not date_key or len(weights) != 1:
            raise InvalidExport("Use a RENPHO CSV with a date and weight in kg or lb.")
        profile_keys = set(headers).intersection({
            "profile", "profileid", "profilename", "user", "userid", "username",
            "member", "memberid", "membername", "name", "nickname", "email",
        })
        profile = None
        readings = {}
        for index, cells in enumerate(reader):
            if index >= MAX_ROWS:
                raise InvalidExport("Choose a shorter date range.")
            if not any(s.strip() for s in cells):
                continue
            if len(cells) != len(headers):
                raise InvalidExport("A row has missing or extra columns.")
            row = dict(zip(headers, (s.strip() for s in cells)))
            identity = {key: row[key].casefold() for key in profile_keys}
            if profile is not None and profile != identity:
                raise InvalidExport("Multiple profiles found. Export just one profile.")
            profile = identity
            stamp = _time(row[date_key], row.get("time", "") if date_key == "date" else "", order)

            def number(key, high):
                raw = row.get(key, "").rstrip("%").strip()
                if raw.lower() in ("", "-", "--", "n/a"):
                    return None
                if delim != ",":
                    raw = raw.replace(",", ".")
                try:
                    value = float(raw)
                except ValueError:
                    raise InvalidExport("Check the numeric measurements.") from None
                if not math.isfinite(value) or not 0 <= value <= high:
                    raise InvalidExport("A measurement is outside the supported range.")
                return value

            def mass(*names):
                for name in names:
                    for unit in ("kg", "lb", "lbs"):
                        if name + unit in row:
                            value = number(name + unit, 500 if unit == "kg" else 1103)
                            if value:
                                return round(value * (1 if unit == "kg" else 0.45359237), 4)
                return None

            weight = mass("weight")
            if weight is None or not 10 <= weight <= 500:
                raise InvalidExport("Check the weight and its units.")
            fat = number("bodyfat", 100) or number("bodyfatpercentage", 100) or None
            water = number("bodywater", 100) or None
            lean = mass("fatfreemass", "fatfreebodyweight", "fatfreeweight")
            if lean is None and fat is not None:
                lean = round(weight * (1 - fat / 100), 4)
            reading = (stamp, weight, fat, lean, mass("musclemass"), mass("bonemass"),
                       round(weight * water / 100, 4) if water else None)
            if readings.setdefault(stamp, reading) != reading:
                raise InvalidExport("Conflicting readings at one time. Export just one profile.")
    except csv.Error:
        raise InvalidExport("Check the CSV format.") from None
    if not readings:
        raise InvalidExport("No readings found in the CSV.")
    return sorted(readings.values())


def save_readings(conn, user_id, rows, *, cloud=False):
    inserted = conn.execute_values("""
        INSERT INTO renpho_measurements
            (user_id, measured_at, weight, fat_ratio, fat_free_mass, muscle_mass, bone_mass, hydration, from_cloud)
        SELECT v.uid, v.stamp, v.kg, v.fat::real, v.lean::real, v.muscle::real,
               v.bone::real, v.water::real, v.cloud
        FROM (VALUES %s) AS v(uid, stamp, kg, fat, lean, muscle, bone, water, cloud)
        WHERE NOT EXISTS (
            SELECT 1 FROM renpho_measurements r
            WHERE r.user_id = v.uid AND r.from_cloud <> v.cloud
              AND r.measured_at >= date_trunc('minute', v.stamp)
              AND r.measured_at < date_trunc('minute', v.stamp) + interval '1 minute'
              AND (date_part('second', r.measured_at) = 0 OR date_part('second', v.stamp) = 0)
              AND abs(r.weight - v.kg) < 0.05
        )
        ON CONFLICT (user_id, measured_at) DO NOTHING RETURNING id
    """, [(user_id, *row, cloud) for row in rows], fetch=True)
    return len(inserted)


# Shared projection for scale charts and food trends. Keep the selects inline
# so the caller's RLS policies apply and WHERE user_id can reach each index.
# Prefer CSV or cloud data to the HealthKit weight mirror for a given local day.
# Negative IDs keep both sources distinct from positive Withings serials.
SCALE_READINGS = """(
    SELECT id::bigint, user_id, date, timestamp, weight, fat_mass, fat_free_mass,
           fat_ratio, muscle_mass, bone_mass, hydration, pulse_wave_velocity,
           is_outlier, 'withings' AS source
    FROM withings_measurements
    UNION ALL
    SELECT -2 * id, user_id, measured_at::date::text,
           to_char(measured_at, 'YYYY-MM-DD"T"HH24:MI:SS'), weight,
           weight * fat_ratio / 100, fat_free_mass, fat_ratio, muscle_mass,
           bone_mass, hydration, NULL, FALSE, CASE WHEN from_cloud THEN 'renpho_cloud' ELSE 'renpho' END
    FROM renpho_measurements
    UNION ALL
    SELECT -2 * a.id - 1, a.user_id, a.day::text,
           a.day::text || 'T' || to_char(a.start_at AT TIME ZONE COALESCE(NULLIF(a.timezone, ''), 'UTC'), 'HH24:MI:SS'),
           a.value, NULL, NULL, NULL, NULL, NULL, NULL, NULL, FALSE, 'renpho_apple_health'
    FROM apple_health_samples a
    WHERE a.metric = 'body_mass' AND a.unit = 'kg'
      AND (lower(a.source_bundle_id) IN ('com.renpho.health', 'com.qnniu.renpho')
           OR (NULLIF(a.source_bundle_id, '') IS NULL AND lower(a.source_name) IN ('renpho', 'renpho health')))
      AND NOT EXISTS (SELECT 1 FROM renpho_measurements r
                      WHERE r.user_id = a.user_id AND r.measured_at >= a.day
                        AND r.measured_at < a.day + 1)
) AS scale_readings"""
