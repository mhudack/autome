"""Display units (HUD-425): what each person sees, per kind of quantity.

Storage stays canonical (kg, degrees C, km and m, cm); only display converts,
and an input converts back. Each kind of quantity has its own preference, so
a person can mix them (kg and Fahrenheit):

  units.body_weight  kg | lb | st   scale weight, body composition, goals
  units.lifting      kg | lb        strength loads, e1RM, tonnage
  units.temperature  c | f          weather, temperature deviation (a delta)
  units.distance     km | mi        distance, pace, elevation
  units.height       cm | ftin      the person's height
  units.labs         si | us        blood-test series: SI, or US conventional
                                    (services/lab_units.py; HUD-123)

Unset, each one comes from the primary address: a US address gives the
imperial set, anything else (or no address, or one that says nothing about
its country) the metric one. GET /api/preferences returns them resolved, so
no client computes a default.

Rounding: kg and lb to 0.1, stone to the nearest whole pound ("15 st 3 lb"),
ft-in to the nearest whole inch, km and mi to 0.01 (m under 1 km). Halves
round up, from the decimal text, so 0.05 doesn't become 0.0 the way binary
floats and Python's round() would have it. Conversions back to canonical
never round, so a value entered in lb or st reads back as entered.

Everything above `units_for` is pure: no database, no network.
"""

from __future__ import annotations

import json
import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

logger = logging.getLogger(__name__)

KG_PER_LB = 0.45359237          # exact, by definition (1959)
LB_PER_STONE = 14
KM_PER_MI = 1.609344            # exact
M_PER_FT = 0.3048               # exact
CM_PER_IN = 2.54                # exact

ENUMS: dict[str, tuple[str, ...]] = {
    "units.body_weight": ("kg", "lb", "st"),
    "units.lifting": ("kg", "lb"),
    "units.temperature": ("c", "f"),
    "units.distance": ("km", "mi"),
    "units.height": ("cm", "ftin"),
    "units.labs": ("si", "us"),
}
KEYS = tuple(ENUMS)
METRIC = {"units.body_weight": "kg", "units.lifting": "kg", "units.temperature": "c",
          "units.distance": "km", "units.height": "cm", "units.labs": "si"}
IMPERIAL = {"units.body_weight": "lb", "units.lifting": "lb", "units.temperature": "f",
            "units.distance": "mi", "units.height": "ftin", "units.labs": "us"}


# ─── Rounding ────────────────────────────────────────────────────────

# The one rounding rule (HUD-425 QA #1), shared with the frontend's
# lib/units.ts and pinned by units_golden.json: take the value's shortest
# decimal text (Python's repr, JavaScript's String(x)) and round half away
# from zero on it. Not binary rounding (f"{x:.1f}" and toFixed make 96.25
# 96.2), and not Python's round(), which rounds half to even.

def _quantize(x: float, decimals: int) -> Decimal:
    return Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)


def round_half_up(x: float, decimals: int = 0) -> float:
    return float(_quantize(x, decimals))


def format_number(x: float, decimals: int = 0, thousands: bool = False) -> str:
    """x rounded by the one rule, to exactly `decimals` places, never "-0"."""
    q = _quantize(x, decimals)
    if q == 0:
        q = abs(q)
    return f"{q:,.{decimals}f}" if thousands else f"{q:.{decimals}f}"


_fixed = format_number


def _trim(x: float, decimals: int = 1) -> str:
    """Rounded, without a trailing .0 ("80", "82.5")."""
    s = _fixed(x, decimals)
    return s.rstrip("0").rstrip(".") if "." in s else s


# ─── Conversions (canonical <-> display), never rounded ──────────────

def kg_to_lb(kg: float) -> float:
    return kg / KG_PER_LB


def lb_to_kg(lb: float) -> float:
    return lb * KG_PER_LB


def kg_to_st_lb(kg: float) -> tuple[int, int]:
    """(stone, pounds), to the nearest whole pound: 96.7 kg is (15, 3)."""
    return lb_to_st_lb(kg_to_lb(kg))


def lb_to_st_lb(pounds: float) -> tuple[int, int]:
    total = int(round_half_up(pounds))
    sign = -1 if total < 0 else 1
    st, lb = divmod(abs(total), LB_PER_STONE)
    return sign * st, sign * lb


def st_lb_to_kg(st: float, lb: float = 0) -> float:
    return lb_to_kg(st * LB_PER_STONE + lb)


def c_to_f(c: float) -> float:
    return c * 1.8 + 32


def f_to_c(f: float) -> float:
    return (f - 32) / 1.8


def c_delta_to_f(d: float) -> float:
    """A difference of temperatures (Oura's deviation): no +32."""
    return d * 1.8


def f_delta_to_c(d: float) -> float:
    return d / 1.8


def km_to_mi(km: float) -> float:
    return km / KM_PER_MI


def mi_to_km(mi: float) -> float:
    return mi * KM_PER_MI


def m_to_ft(m: float) -> float:
    return m / M_PER_FT


def ft_to_m(ft: float) -> float:
    return ft * M_PER_FT


def cm_to_ft_in(cm: float) -> tuple[int, int]:
    """(feet, inches), to the nearest whole inch: 180 cm is (5, 11)."""
    total = int(round_half_up(cm / CM_PER_IN))
    return divmod(total, 12)


def ft_in_to_cm(ft: float, inches: float = 0) -> float:
    return (ft * 12 + inches) * CM_PER_IN


# ─── Formatting ──────────────────────────────────────────────────────

def format_weight(kg: float, unit: str) -> str:
    """Body weight: "96.7 kg", "213.2 lb", "15 st 3 lb"."""
    if unit == "st":
        return format_stone(kg_to_lb(kg))
    if unit == "lb":
        return f"{_fixed(kg_to_lb(kg), 1)} lb"
    return f"{_fixed(kg, 1)} kg"


def format_stone(pounds: float) -> str:
    """A weight given in pounds, as "15 st 3 lb"."""
    st, lb = lb_to_st_lb(pounds)
    return f"{st} st {abs(lb)} lb"


def weight_value(kg: float, unit: str) -> float:
    """Body weight as one number in the unit (stone as total pounds, which
    is what a difference between two weigh-ins is said in)."""
    return kg if unit == "kg" else kg_to_lb(kg)


def format_load(kg: float, unit: str) -> str:
    """A lifting load, compact: "80kg", "82.5kg", "176.4lb"."""
    if unit == "lb":
        return f"{_trim(kg_to_lb(kg))}lb"
    return f"{_trim(kg)}kg"


def format_temperature(c: float, unit: str, decimals: int = 0) -> str:
    if unit == "f":
        return f"{_fixed(c_to_f(c), decimals)}°F"
    return f"{_fixed(c, decimals)}°C"


def format_temperature_delta(d: float, unit: str, decimals: int = 1) -> str:
    v = c_delta_to_f(d) if unit == "f" else d
    s = _fixed(v, decimals)
    return f"{'+' if float(s) > 0 else ''}{s}°{'F' if unit == 'f' else 'C'}"


def format_distance(km: float, unit: str) -> str:
    """ "5.23 km", "850 m" under 1 km, "3.25 mi"."""
    if unit == "mi":
        return f"{_fixed(km_to_mi(km), 2)} mi"
    if abs(round_half_up(km * 1000)) < 1000:   # 0.9995 km is "1.00 km", not "1000 m"
        return f"{_fixed(km * 1000, 0)} m"
    return f"{_fixed(km, 2)} km"


def format_height(cm: float, unit: str) -> str:
    """ "180 cm", "5′11″"."""
    if unit == "ftin":
        ft, inches = cm_to_ft_in(cm)
        return f"{ft}′{inches}″"
    return f"{_fixed(cm, 0)} cm"


def sets_summary(sets: list[tuple[Optional[float], Optional[int]]], unit: str) -> Optional[str]:
    """ "80kg x 5, 82.5kg x 5" from (weight_kg, reps) pairs, in the lifting
    unit. A set missing either is left out, as the SQL it replaces did; no
    sets at all is None."""
    parts = [f"{format_load(w, unit)} x {r}" for w, r in sets if w is not None and r is not None]
    return ", ".join(parts) if parts else None


# ─── Defaults and resolution ─────────────────────────────────────────

def is_us_address(address: Optional[str], postcode: Optional[str], timezone: Optional[str]) -> bool:
    """A positive US signal only: unlike GLP-1's labels, units don't fall
    back to US."""
    from .glp1.region import region_from_address
    from .glp1.catalog import US
    return region_from_address(address, postcode, timezone, fallback=None) == US


def regional_defaults(address_row: Optional[dict]) -> dict[str, str]:
    """The imperial set for a US primary address, else the metric set."""
    if address_row and is_us_address(address_row.get("address"), address_row.get("postcode"),
                                     address_row.get("timezone")):
        return dict(IMPERIAL)
    return dict(METRIC)


def valid(key: str, value: Any) -> bool:
    return key in ENUMS and isinstance(value, str) and value in ENUMS[key]


def resolve(stored: dict, address_row: Optional[dict]) -> dict[str, str]:
    """Each units.* key: the stored value if it's one of the key's values,
    else the regional default. Always exactly the keys in KEYS."""
    defaults = regional_defaults(address_row)
    return {k: (stored[k] if valid(k, stored.get(k)) else defaults[k]) for k in KEYS}


# ─── Database ────────────────────────────────────────────────────────

def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def primary_address(conn, user_id) -> Optional[dict]:
    row = conn.execute(
        "SELECT address, postcode, timezone FROM user_addresses WHERE user_id = %s "
        "ORDER BY is_primary DESC, id LIMIT 1", (user_id,)).fetchone()
    return dict(row) if row else None


def units_for(conn, user_id) -> dict[str, str]:
    """The person's resolved units. Both reads are their own rows. Never
    raises: a failed read gives the metric set."""
    if not user_id:
        return dict(METRIC)
    try:
        rows = conn.execute(
            "SELECT key, value FROM user_preferences WHERE user_id = %s AND key IN ("
            + ", ".join(["%s"] * len(KEYS)) + ")", (user_id, *KEYS)).fetchall()
        stored = {r["key"]: _json(r["value"]) for r in rows}
        return resolve(stored, primary_address(conn, user_id))
    except Exception:  # noqa: BLE001
        logger.warning("units: read failed for user %s; using metric", user_id)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return dict(METRIC)
