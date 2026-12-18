"""One name per exercise, resolved when a set is written (HUD-283).

Since manual logging began the same exercise kept arriving under new names
("Dumbbell Curl" for "Bicep Curl (Dumbbell)", "Oblique lift" for "Oblique
Lift"), and every new name split that exercise's history and trend from its
Strong-era record. Matching was exact-string, `exercise_aliases` was read by
nothing, and the library held none of the Strong names.

`resolve` is the one place a typed name becomes a stored one, for the app and
for MCP `log_workout`:

  1. A weight in the name ("... (15 lb dumbbells)") is refused: the load
     belongs in weight_kg, the setup in the notes.
  2. The name is compared as a key that ignores case, punctuation, word order
     and a trailing plural, so "McGill Curlup" and "McGill curl-up" are one
     name. An alias row (or the built-in groups) maps a variant to its
     canonical name first.
  3. Otherwise it is a near-miss (every word of the typed name appears in a
     known name, or the two are very close) and the closest known name is
     suggested, or it is new. A near-miss is never merged for you: a wrong
     merge corrupts a trend, a split history can be fixed later.
  4. A bare name that is a canonical name minus its parenthetical ("Arnold
     Press" for "Arnold Press (Dumbbell)") is that name when exactly one
     canonical name has that base (HUD-286). When several do ("Bicep Curl
     (Dumbbell)", "Bicep Curl (Barbell)") none is picked: all are offered.

Canonical names are the library (built-in and the person's own) and every
name already in the person's log. Written for either connection: `?`
placeholders, and a missing table on the development SQLite file means "no
names", not an error.

Nothing here logs a name (S9).
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from typing import Optional

# A number followed by a weight unit, anywhere in the name.
_LOAD_RE = re.compile(r"\d\s*(?:kg|kgs|lb|lbs)\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+")
# "Arnold Press (Dumbbell)" -> "Arnold Press".
_PAREN_RE = re.compile(r"^(.*?)\s*\([^)]*\)\s*$")

FUZZY_RATIO = 0.84

# Longest name taken, as in workout_log.MAX_NAME.
MAX_NAME = 120

# Words that make a different lift. A suggestion across one of them is wrong
# ("Decline Bench Press" for "Incline Bench Press"), so none is made.
_MODIFIERS = frozenset("""
    incline decline close wide narrow front reverse single hack stiff sumo goblet bulgarian
    romanian overhead seated standing lying hammer preacher concentration deficit pause
    jump split lateral rear
""".split())
_EQUIPMENT = frozenset("barbell dumbbell cable machine kettlebell band smith bodyweight trap".split())

# Built-in variant -> canonical groups; the canonical name is the first entry.
# A bare name joins a group only when one piece of equipment is the obvious
# reading. "Sumo Deadlift" is its own exercise, not a Deadlift (Barbell), and a
# bare "Romanian Deadlift" or "RDL" states no equipment (HUD-283).
ALIAS_GROUPS = [
    ["Squat (Barbell)", "Squat", "Back Squat", "Barbell Squat"],
    ["Bench Press (Barbell)", "Bench Press", "Barbell Bench Press", "Flat Bench Press"],
    ["Deadlift (Barbell)", "Deadlift", "Barbell Deadlift", "Conventional Deadlift"],
    ["Sumo Deadlift (Barbell)", "Sumo Deadlift", "Barbell Sumo Deadlift"],
    ["Overhead Press (Barbell)", "Overhead Press", "OHP", "Shoulder Press (Barbell)", "Military Press"],
    ["Bent Over Row (Barbell)", "Bent Over Row", "Barbell Row"],
    ["Front Squat (Barbell)", "Front Squat"],
    ["Incline Bench Press (Barbell)", "Incline Bench Press"],
    ["Hip Thrust (Barbell)", "Hip Thrust", "Barbell Hip Thrust"],
    ["Calf Raise (Standing)", "Calf Raise", "Standing Calf Raise"],
]



# A parenthetical that changes the load or the movement, not the implement:
# a bare "Pull Up" is not "Pull Up (Assisted)".
_NOT_EQUIPMENT = frozenset({"assisted", "weighted", "band assisted", "machine assisted"})


def base_of(name: str) -> Optional[str]:
    """"Arnold Press" for "Arnold Press (Dumbbell)"; None when the name has no
    equipment parenthetical, or carries a weight (HUD-286)."""
    m = _PAREN_RE.match(name or "")
    if not m or has_load(name) or not name_key(m.group(1)):
        return None
    if re.search(r"\(([^)]*)\)\s*$", name).group(1).strip().lower() in _NOT_EQUIPMENT:
        return None
    return m.group(1)


def has_load(name: str) -> bool:
    """True when the name carries a weight, e.g. "Deficit Deadlift (15kg plate)"."""
    return bool(_LOAD_RE.search(name or ""))


def _tokens(name: str) -> list[str]:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    out = []
    for t in _WORD_RE.findall(s):
        if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def name_key(name: str) -> str:
    """Equal for names that differ only by case, punctuation, word order,
    spacing or a plural: "McGill curl-up" and "McGill Curlup" share one key.
    The letters of the words, sorted: where a word boundary falls does not
    matter, and two different exercises are not anagrams of each other."""
    return "".join(sorted("".join(_tokens(name))))


@dataclass
class Resolution:
    status: str                     # exact | alias | ambiguous | new
    name: str                       # what to store (the typed name unless exact/alias)
    suggestion: Optional[str] = None
    matches: Optional[list] = None  # ambiguous: every canonical name sharing the base


class ExerciseNameError(ValueError):
    """A name that can't be stored as typed. `field`/`message` match
    workout_log.WorkoutInvalid so callers handle both the same way; the
    message never quotes the typed name."""

    def __init__(self, field: str, message: str, *, name: str = "", suggestion: Optional[str] = None,
                 code: str = "invalid", matches: Optional[list] = None):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message
        self.name = name
        self.suggestion = suggestion
        self.code = code
        self.matches = matches


def _rows(conn, sql: str, params: tuple):
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:    # the dev file lacks the table
        return []


class Names:
    """The canonical names and aliases one person's log is judged against."""

    def __init__(self, conn, user_id):
        self.canon: dict[str, str] = {}         # key -> spelling to store
        self.by_name: dict[str, int] = {}       # spelling -> weight (library > usage)
        self.alias: dict[str, str] = {}         # alias key -> canonical name
        self.library: set[str] = set()          # keys of library names, as typed
        self.bases: dict[str, set[str]] = {}    # key of a name minus "(Equipment)" -> full names

        for r in _rows(conn,
                       "SELECT name, is_custom, user_id FROM exercise_library "
                       "WHERE is_custom = FALSE OR user_id = ? OR user_id IS NULL", (user_id,)):
            self._add(r["name"], 1_000_000)
            if not r["is_custom"] or r["user_id"] is None:   # a built-in stands, one's own bare entry does not
                self.library.add(name_key(r["name"]))
        for r in _rows(conn,
                       "SELECT exercise_name AS name, COUNT(*) AS n FROM manual_sets "
                       "WHERE user_id = ? GROUP BY exercise_name", (user_id,)):
            if r["name"]:
                self._add(r["name"], int(r["n"]))
        for r in _rows(conn,
                       "SELECT alias, canonical_name FROM exercise_aliases "
                       "WHERE user_id = ? AND origin = 'manual'", (user_id,)):
            self.alias[name_key(r["alias"])] = r["canonical_name"]

    def _add(self, name: str, weight: int) -> None:
        key = name_key(name)
        if not key:
            return
        prev = self.canon.get(key)
        if prev is None or weight > self.by_name.get(prev, 0):
            self.canon[key] = name
        self.by_name[name] = self.by_name.get(name, 0) + weight
        base = base_of(name)
        if base:
            self.bases.setdefault(name_key(base), set()).add(name)

    def suggest(self, name: str) -> Optional[str]:
        toks = set(_tokens(name))
        if not toks:
            return None
        spaced = " ".join(sorted(toks))
        best, best_score = None, 0.0
        for cand in self.by_name:
            ctoks = set(_tokens(cand))
            diff = toks ^ ctoks
            if diff & _MODIFIERS:
                continue
            if (toks & _EQUIPMENT) and (ctoks & _EQUIPMENT) and not (toks & ctoks & _EQUIPMENT):
                continue
            ratio = difflib.SequenceMatcher(None, spaced, " ".join(sorted(ctoks))).ratio()
            # "Dumbbell Curl" inside "Bicep Curl (Dumbbell)": every typed word
            # is there and the known name adds at most two.
            contained = len(toks) >= 2 and toks <= ctoks and len(ctoks) - len(toks) <= 2
            # ... or the known name is inside the typed one plus a word
            # ("Oblique Lift Machine").
            extra = len(ctoks) >= 2 and ctoks <= toks and len(toks) - len(ctoks) <= 1
            score = max(ratio if ratio >= FUZZY_RATIO else 0.0, 0.9 if contained or extra else 0.0)
            if score and (score, self.by_name[cand]) > (best_score, self.by_name.get(best, 0)):
                best, best_score = cand, score
        return best


def _builtin_aliases() -> dict[str, str]:
    out = {}
    for group in ALIAS_GROUPS:
        for variant in group[1:]:
            out[name_key(variant)] = group[0]
    return out


def resolve_one(names: Names, typed: str, builtin: Optional[dict] = None) -> Resolution:
    if len(typed) > MAX_NAME:
        raise ExerciseNameError("exercise_name", f"at most {MAX_NAME} characters", name=typed[:MAX_NAME])
    if has_load(typed):
        raise ExerciseNameError(
            "exercise_name",
            "has a weight in it; put the load in weight_kg and any setup in the notes",
            name=typed, code="load_in_name")
    key = name_key(typed)
    # An alias is a decision someone made, so it outranks a name that merely
    # exists in the log ("Squat" logged bare once is still Squat (Barbell)).
    target = names.alias.get(key)
    from_db = target is not None
    if target is None:
        # The built-in groups apply only where the person has the target.
        target = (builtin if builtin is not None else _builtin_aliases()).get(key)
    if target is not None and (from_db or name_key(target) in names.canon):
        return Resolution("alias", names.canon.get(name_key(target), target))
    if "(" not in typed and key not in names.library:
        # A bare name states no equipment. One canonical name with that base
        # is the obvious reading, even over a bare spelling someone logged
        # before (HUD-286); several are a choice only the person can make,
        # unless the bare name is already in their log.
        found = names.bases.get(key)
        if found and len(found) == 1:
            return Resolution("alias", next(iter(found)))
        if found and key not in names.canon:
            return Resolution("ambiguous", typed, matches=sorted(found))
    if key in names.canon:
        return Resolution("exact", names.canon[key])
    return Resolution("new", typed, names.suggest(typed))


def resolve_spec(conn, user_id, spec: dict, *, strict: bool, new_exercise: bool = False) -> None:
    """Rewrite each exercise name in a validated workout spec to its stored
    form, in place.

    Exact and alias matches are always applied. A name that matches nothing is
    refused when `strict` (MCP: creating an exercise is a deliberate step) or
    when it has a near match (everywhere), unless `new_exercise` — the caller
    saying it means a new exercise — or the exercise sets `new_exercise`."""
    names = Names(conn, user_id)
    builtin = _builtin_aliases()
    for ex in spec["exercises"]:
        res = resolve_one(names, ex["exercise_name"], builtin)
        ex["exercise_name"] = res.name
        if res.status not in ("new", "ambiguous"):
            continue
        if new_exercise or ex.get("new_exercise"):
            continue
        if res.status == "ambiguous":
            raise ExerciseNameError(
                "exercise_name", "matches more than one exercise; use one of the listed names, "
                "or set new_exercise to create it", name=res.name, code="ambiguous_exercise",
                matches=res.matches)
        if res.suggestion or strict:
            if res.suggestion:
                msg = ("is not a known exercise; use the suggested name, or set "
                       "new_exercise to create it")
            else:
                msg = "is not a known exercise; set new_exercise to create it"
            raise ExerciseNameError("exercise_name", msg, name=res.name,
                                    suggestion=res.suggestion, code="unknown_exercise")
