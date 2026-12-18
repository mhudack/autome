"""The protein target's upper bound, in one place.

Beyond ~2.2 g of protein per kg of body weight there is no added benefit, so
the daily protein target tops out there whenever the person's weight is known
(issue #41). The cap is applied when a goal is read as well as when it is
written: the stored grams were derived against whatever weight was on record
at save time, and a later weigh-in can put them over the line.

Every reader of a protein goal goes through `cap_protein_goal`: the REST
`/api/food/goals` and `/api/food/balance` endpoints, the MCP goal tools and the
life-insights gatherer. HUD-128 was two of those disagreeing: `/goals` capped
and `/balance` did not, so the dashboard's protein floor and the macro bar
under it showed different targets for the same person on the same day.

Only a plausible adult weight sets the cap. A child stepping on the family
scale (~20 kg) or a reading in the wrong units would otherwise drop the target
to a fraction of what it should be. `latest_weight_sql` picks the most recent
weigh-in inside the plausible range, so one stray reading doesn't hide the
real one before it; with none in range the goal stays uncapped.

Pure: no database, no network. Callers run the query themselves, since the
REST layer and the MCP server use different connection wrappers and
placeholder styles.
"""

from __future__ import annotations

from typing import Optional

MAX_PROTEIN_G_PER_KG = 2.2

# Outside this range a weigh-in is someone else, or the wrong units.
MIN_PLAUSIBLE_WEIGHT_KG = 30.0
MAX_PLAUSIBLE_WEIGHT_KG = 300.0


def is_plausible_weight(weight_kg) -> bool:
    if weight_kg is None:
        return False
    try:
        w = float(weight_kg)
    except (TypeError, ValueError):
        return False
    return MIN_PLAUSIBLE_WEIGHT_KG <= w <= MAX_PLAUSIBLE_WEIGHT_KG


def latest_weight_sql(placeholder: str = "%s") -> str:
    """The person's most recent plausible Withings weight, one row with a
    `weight` column. `placeholder` is the user-id parameter marker: `%s` for
    the REST layer, `?` for the MCP server and life insights."""
    return (
        "SELECT weight FROM withings_measurements "
        f"WHERE user_id = {placeholder} AND weight IS NOT NULL "
        "AND COALESCE(is_outlier, FALSE) = FALSE "
        f"AND weight BETWEEN {MIN_PLAUSIBLE_WEIGHT_KG} AND {MAX_PLAUSIBLE_WEIGHT_KG} "
        "ORDER BY timestamp DESC LIMIT 1"
    )


def weight_from_row(row) -> Optional[float]:
    """The weight in a `latest_weight_sql` row, or None when there is no row
    or the value isn't a plausible weight."""
    if not row:
        return None
    w = row["weight"]
    return float(w) if is_plausible_weight(w) else None


def protein_cap_g(weight_kg: Optional[float]) -> Optional[int]:
    """The most protein the target may ask for at this body weight, or None
    when the weight is unknown or implausible."""
    if not is_plausible_weight(weight_kg):
        return None
    return round(MAX_PROTEIN_G_PER_KG * float(weight_kg))


def cap_protein_goal(protein_goal, weight_kg: Optional[float]):
    """Top out the protein target at MAX_PROTEIN_G_PER_KG of body weight.

    Returns the goal unchanged when it is missing or the weight is unknown or
    implausible.
    """
    if protein_goal is None:
        return None
    cap = protein_cap_g(weight_kg)
    if cap is None:
        return protein_goal
    return min(protein_goal, cap)
