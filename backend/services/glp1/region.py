"""Which label region an address is in (HUD-146): UK, EU or US.

The default for `glp1.region` when the person hasn't chosen one, from their
primary address. `user_addresses` has no country column, so the country is
read from what the row does have, strongest signal first:

  1. a country named in the address's last line ("..., France");
  2. a UK postcode (the field, or one inside the address);
  3. a US ZIP after a state code ("Springfield, IL 62701");
  4. the address's time zone (Europe/Paris is EU, Europe/London UK).

Anything else is US, as is no address at all. The EEA states (Iceland,
Liechtenstein, Norway) count as EU: the EMA's centralized authorizations
apply there. Switzerland does not (Swissmedic). The time zone is the weakest
signal: the address form defaults it to Europe/London, so it is used only
when nothing in the text says otherwise. The person can always override.

Pure: no database, no network.
"""

from __future__ import annotations

import re
from typing import Optional

from .catalog import EU, UK, US

_UK_NAMES = {"uk", "u.k.", "united kingdom", "great britain", "gb", "england", "scotland", "wales",
             "northern ireland", "britain"}
_EU_NAMES = {
    "austria", "österreich", "belgium", "belgique", "belgië", "bulgaria", "croatia", "hrvatska", "cyprus",
    "czechia", "czech republic", "denmark", "danmark", "estonia", "finland", "suomi", "france", "germany",
    "deutschland", "greece", "hungary", "ireland", "éire", "republic of ireland", "italy", "italia",
    "latvia", "lithuania", "luxembourg", "malta", "netherlands", "the netherlands", "nederland", "holland",
    "poland", "polska", "portugal", "romania", "slovakia", "slovenia", "spain", "españa", "sweden",
    "sverige",
    # EEA
    "iceland", "liechtenstein", "norway", "norge",
}
_US_NAMES = {"us", "u.s.", "usa", "u.s.a.", "united states", "united states of america", "america"}

_UK_ZONES = {"Europe/London", "Europe/Belfast", "GB", "GB-Eire", "Europe/Jersey", "Europe/Guernsey",
             "Europe/Isle_of_Man"}
_EU_ZONES = {
    "Europe/Vienna", "Europe/Brussels", "Europe/Sofia", "Europe/Zagreb", "Europe/Nicosia", "Asia/Nicosia",
    "Asia/Famagusta", "Europe/Prague", "Europe/Copenhagen", "Europe/Tallinn", "Europe/Helsinki",
    "Europe/Mariehamn", "Europe/Paris", "Europe/Berlin", "Europe/Busingen", "Europe/Athens",
    "Europe/Budapest", "Europe/Dublin", "Eire", "Europe/Rome", "Europe/Riga", "Europe/Vilnius",
    "Europe/Luxembourg", "Europe/Malta", "Europe/Amsterdam", "Europe/Warsaw", "Poland", "Europe/Lisbon",
    "Portugal", "Atlantic/Madeira", "Atlantic/Azores", "Europe/Bucharest", "Europe/Bratislava",
    "Europe/Ljubljana", "Europe/Madrid", "Africa/Ceuta", "Atlantic/Canary", "Europe/Stockholm",
    # EU outermost regions
    "Indian/Reunion", "Indian/Mayotte", "America/Guadeloupe", "America/Martinique", "America/Cayenne",
    # EEA
    "Europe/Oslo", "Atlantic/Reykjavik", "Iceland", "Europe/Vaduz",
}

_UK_POSTCODE = re.compile(r"\b[A-Z]{1,2}[0-9][A-Z0-9]?\s*[0-9][A-Z]{2}\b", re.I)
_US_ZIP = re.compile(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")


def _country(name: str) -> Optional[str]:
    n = name.strip().strip(".").strip().lower()
    n = re.sub(r"\s+", " ", n)
    if n in _UK_NAMES or n in {x.strip(".") for x in _UK_NAMES}:
        return UK
    if n in _EU_NAMES:
        return EU
    if n in _US_NAMES or n in {x.strip(".") for x in _US_NAMES}:
        return US
    return None


# US time zones, for HUD-425's display units, which (unlike the GLP-1 labels)
# fall back to metric: only a positive US signal gives imperial. A US zone
# can only ever have answered US here, so GLP-1's result is unchanged.
_US_ZONES = {
    "America/New_York", "America/Detroit", "America/Chicago", "America/Denver", "America/Phoenix",
    "America/Boise", "America/Los_Angeles", "America/Anchorage", "America/Juneau", "America/Sitka",
    "America/Nome", "America/Yakutat", "America/Metlakatla", "America/Adak", "Pacific/Honolulu",
    "America/Indiana/Indianapolis", "America/Indiana/Knox", "America/Indiana/Marengo",
    "America/Indiana/Petersburg", "America/Indiana/Tell_City", "America/Indiana/Vevay",
    "America/Indiana/Vincennes", "America/Indiana/Winamac", "America/Kentucky/Louisville",
    "America/Kentucky/Monticello", "America/North_Dakota/Beulah", "America/North_Dakota/Center",
    "America/North_Dakota/New_Salem", "America/Menominee", "America/Puerto_Rico",
    "US/Eastern", "US/Central", "US/Mountain", "US/Pacific", "US/Alaska", "US/Hawaii", "US/Arizona",
}


def region_from_address(address: Optional[str], postcode: Optional[str],
                        timezone: Optional[str], fallback: Optional[str] = US) -> Optional[str]:
    """The region, or `fallback` (US for GLP-1) when nothing says which."""
    text = address if isinstance(address, str) else ""
    lines = [p for p in re.split(r"[,\n]", text) if p.strip()]
    if lines:
        found = _country(lines[-1])
        if found:
            return found
    pc = postcode if isinstance(postcode, str) else ""
    if (pc and _UK_POSTCODE.fullmatch(pc.strip())) or _UK_POSTCODE.search(text):
        return UK
    if _US_ZIP.search(text):
        return US
    tz = timezone if isinstance(timezone, str) else ""
    if tz in _UK_ZONES:
        return UK
    if tz in _EU_ZONES:
        return EU
    if tz in _US_ZONES:
        return US
    return fallback
