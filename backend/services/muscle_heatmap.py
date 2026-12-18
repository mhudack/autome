"""Workouts Musculature Heatmap aggregation (HUD-535, GET /api/workouts/muscle-heatmap).

Pure computation helpers over plain rows plus owner-scoped database reads for
the Workouts -> Muscles tab:
  1. Canonical 15-region anatomical muscle taxonomy (front + back)
  2. Primary (1.0x) and secondary/synergist (0.5x) exercise-to-muscle attribution
     combining curated biomechanics patterns with `exercise_library` fallback
  3. Rolling 7-day and 14-day windows anchored to the caller's local `today_for`
  4. Evidence-based per-muscle volume landmarks (MEV/MAV/MRV) scaled for 7d vs 14d
  5. Modest, capped cardio stimulus attribution (deduped manual/HealthKit + Oura)
     that never corrupts lifting `direct_sets` or falsely reports heavy hypertrophy
  6. Sex-matched default anatomical figure (`male` | `female`) without exposing
     any other health history or genome fields

Every SQL statement filters explicitly on the caller's `user_id` with `%s` binds.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from typing import Any, Iterable, Optional

from .fitness_brief import canonical_exercise_name
from .workout_home import (
    MIN_OURA_SECONDS,
    Session,
    activity_key,
    dedupe,
    is_ambient,
    manual_session,
    oura_session,
)
from .workout_log import HARD_SET_TYPES, SET_DATA_FIELDS

logger = logging.getLogger(__name__)

SECONDARY_WEIGHT = 0.5
MIN_CARDIO_SET_SECONDS = 300
MAX_EXERCISES_PER_MUSCLE = 6

# Canonical 15-region anatomical taxonomy.
# Thresholds are 7-day effective-set landmarks: (moderate_min, high_min, peak_min),
# calibrated to evidence-based weekly hypertrophy volume landmarks (MEV/MAV/MRV):
#   - Large prime movers:                4 / 10 / 16 sets/wk
#   - Arms & grip (with compound xfer):  4 /  9 / 15 sets/wk
#   - Medium / hinge / trunk:            4 /  8 / 14 sets/wk
#   - Smaller calves / axial / obliques: 3 /  7 / 12 sets/wk
# Scaled 2x for the 14-day rolling window.
MUSCLE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {"id": "chest", "label": "Chest", "side": "front", "thresholds_7d": (4.0, 10.0, 16.0)},
    {"id": "shoulders", "label": "Shoulders", "side": "both", "thresholds_7d": (4.0, 10.0, 16.0)},
    {"id": "biceps", "label": "Biceps", "side": "front", "thresholds_7d": (4.0, 9.0, 15.0)},
    {"id": "forearms", "label": "Forearms", "side": "both", "thresholds_7d": (4.0, 9.0, 15.0)},
    {"id": "abs", "label": "Abs", "side": "front", "thresholds_7d": (4.0, 8.0, 14.0)},
    {"id": "obliques", "label": "Obliques", "side": "front", "thresholds_7d": (3.0, 7.0, 12.0)},
    {"id": "quads", "label": "Quads", "side": "front", "thresholds_7d": (4.0, 10.0, 16.0)},
    {"id": "calves", "label": "Calves", "side": "both", "thresholds_7d": (3.0, 7.0, 12.0)},
    {"id": "traps", "label": "Traps", "side": "both", "thresholds_7d": (4.0, 8.0, 14.0)},
    {"id": "upper_back", "label": "Upper Back", "side": "back", "thresholds_7d": (4.0, 10.0, 16.0)},
    {"id": "lats", "label": "Lats", "side": "back", "thresholds_7d": (4.0, 10.0, 16.0)},
    {"id": "triceps", "label": "Triceps", "side": "back", "thresholds_7d": (4.0, 9.0, 15.0)},
    {"id": "lower_back", "label": "Lower Back", "side": "back", "thresholds_7d": (3.0, 7.0, 12.0)},
    {"id": "glutes", "label": "Glutes", "side": "back", "thresholds_7d": (4.0, 10.0, 16.0)},
    {"id": "hamstrings", "label": "Hamstrings", "side": "back", "thresholds_7d": (4.0, 8.0, 14.0)},
)

CANONICAL_MUSCLE_IDS: tuple[str, ...] = tuple(m["id"] for m in MUSCLE_DEFINITIONS)
_VALID_MUSCLES: frozenset[str] = frozenset(CANONICAL_MUSCLE_IDS)
_MUSCLE_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in MUSCLE_DEFINITIONS}

# Ordered biomechanics pattern rules: (compiled regex, primary_muscles, secondary_muscles).
# More specific movements MUST precede broader families (e.g., Close Grip Bench
# before Bench Press; Leg Curl / Wrist Curl / McGill Curl-Up before Curl;
# Romanian / Sumo / Trap Bar Deadlift before Deadlift).
_EXERCISE_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...], tuple[str, ...]], ...] = (
    # --- Carries & Trap-Bar non-deadlift variants (before trap-bar deadlift & shrug/row) ---
    (
        re.compile(r"\bsuitcase\s+(?:carr(?:y|ies)|walks?|holds?)\b", re.I),
        ("obliques", "forearms"),
        ("traps", "abs"),
    ),
    (
        re.compile(
            r"\b(?:farmer'?s?|trap[- ]?bar|hex[- ]?bar|loaded|heavy|kettlebell|kb)\s+(?:carr(?:y|ies)|walks?)\b"
            r"|\bfarmer'?s?\s+carr(?:y|ies)\b",
            re.I,
        ),
        ("forearms", "traps"),
        ("obliques", "abs"),
    ),
    (
        re.compile(r"\bshrugs?\b", re.I),
        ("traps",),
        ("forearms",),
    ),

    # --- Specific pressing variants (before generic bench / press; never match bench/incline curls) ---
    (
        re.compile(r"\bclose[- ]?grip\s+bench(?:\s+press(?:es)?)?\b", re.I),
        ("triceps",),
        ("chest", "shoulders"),
    ),
    (
        re.compile(
            r"\bincline\s+(?:(?:bench|dumbbell|db|barbell|bb|machine|smith|chest)\s+)?press(?:es)?\b"
            r"|^incline\s+bench(?:\s*\([^)]*\))?$",
            re.I,
        ),
        ("chest",),
        ("shoulders", "triceps"),
    ),
    (
        re.compile(
            r"\bdecline\s+(?:(?:bench|dumbbell|db|barbell|bb|machine|smith|chest)\s+)?press(?:es)?\b"
            r"|^decline\s+bench(?:\s*\([^)]*\))?$",
            re.I,
        ),
        ("chest",),
        ("triceps", "shoulders"),
    ),
    (
        re.compile(r"\b(?:triceps?|bench)\s+dips?\b", re.I),
        ("triceps",),
        ("chest", "shoulders"),
    ),
    (
        re.compile(r"\b(?:chest\s+dips?|dips?)\b", re.I),
        ("chest",),
        ("triceps", "shoulders"),
    ),
    (
        re.compile(r"\bpallof\s+press(?:es)?\b", re.I),
        ("obliques",),
        ("abs",),
    ),
    (
        re.compile(r"\bleg\s+press(?:es)?\b", re.I),
        ("quads",),
        ("glutes",),
    ),
    (
        re.compile(r"\bfrench\s+press(?:es)?\b|\bjm\s+press(?:es)?\b", re.I),
        ("triceps",),
        (),
    ),
    (
        re.compile(r"\bthrusters?\b", re.I),
        ("quads", "shoulders"),
        ("glutes", "triceps"),
    ),

    # --- Rear delts & upper-back isolation (before generic fly / pull) ---
    (
        re.compile(r"\b(?:rear\s+delts?|reverse\s+(?:fl(?:y|ies|ye|yes)|pec\s*deck))\b", re.I),
        ("upper_back",),
        ("shoulders",),
    ),
    (
        re.compile(
            r"\b(?:face\s+pulls?|band\s+pull[- ]?aparts?|pull[- ]?aparts?|"
            r"prone\s+y[- ]?t[- ]?w|y[- ]?t[- ]?w|ytw|scap(?:ular)?\s+(?:pulls?|retractions?))\b",
            re.I,
        ),
        ("upper_back",),
        ("shoulders", "traps"),
    ),
    (
        re.compile(r"\b(?:external\s+rotations?|internal\s+rotations?|shoulder\s+rotations?|rotator\s+cuff)\b", re.I),
        ("upper_back",),
        ("shoulders",),
    ),

    # --- Glute / hip isolations BEFORE tricep kickback so Glute Kickback never maps to triceps ---
    (
        re.compile(
            r"\b(?:hip\s+abduct(?:ion|or)?s?|glute\s+kickbacks?|cable\s+glute(?:\s+kickbacks?)?|"
            r"clamshells?|monster\s+walks?|donkey\s+kicks?)\b",
            re.I,
        ),
        ("glutes",),
        (),
    ),
    (
        re.compile(r"\b(?:hip\s+adduct(?:ion|or)?s?|adductors?)\b", re.I),
        ("quads",),
        ("glutes",),
    ),

    # --- Specific curls & extensions (before generic curl / extension) ---
    (
        re.compile(r"\b(?:leg\s+curls?|hamstring\s+curls?|nordic(?:\s+hamstring)?(?:\s+curls?)?)\b", re.I),
        ("hamstrings",),
        (),
    ),
    (
        re.compile(r"\b(?:mcgill\s+curl[- ]?ups?|curl[- ]?ups?|curlups?)\b", re.I),
        ("abs",),
        (),
    ),
    (
        re.compile(
            r"\b(?:wrist\s+curls?|reverse\s+wrist(?:\s+curls?)?|forearm\s+curls?|"
            r"wrist\s+rollers?|plate\s+pinch(?:es)?|grippers?|grip\s+crush)\b",
            re.I,
        ),
        ("forearms",),
        (),
    ),
    (
        re.compile(r"\breverse\s+(?:barbell|dumbbell|ez[- ]?bar|cable)?\s*curls?\b", re.I),
        ("forearms",),
        ("biceps",),
    ),
    (
        re.compile(r"\bhammer\s+curls?\b", re.I),
        ("biceps",),
        ("forearms",),
    ),
    (
        re.compile(r"\bleg\s+extensions?\b", re.I),
        ("quads",),
        (),
    ),
    (
        re.compile(r"\b(?:back\s+extensions?|hyperextensions?|reverse\s+hypers?|45[- ]?degree\s+back)\b", re.I),
        ("lower_back",),
        ("glutes", "hamstrings"),
    ),
    (
        re.compile(
            r"\b(?:triceps?|skull\s*crushers?|push[- ]?downs?|"
            r"overhead\s+(?:triceps?\s+)?extensions?|kickbacks?)\b",
            re.I,
        ),
        ("triceps",),
        (),
    ),

    # --- Upright row (before horizontal rows) ---
    (
        re.compile(r"\bupright\s+rows?\b", re.I),
        ("shoulders",),
        ("traps", "biceps"),
    ),

    # --- Hip hinges & Deadlifts (specific variants before conventional) ---
    (
        re.compile(r"\b(?:romanian\s+deadlifts?|rdls?|stiff[- ]?leg(?:ged)?\s+deadlifts?|sldls?)\b", re.I),
        ("hamstrings", "glutes"),
        ("lower_back", "forearms"),
    ),
    (
        re.compile(r"\bgood\s+mornings?\b", re.I),
        ("hamstrings", "glutes"),
        ("lower_back",),
    ),
    (
        re.compile(r"\bsumo\s+deadlifts?\b", re.I),
        ("glutes", "quads"),
        ("hamstrings", "lower_back", "traps", "forearms"),
    ),
    (
        re.compile(r"\b(?:trap|hex)[- ]?bar\s+(?:deadlifts?|pulls?|lifts?)\b|\b(?:trap|hex)[- ]?bar\b", re.I),
        ("quads", "glutes"),
        ("hamstrings", "lower_back", "traps", "forearms"),
    ),
    (
        re.compile(r"\b(?:rack\s+pulls?|block\s+pulls?)\b", re.I),
        ("lower_back", "glutes"),
        ("traps", "hamstrings", "forearms"),
    ),
    (
        re.compile(r"\bdeadlifts?\b", re.I),
        ("hamstrings", "glutes"),
        ("lower_back", "traps", "forearms", "quads"),
    ),
    (
        re.compile(r"\b(?:hip\s+thrusts?|glute\s+bridges?)\b", re.I),
        ("glutes",),
        ("hamstrings",),
    ),
    (
        re.compile(r"\b(?:kettlebell\s+swings?|kb\s+swings?|pull[- ]?throughs?)\b", re.I),
        ("glutes",),
        ("hamstrings", "lower_back"),
    ),

    # --- Squats, Lunges & Calves ---
    (
        re.compile(r"\b(?:bulgarian\s+split\s+squats?|split\s+squats?|lunges?|step[- ]?ups?|pistol\s+squats?)\b", re.I),
        ("quads",),
        ("glutes",),
    ),
    (
        re.compile(r"\b(?:front\s+squats?|goblet\s+squats?|zercher\s+squats?)\b", re.I),
        ("quads",),
        ("glutes", "upper_back"),
    ),
    (
        re.compile(r"\b(?:hack\s+squats?|belt\s+squats?|sissy\s+squats?|smith\s+(?:machine\s+)?squats?|wall\s+sits?)\b", re.I),
        ("quads",),
        ("glutes",),
    ),
    (
        re.compile(r"\bsquats?\b", re.I),
        ("quads",),
        ("glutes", "lower_back"),
    ),
    (
        re.compile(r"\b(?:calf\s+raises?|seated\s+calf|standing\s+calf|donkey\s+calf|calves|calf\s+press(?:es)?|tibialis)\b", re.I),
        ("calves",),
        (),
    ),
    (
        re.compile(r"\b(?:sled\s+push(?:es)?|prowler)\b", re.I),
        ("quads", "glutes"),
        ("calves",),
    ),
    (
        re.compile(r"\bsled\s+pulls?\b", re.I),
        ("hamstrings", "quads"),
        ("upper_back", "glutes"),
    ),

    # --- Vertical & Horizontal Pulling ---
    (
        re.compile(r"\b(?:straight[- ]?arm\s+pulldowns?|straight[- ]?arm\s+lat|lat\s+pullovers?|pullovers?)\b", re.I),
        ("lats",),
        (),
    ),
    (
        re.compile(r"\bdead\s+hangs?\b", re.I),
        ("forearms",),
        ("lats",),
    ),
    # Bodyweight / weighted pull-ups and chin-ups are grip-limiting -> keep forearms secondary
    (
        re.compile(r"\b(?:pull[- ]?ups?|chin[- ]?ups?)\b", re.I),
        ("lats",),
        ("upper_back", "biceps", "forearms"),
    ),
    (
        re.compile(r"\b(?:lat\s+pull(?:downs?)?|pulldowns?)\b", re.I),
        ("lats",),
        ("upper_back", "biceps"),
    ),
    (
        re.compile(
            r"\b(?:seated\s+(?:cable\s+)?rows?|cable\s+rows?|chest[- ]?supported\s+rows?|"
            r"machine\s+rows?|dumbbell\s+rows?|db\s+rows?|one[- ]?arm\s+rows?|single[- ]?arm\s+rows?|"
            r"seal\s+rows?|inverted\s+rows?|meadows\s+rows?)\b",
            re.I,
        ),
        ("upper_back",),
        ("lats", "biceps"),
    ),
    (
        re.compile(r"\b(?:bent[- ]?over\s+rows?|barbell\s+rows?|pendlay\s+rows?|t[- ]?bar\s+rows?|yates\s+rows?|rows?)\b", re.I),
        ("upper_back",),
        ("lats", "biceps", "lower_back"),
    ),

    # --- Pressing & Chest / Shoulder Isolation ---
    (
        re.compile(
            r"\b(?:overhead\s+press(?:es)?|ohp|military\s+press(?:es)?|shoulder\s+press(?:es)?|"
            r"arnold\s+press(?:es)?|landmine\s+press(?:es)?|push\s+press(?:es)?|z[- ]?press(?:es)?)\b",
            re.I,
        ),
        ("shoulders",),
        ("triceps", "traps"),
    ),
    (
        re.compile(r"\b(?:lateral\s+raises?|front\s+raises?|side\s+raises?|shoulder\s+raises?|cable\s+laterals?)\b", re.I),
        ("shoulders",),
        (),
    ),
    (
        re.compile(
            r"\b(?:bench\s+press(?:es)?|chest\s+press(?:es)?|floor\s+press(?:es)?|push[- ]?ups?|pushups?)\b"
            r"|^(?:flat\s+|barbell\s+|dumbbell\s+|db\s+|bb\s+)?bench(?:\s*\([^)]*\))?$",
            re.I,
        ),
        ("chest",),
        ("shoulders", "triceps"),
    ),
    (
        re.compile(
            r"\b(?:chest\s+fl(?:y|ies|ye|yes)|dumbbell\s+fl(?:y|ies|ye|yes)|cable\s+fl(?:y|ies|ye|yes)|"
            r"pec\s*deck|pec\s+fl(?:y|ies|ye|yes)|cable\s+crossovers?|fl(?:y|ies|ye|yes))\b",
            re.I,
        ),
        ("chest",),
        (),
    ),

    # --- Arms Isolation (standard bicep curls do not add 0.5x forearms; hammer/reverse/wrist curls handled above) ---
    (
        re.compile(r"\b(?:biceps?|curls?)\b", re.I),
        ("biceps",),
        (),
    ),
    (
        re.compile(r"\b(?:forearms?|wrists?|grip)\b", re.I),
        ("forearms",),
        (),
    ),

    # --- Core (Obliques before Abs so Side Plank / Copenhagen Plank match Obliques) ---
    (
        re.compile(
            r"\b(?:side\s+planks?|copenhagen\s+planks?|copenhagen|russian\s+twists?|"
            r"woodchops?|cable\s+chops?|obliques?|windmills?|side\s+bends?)\b",
            re.I,
        ),
        ("obliques",),
        ("abs",),
    ),
    (
        re.compile(r"\bbird[- ]?dogs?\b", re.I),
        ("lower_back",),
        ("abs", "glutes"),
    ),
    (
        re.compile(
            r"\b(?:planks?|ab\s+wheel|rollouts?|hanging\s+leg\s+raises?|leg\s+raises?|"
            r"knee\s+raises?|toes?[- ]?to[- ]?bar|dead\s+bugs?|hollow(?:\s+body)?|"
            r"big\s+three|mountain\s+climbers?)\b",
            re.I,
        ),
        ("abs",),
        ("obliques",),
    ),
    (
        re.compile(r"\b(?:crunch(?:es)?|sit[- ]?ups?|situps?|v[- ]?ups?|dragon\s+flags?|ab\s+machine|abdominals?)\b", re.I),
        ("abs",),
        (),
    ),

    # --- Olympic / Power ---
    (
        re.compile(r"\b(?:power\s+cleans?|hang\s+cleans?|clean\s+and\s+jerk|cleans?|snatch(?:es)?)\b", re.I),
        ("glutes", "traps"),
        ("quads", "hamstrings", "lower_back", "shoulders", "forearms"),
    ),
)

# Cardio activity modality profiles.
# Tuple: (label, tension_factor, primary_muscles, secondary_muscles).
# `tension_factor` scales aerobic minutes down relative to resistance stimulus
# so cardio produces honest light/moderate activation and NEVER reports high/peak
# hypertrophy load on its own.
_CARDIO_PROFILES: dict[str, tuple[str, float, tuple[str, ...], tuple[str, ...]]] = {
    "running": ("Running", 0.75, ("quads", "hamstrings", "glutes", "calves"), ()),
    "cycling": ("Cycling", 0.90, ("quads", "glutes"), ("hamstrings", "calves")),
    "rowing": ("Rowing", 0.95, ("lats", "upper_back", "quads"), ("hamstrings", "glutes", "biceps", "forearms", "abs")),
    "swimming": ("Swimming", 0.85, ("lats", "shoulders"), ("upper_back", "chest", "triceps", "abs", "quads")),
    "stair_climber": ("Stair Climber", 0.95, ("quads", "glutes", "calves"), ("hamstrings",)),
    "hiking": ("Hiking", 0.75, ("quads", "glutes", "calves"), ("hamstrings", "lower_back")),
    "elliptical": ("Elliptical", 0.65, ("quads", "glutes"), ("hamstrings", "calves")),
    "jump_rope": ("Jump Rope", 0.80, ("calves",), ("quads", "shoulders", "forearms")),
    "climbing": ("Climbing", 1.00, ("forearms", "lats", "upper_back"), ("biceps", "abs", "shoulders")),
    "skiing": ("Skiing", 0.90, ("lats", "triceps", "quads", "glutes"), ("abs", "hamstrings", "shoulders")),
    "boxing": ("Boxing", 0.75, ("shoulders", "obliques", "abs"), ("chest", "triceps", "calves")),
    "racquet": ("Racquet Sports", 0.70, ("quads", "calves", "shoulders"), ("forearms", "obliques", "glutes")),
    "field_sport": ("Field Sports", 0.75, ("quads", "hamstrings", "calves", "glutes"), ()),
    "hiit": ("HIIT / Conditioning", 0.80, ("quads", "glutes", "abs"), ("shoulders", "chest", "upper_back")),
    "pilates": ("Pilates", 0.65, ("abs", "obliques", "glutes"), ("quads", "lower_back")),
    "yoga": ("Yoga", 0.40, (), ("abs", "shoulders", "glutes")),
}

_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_CARDIO_MATCHERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:stair|stairs|stairmaster|stairclimber|step\s*climber|stepclimber)\b", re.I), "stair_climber"),
    (re.compile(r"\b(?:rowing|rowerg|concept2|erg)\b", re.I), "rowing"),
    (re.compile(r"\b(?:cycling|cycle|bike|biking|spin|spinning|peloton)\b", re.I), "cycling"),
    (re.compile(r"\b(?:run|runs|running|jog|jogging|sprint|sprints|sprinting|treadmill)\b", re.I), "running"),
    (re.compile(r"\b(?:swim|swims|swimming)\b", re.I), "swimming"),
    (re.compile(r"\b(?:hike|hikes|hiking|ruck|rucking|mountaineering)\b", re.I), "hiking"),
    (re.compile(r"\b(?:elliptical|crosstrainer|cross\s+trainer)\b", re.I), "elliptical"),
    (re.compile(r"\b(?:jump\s+rope|jumprope|skipping)\b", re.I), "jump_rope"),
    (re.compile(r"\b(?:climbing|bouldering|rock\s+climb)\b", re.I), "climbing"),
    (re.compile(r"\b(?:ski|skiing|skierg|snowboard|snowboarding)\b", re.I), "skiing"),
    (re.compile(r"\b(?:boxing|kickboxing|martial\s+arts|muay\s+thai|mma)\b", re.I), "boxing"),
    (re.compile(r"\b(?:tennis|padel|squash|pickleball|racquetball|badminton)\b", re.I), "racquet"),
    (re.compile(r"\b(?:soccer|football|basketball|rugby|lacrosse|hockey)\b", re.I), "field_sport"),
    (re.compile(r"\b(?:hiit|circuit\s+training|crossfit|conditioning|metcon|functional\s+training)\b", re.I), "hiit"),
    (re.compile(r"\b(?:pilates|barre)\b", re.I), "pilates"),
    (re.compile(r"\byoga\b", re.I), "yoga"),
)


def _cardio_phrase(raw: str) -> str:
    spaced = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", raw)
    return re.sub(r"[^a-z0-9]+", " ", spaced.lower()).strip()


def classify_cardio_activity(activity_type: Optional[str], name: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Map a cardio activity type / session name to its muscular stimulus profile.

    Returns None for ambient activities (walking, housework, yardwork), strength
    sessions, or unrecognized non-cardio labels.
    """
    if activity_type and is_ambient(activity_type):
        return None
    if name and is_ambient(name):
        return None

    # Explicit non-cardio activity_type returns None immediately so brand names
    # in the session title (e.g. "Stretching (Peloton)" or "Peloton Meditation")
    # never fall through and get misclassified as cycling.
    if activity_type:
        act_key = activity_key(activity_type)
        if act_key == "strength" or act_key in (
            "flexibility", "stretching", "cooldown", "mobility", "meditation", "mindfulness", "recovery",
        ):
            return None

    for raw in (activity_type, name):
        if not raw:
            continue
        k = activity_key(raw)
        if k == "strength" or k in (
            "other", "workout", "flexibility", "stretching", "cooldown", "mobility",
            "meditation", "mindfulness", "recovery",
        ):
            continue
        phrase = _cardio_phrase(raw)
        for pat, prof_key in _CARDIO_MATCHERS:
            if pat.search(phrase):
                label, tension, primary, secondary = _CARDIO_PROFILES[prof_key]
                return {
                    "key": prof_key,
                    "label": label,
                    "tension": tension,
                    "primary": primary,
                    "secondary": secondary,
                }
    return None


def map_exercise_muscles(
    exercise_name: str,
    category: Optional[str] = None,
    muscle_group: Optional[str] = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return `(primary_muscles, secondary_muscles)` as canonical ID tuples.

    Guarantees:
      - Every returned ID is in `CANONICAL_MUSCLE_IDS`
      - No muscle appears in both `primary` and `secondary` (zero double-counting)
      - Warmup and Cardio library categories return `((), ())` so cardio sets are
        handled via cardio attribution rather than resistance set counts.
    """
    cat = (category or "").strip().lower()
    mg = (muscle_group or "").strip().lower()
    name = (exercise_name or "").strip()
    if not name or cat in ("warmup", "cardio"):
        return (), ()

    primary: list[str] = []
    secondary: list[str] = []

    for pat, prim, sec in _EXERCISE_RULES:
        if pat.search(name):
            primary = [m for m in prim if m in _VALID_MUSCLES]
            secondary = [m for m in sec if m in _VALID_MUSCLES and m not in primary]
            return tuple(primary), tuple(secondary)

    # Fallback 1: exercise_library.muscle_group
    if mg:
        if "rear delt" in mg:
            primary, secondary = ["upper_back"], ["shoulders"]
        elif any(k in mg for k in ("chest", "pec")):
            primary = ["chest"]
        elif any(k in mg for k in ("front delt", "side delt", "lateral delt", "shoulder", "delt")):
            primary = ["shoulders"]
        elif "upper back" in mg or "rhomboid" in mg:
            primary = ["upper_back"]
        elif "lat" in mg:
            primary = ["lats"]
        elif "trap" in mg:
            primary = ["traps"]
        elif any(k in mg for k in ("lower back", "erector", "lumbar")):
            primary = ["lower_back"]
        elif "bicep" in mg:
            primary = ["biceps"]
        elif "tricep" in mg:
            primary = ["triceps"]
        elif "forearm" in mg or "grip" in mg:
            primary = ["forearms"]
        elif "quad" in mg:
            primary = ["quads"]
        elif "hamstring" in mg:
            primary = ["hamstrings"]
        elif "glute" in mg:
            primary = ["glutes"]
        elif "calv" in mg or "calf" in mg:
            primary = ["calves"]
        elif "oblique" in mg:
            primary, secondary = ["obliques"], ["abs"]
        elif any(k in mg for k in ("ab", "core")):
            primary = ["abs"]
        if primary:
            sec_clean = [m for m in secondary if m not in primary]
            return tuple(primary), tuple(sec_clean)

    # Fallback 2: exercise_library.category
    if cat == "chest":
        return ("chest",), ("shoulders", "triceps")
    if cat == "back":
        return ("lats",), ("upper_back", "biceps")
    if cat == "shoulders":
        return ("shoulders",), ()
    if cat == "legs":
        return ("quads",), ("glutes",)
    if cat == "core":
        return ("abs",), ()
    if cat == "arms":
        if "curl" in name.lower():
            return ("biceps",), ()
        return ("triceps",), ()
    return (), ()


def _level_for_intensity(intensity: float) -> str:
    if intensity <= 0.0:
        return "none"
    if intensity < 0.25:
        return "light"
    if intensity < 0.55:
        return "moderate"
    if intensity < 0.85:
        return "high"
    return "peak"


MIN_WEIGHTED_CARDIO_MIN = 4.0


def score_muscle_load(
    muscle_id: str,
    effective_sets: float,
    weighted_cardio_min: float,
    window_days: int,
) -> tuple[float, str]:
    """Compute `(intensity, level)` in `0.0..1.0` and `none|light|moderate|high|peak`.

    Per-muscle 7-day volume landmarks scale linearly for the 14-day window.
    Cardio alone is capped at 0.32 (light / low-moderate) and a cardio bonus on
    top of lifting can never push a muscle across the `high` (0.55) boundary.
    """
    scale = float(window_days) / 7.0
    t_mod, t_high, t_peak = (t * scale for t in _MUSCLE_BY_ID[muscle_id]["thresholds_7d"])

    strength_intensity = 0.0
    if effective_sets > 0.0:
        if effective_sets < t_mod:
            strength_intensity = 0.08 + 0.17 * (effective_sets / t_mod)
        elif effective_sets < t_high:
            strength_intensity = 0.25 + 0.30 * ((effective_sets - t_mod) / (t_high - t_mod))
        elif effective_sets < t_peak:
            strength_intensity = 0.55 + 0.30 * ((effective_sets - t_high) / (t_peak - t_high))
        else:
            over = min(1.0, (effective_sets - t_peak) / max(t_mod, 1.0))
            strength_intensity = 0.85 + 0.15 * over

    cardio_intensity = 0.0
    if weighted_cardio_min >= MIN_WEIGHTED_CARDIO_MIN:
        raw_cardio = (weighted_cardio_min / (90.0 * scale)) * 0.28
        cardio_intensity = min(0.32, max(0.10, raw_cardio))

    if strength_intensity <= 0.0:
        intensity = cardio_intensity
    elif cardio_intensity > 0.0:
        bonus = min(0.08, cardio_intensity * 0.35)
        if strength_intensity < 0.55:
            intensity = min(0.54, strength_intensity + bonus)
        else:
            intensity = min(1.0, strength_intensity + bonus)
    else:
        intensity = strength_intensity

    intensity = round(min(1.0, max(0.0, intensity)), 3)
    return intensity, _level_for_intensity(intensity)


def _is_hard_set_row(row: dict) -> bool:
    st = (row.get("set_type") or "working").strip().lower()
    if st not in HARD_SET_TYPES:
        return False
    if bool(row.get("is_warmup_exercise")):
        return False
    return any(row.get(k) is not None for k in SET_DATA_FIELDS)


def _cardio_set_minutes(row: dict) -> float:
    dur = row.get("duration_seconds")
    if dur is None:
        return 0.0
    try:
        secs = float(dur)
    except (TypeError, ValueError):
        return 0.0
    return secs / 60.0 if secs >= MIN_CARDIO_SET_SECONDS else 0.0


def _compute_window(
    set_rows: list[dict],
    cardio_sessions: list[Session],
    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]],
    today: date,
    window_days: int,
) -> dict[str, Any]:
    start_date = today - timedelta(days=window_days - 1)
    start_iso = start_date.isoformat()
    end_iso = today.isoformat()

    # Per-muscle accumulators
    acc: dict[str, dict[str, Any]] = {
        m["id"]: {
            "direct_sets": 0,
            "secondary_sets": 0.0,
            "volume_kg": 0.0,
            "strength_sessions": set(),
            "cardio_sessions": set(),
            "cardio_minutes": 0.0,
            "weighted_cardio_min": 0.0,
            "last_worked": None,
            "exercises": {},  # (name, role) -> dict
        }
        for m in MUSCLE_DEFINITIONS
    }

    strength_workout_ids: set[str] = set()
    cardio_workout_ids: set[str] = set()
    all_workout_ids: set[str] = set()
    total_hard_sets = 0

    def _record_cardio_contribution(
        workout_key: str,
        day_s: str,
        profile: dict[str, Any],
        minutes: float,
    ) -> None:
        if minutes <= 0:
            return
        label = profile["label"]
        tension = profile["tension"]
        recorded_any = False
        for m_id, weight in (
            [(m, 1.0) for m in profile["primary"]]
            + [(m, SECONDARY_WEIGHT) for m in profile["secondary"]]
        ):
            weighted = minutes * weight * tension
            if weighted < MIN_WEIGHTED_CARDIO_MIN:
                continue
            recorded_any = True
            st = acc[m_id]
            st["cardio_sessions"].add(workout_key)
            st["cardio_minutes"] += minutes
            st["weighted_cardio_min"] += weighted
            if st["last_worked"] is None or day_s > st["last_worked"]:
                st["last_worked"] = day_s
            ex_key = (label, "cardio")
            ex = st["exercises"].setdefault(
                ex_key,
                {
                    "name": label,
                    "sets": 0,
                    "role": "cardio",
                    "volume_kg": 0.0,
                    "cardio_minutes": 0.0,
                    "last_date": day_s,
                    "_score": 0.0,
                },
            )
            ex["cardio_minutes"] += minutes
            ex["_score"] += weighted / 60.0
            if day_s > ex["last_date"]:
                ex["last_date"] = day_s
        if recorded_any:
            cardio_workout_ids.add(workout_key)
            all_workout_ids.add(workout_key)

    # 1. Process strength sets (plus any cardio exercises logged as timed sets)
    for row in set_rows:
        day_s = str(row.get("day") or "")[:10]
        if not day_s or day_s < start_iso or day_s > end_iso:
            continue
        if not _is_hard_set_row(row):
            continue
        raw_name = (row.get("exercise_name") or "").strip()
        if not raw_name:
            continue
        ex_name = canonical_exercise_name(raw_name)
        cat, mg = library_by_lower.get(ex_name.lower()) or library_by_lower.get(raw_name.lower()) or (None, None)
        workout_key = f"manual:{row.get('workout_id')}"

        # Cardio exercises logged inside manual_sets (e.g., Rowing 20 min)
        if (cat or "").strip().lower() == "cardio" or (
            row.get("weight_kg") is None
            and row.get("reps") is None
            and row.get("duration_seconds") is not None
            and classify_cardio_activity(None, ex_name) is not None
        ):
            mins = _cardio_set_minutes(row)
            prof = classify_cardio_activity(None, ex_name)
            if prof and mins > 0:
                _record_cardio_contribution(workout_key, day_s, prof, mins)
            continue

        primary, secondary = map_exercise_muscles(ex_name, cat, mg)
        if not primary and not secondary:
            continue

        total_hard_sets += 1
        strength_workout_ids.add(workout_key)
        all_workout_ids.add(workout_key)

        w = row.get("weight_kg")
        reps = row.get("reps")
        set_vol = (
            float(w) * int(reps)
            if w is not None and reps is not None and float(w) > 0 and int(reps) > 0
            else 0.0
        )

        for m_id, role, factor in (
            [(m, "primary", 1.0) for m in primary]
            + [(m, "secondary", SECONDARY_WEIGHT) for m in secondary]
        ):
            st = acc[m_id]
            if role == "primary":
                st["direct_sets"] += 1
            else:
                st["secondary_sets"] += factor
            st["volume_kg"] += set_vol * factor
            st["strength_sessions"].add(workout_key)
            if st["last_worked"] is None or day_s > st["last_worked"]:
                st["last_worked"] = day_s

            ex_key = (ex_name, role)
            ex = st["exercises"].setdefault(
                ex_key,
                {
                    "name": ex_name,
                    "sets": 0,
                    "role": role,
                    "volume_kg": 0.0,
                    "cardio_minutes": 0.0,
                    "last_date": day_s,
                    "_score": 0.0,
                },
            )
            ex["sets"] += 1
            ex["volume_kg"] += set_vol
            ex["_score"] += factor
            if day_s > ex["last_date"]:
                ex["last_date"] = day_s

    # 2. Process deduped non-strength cardio sessions (manual/HealthKit + Oura)
    for sess in cardio_sessions:
        if sess.day < start_date or sess.day > today:
            continue
        if sess.is_strength:
            continue
        dur_s = sess.duration_s or 0
        if dur_s < MIN_OURA_SECONDS:
            continue
        workout_key = f"{'oura' if sess.source == 'oura' else 'manual'}:{sess.id}"
        # Avoid double-counting a manual workout already attributed via cardio sets
        if workout_key in cardio_workout_ids:
            continue
        prof = classify_cardio_activity(sess.activity_type, sess.name)
        if not prof:
            continue
        _record_cardio_contribution(workout_key, sess.day.isoformat(), prof, dur_s / 60.0)

    # 3. Assemble canonical ordered muscles list
    muscles_out: list[dict[str, Any]] = []
    muscles_worked = 0
    for mdef in MUSCLE_DEFINITIONS:
        m_id = mdef["id"]
        st = acc[m_id]
        direct_sets = int(st["direct_sets"])
        secondary_sets = round(float(st["secondary_sets"]), 1)
        effective_sets = round(direct_sets + secondary_sets, 1)
        volume_kg = round(float(st["volume_kg"]), 1)
        cardio_minutes = int(round(st["cardio_minutes"]))
        all_sessions = st["strength_sessions"] | st["cardio_sessions"]

        intensity, level = score_muscle_load(
            m_id,
            effective_sets,
            float(st["weighted_cardio_min"]),
            window_days,
        )
        if level != "none":
            muscles_worked += 1

        last_worked = st["last_worked"]
        days_since = (today - date.fromisoformat(last_worked)).days if last_worked else None

        role_rank = {"primary": 0, "secondary": 1, "cardio": 2}
        ex_list = sorted(
            st["exercises"].values(),
            key=lambda e: (-e["_score"], role_rank[e["role"]], -e["volume_kg"], e["name"]),
        )[:MAX_EXERCISES_PER_MUSCLE]
        exercises_clean = [
            {
                "name": e["name"],
                "sets": int(e["sets"]),
                "role": e["role"],
                "volume_kg": round(float(e["volume_kg"]), 1),
                "cardio_minutes": int(round(e["cardio_minutes"])),
                "last_date": e["last_date"],
            }
            for e in ex_list
        ]

        muscles_out.append({
            "id": m_id,
            "label": mdef["label"],
            "side": mdef["side"],
            "effective_sets": effective_sets,
            "direct_sets": direct_sets,
            "secondary_sets": secondary_sets,
            "volume_kg": volume_kg,
            "sessions": len(all_sessions),
            "cardio_sessions": len(st["cardio_sessions"]),
            "cardio_minutes": cardio_minutes,
            "last_worked": last_worked,
            "days_since": days_since,
            "intensity": intensity,
            "level": level,
            "exercises": exercises_clean,
        })

    return {
        "days": window_days,
        "start_date": start_iso,
        "end_date": end_iso,
        "workout_count": len(all_workout_ids),
        "strength_workout_count": len(strength_workout_ids),
        "cardio_workout_count": len(cardio_workout_ids),
        "total_sets": total_hard_sets,
        "muscles_worked": muscles_worked,
        "muscles_total": len(MUSCLE_DEFINITIONS),
        "muscles": muscles_out,
    }


def compute_muscle_heatmap(
    set_rows: list[dict],
    manual_cardio_rows: Iterable[dict],
    oura_rows: Iterable[dict],
    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]],
    today: date,
    anatomy: str = "male",
    anatomy_source: str = "default",
) -> dict[str, Any]:
    """Pure computation of both 7-day and 14-day rolling musculature heatmaps."""
    # Deduplicate manual/HealthKit cardio sessions against Oura cardio sessions
    # using the same session matching logic as workout_home.py.
    raw_sessions: list[Session] = []
    for r in manual_cardio_rows:
        s = manual_session(dict(r))
        if s is not None:
            raw_sessions.append(s)
    for r in oura_rows:
        s = oura_session(dict(r))
        if s is not None:
            raw_sessions.append(s)
    deduped_sessions = dedupe(raw_sessions)

    norm_anatomy = "female" if (anatomy or "").strip().lower() == "female" else "male"
    norm_source = "profile" if anatomy_source == "profile" else "default"

    return {
        "as_of": today.isoformat(),
        "anatomy": norm_anatomy,
        "anatomy_source": norm_source,
        "windows": {
            "7": _compute_window(set_rows, deduped_sessions, library_by_lower, today, 7),
            "14": _compute_window(set_rows, deduped_sessions, library_by_lower, today, 14),
        },
    }


def _normalize_sex_to_anatomy(raw: Optional[str]) -> Optional[str]:
    val = (raw or "").strip().lower()
    if val in ("male", "m", "xy", "man"):
        return "male"
    if val in ("female", "f", "xx", "woman"):
        return "female"
    return None


def load_user_anatomy(conn, user_id: int) -> tuple[str, str]:
    """Resolve `(anatomy, anatomy_source)` for `user_id` without exposing any
    other health history or genome fields.

    Reads biological sex from `genome_qc_reports` (matching `fitness_brief.py`
    and `absolute_risk.py`) and falls back to `health_questionnaire` if stored
    there. Returns `("male", "default")` when unset.
    """
    conn.execute("SAVEPOINT mh_sex_genome")
    try:
        row = conn.execute(
            "SELECT sex_profile, sex_inferred FROM genome_qc_reports "
            "WHERE user_id = %s ORDER BY created_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        conn.execute("RELEASE SAVEPOINT mh_sex_genome")
        if row:
            for col in ("sex_profile", "sex_inferred"):
                resolved = _normalize_sex_to_anatomy(row[col])
                if resolved:
                    return resolved, "profile"
    except Exception:
        logger.debug("muscle_heatmap genome sex lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT mh_sex_genome")
            conn.execute("RELEASE SAVEPOINT mh_sex_genome")
        except Exception:
            pass

    conn.execute("SAVEPOINT mh_sex_questionnaire")
    try:
        qrow = conn.execute(
            "SELECT answer FROM health_questionnaire "
            "WHERE user_id = %s AND question_key IN ('biological_sex', 'sex', 'sex_at_birth', 'gender') "
            "ORDER BY updated_at DESC NULLS LAST, id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        conn.execute("RELEASE SAVEPOINT mh_sex_questionnaire")
        if qrow:
            resolved = _normalize_sex_to_anatomy(qrow["answer"])
            if resolved:
                return resolved, "profile"
    except Exception:
        logger.debug("muscle_heatmap questionnaire sex lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT mh_sex_questionnaire")
            conn.execute("RELEASE SAVEPOINT mh_sex_questionnaire")
        except Exception:
            pass

    return "male", "default"


def build_muscle_heatmap(conn, user_id: int, today: date) -> dict[str, Any]:
    """Assemble the owner-scoped 7d/14d musculature heatmap payload for `user_id`."""
    anatomy, anatomy_source = load_user_anatomy(conn, user_id)

    # 1. Exercise library (built-in shared rows + caller's custom exercises)
    lib_rows = conn.execute(
        "SELECT name, category, muscle_group FROM exercise_library "
        "WHERE user_id IS NULL OR user_id = %s",
        (user_id,),
    ).fetchall()
    library_by_lower: dict[str, tuple[Optional[str], Optional[str]]] = {
        str(r["name"]).strip().lower(): (r["category"], r["muscle_group"])
        for r in lib_rows
        if r["name"]
    }

    # 2. Hard sets over the 14-day rolling window (covers both 7d and 14d)
    start_14 = today - timedelta(days=13)
    start_iso = start_14.isoformat()
    end_iso = today.isoformat()
    _hard = ", ".join(f"'{t}'" for t in HARD_SET_TYPES)
    _has_data = " OR ".join(f"ms.{c} IS NOT NULL" for c in SET_DATA_FIELDS)

    set_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT mw.id AS workout_id,
                   (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date::text AS day,
                   ms.exercise_name,
                   ms.set_type,
                   ms.is_warmup_exercise,
                   ms.weight_kg,
                   ms.reps,
                   ms.duration_seconds,
                   ms.distance_meters
            FROM manual_sets ms
            JOIN manual_workouts mw ON mw.id = ms.workout_id AND mw.user_id = ms.user_id
            WHERE mw.user_id = %s
              AND mw.status = 'completed'
              AND COALESCE(ms.set_type, 'working') IN ({_hard})
              AND NOT COALESCE(ms.is_warmup_exercise, FALSE)
              AND ({_has_data})
              AND (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date >= %s::date
              AND (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date <= %s::date
            """,
            (user_id, start_iso, end_iso),
        ).fetchall()
    ]

    # 3. Completed manual / HealthKit workouts over the 14-day window (for cardio sessions & Oura dedupe)
    manual_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT mw.id,
                   COALESCE(mw.source, 'manual') AS source,
                   mw.name,
                   mw.status,
                   mw.start_time,
                   mw.end_time,
                   COALESCE(mw.timezone, 'Europe/London') AS timezone,
                   mw.duration_seconds,
                   mw.activity_type,
                   mw.source_app
            FROM manual_workouts mw
            WHERE mw.user_id = %s
              AND mw.status = 'completed'
              AND (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date >= %s::date
              AND (mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date <= %s::date
            """,
            (user_id, start_iso, end_iso),
        ).fetchall()
    ]

    # 4. Oura cardio workouts over the 14-day window (guarded in case table is absent)
    oura_rows: list[dict] = []
    conn.execute("SAVEPOINT mh_oura_workouts")
    try:
        oura_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, day, activity, label, start_datetime, end_datetime, duration
                FROM oura_workouts
                WHERE user_id = %s
                  AND day >= %s
                  AND day <= %s
                  AND LOWER(COALESCE(activity, '')) NOT IN ('walking', 'housework', 'yardwork')
                  AND COALESCE(duration, 0) >= %s
                """,
                (user_id, start_iso, end_iso, MIN_OURA_SECONDS),
            ).fetchall()
        ]
        conn.execute("RELEASE SAVEPOINT mh_oura_workouts")
    except Exception:
        logger.debug("muscle_heatmap oura_workouts lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT mh_oura_workouts")
            conn.execute("RELEASE SAVEPOINT mh_oura_workouts")
        except Exception:
            pass

    # 5. Peloton cardio workouts over the 14-day window (guarded; authoritative
    # Peloton discipline wins over matched HealthKit/Oura copies so e.g. an Oura
    # "fitnessClass" for a Peloton Row gets the real rowing muscle profile).
    peloton_cardio_rows: list[dict] = []
    absorbed_hk: set[str] = set()
    absorbed_oura: set[str] = set()
    conn.execute("SAVEPOINT mh_peloton_workouts")
    try:
        p_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT peloton_workout_id, day, start_time, end_time, timezone,
                       duration_seconds, fitness_discipline, activity_type, title
                FROM peloton_workouts
                WHERE user_id = %s
                  AND day >= %s
                  AND day <= %s
                  AND LOWER(COALESCE(activity_type, '')) NOT IN ('walking', 'housework', 'yardwork', 'meditation', 'stretching')
                """,
                (user_id, start_iso, end_iso),
            ).fetchall()
        ]
        conn.execute("RELEASE SAVEPOINT mh_peloton_workouts")
        if p_rows:
            from .peloton_matching import match_peloton_workouts
            hk_only = [r for r in manual_rows if (r.get("source") or "manual") == "healthkit"]
            matches = match_peloton_workouts(p_rows, hk_only, oura_rows)
            for p in p_rows:
                m = matches.get(str(p["peloton_workout_id"]), {})
                if m.get("healthkit") is not None:
                    absorbed_hk.add(str(m["healthkit"]["id"]))
                if m.get("oura") is not None:
                    absorbed_oura.add(str(m["oura"]["id"]))
                peloton_cardio_rows.append({
                    "id": f"peloton:{p['peloton_workout_id']}",
                    "source": "peloton",
                    "name": p.get("title") or "Peloton Workout",
                    "activity_type": p.get("activity_type") or p.get("fitness_discipline"),
                    "start_time": p.get("start_time"),
                    "end_time": p.get("end_time"),
                    "timezone": p.get("timezone") or "Europe/London",
                    "duration_seconds": p.get("duration_seconds"),
                    "hard_sets": 0,
                })
    except Exception:
        logger.debug("muscle_heatmap peloton_workouts lookup skipped for user %s", user_id, exc_info=True)
        try:
            conn.execute("ROLLBACK TO SAVEPOINT mh_peloton_workouts")
            conn.execute("RELEASE SAVEPOINT mh_peloton_workouts")
        except Exception:
            pass

    kept_manual = [
        r for r in manual_rows
        if not ((r.get("source") or "manual") == "healthkit" and str(r.get("id")) in absorbed_hk)
    ]
    kept_oura = [r for r in oura_rows if str(r.get("id")) not in absorbed_oura]

    return compute_muscle_heatmap(
        set_rows=set_rows,
        manual_cardio_rows=kept_manual + peloton_cardio_rows,
        oura_rows=kept_oura,
        library_by_lower=library_by_lower,
        today=today,
        anatomy=anatomy,
        anatomy_source=anatomy_source,
    )
