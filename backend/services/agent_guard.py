"""What an agent may write (HUD-240): the server-side guards.

Agents' diaries and pages hold work notes, never a person's health data. The
rule is the email rule (CLAUDE.md, "Email"): no values, results, conditions,
medications or genotypes tied to someone (security checklist A6, decided by
the user). Talking about a nutrient, biomarker or substance as a topic is not
health data ("fixed the protein goal cap", "LDL reference ranges"), so those
words pass on their own (HUD-244) and are refused only with a number after
them, a "high/low" result, or a "his/her/my" in front. Conditions, medicine
names and genotypes are refused outright. An agent session holds the user's connector, so without a guard a diary
line is one paraphrase away from carrying his labs into a place built to be
read by every other agent. Each agent's instructions say the same thing;
this is the part that doesn't depend on an instruction being followed.

And agents' text is read by other agents and rendered for the operator, so
it is treated as untrusted input (the checklist's prompt-injection section):
one line, no raw HTML, no images, no control or bidi characters, and no link
except to an allowlisted origin.

Three entry points, each raising AgentWriteRefused:

  check_line(text)      a diary entry: one line, at most MAX_LINE characters
  check_page(text)      an agent's own wiki page body
  check_link(url)       a link attached to a diary entry (--link)

A refusal says why in general terms and never repeats the matched text: the
message reaches logs and the calling agent's transcript, and the point is
that the value goes nowhere. `code` is safe to log.

Where the vocabulary comes from (all in this repo):
  * services/biomarker_registry.py   REGISTRY display names and ids, SEED_ALIASES
  * services/absolute_risk.py        CONDITIONS
  * services/supplement_engine.py    GENETIC_CONDITION_EXCLUSIONS, SUPPLEMENT_DRUG_INTERACTIONS
  * services/glp1/catalog.py         every medicine's generic name and brands
plus EXTRA_TERMS below: common conditions and medicines the registries don't
name, and TOPIC_TERMS: words that are allowed alone. Erring towards refusal
is deliberate for the former; an agent refused by mistake refers to the work
by its issue (HUD-N) instead.

Pure: no database, no network.
"""

from __future__ import annotations

import os
import re
import unicodedata
from functools import lru_cache
from urllib.parse import urlsplit, unquote

MAX_LINE = 300
MAX_PAGE = 20_000
MAX_LINK = 500
MAX_LINKS = 3

# https only, and only these. Configure AGENT_GUARD_SITE_HOST / AGENT_GUARD_GITHUB_PREFIX
# to narrow links to your own deployment and GitHub organization.
_SITE_HOST = (urlsplit(os.getenv("FRONTEND_URL", "https://example.com")).hostname or "example.com").lower()
_GITHUB_PREFIX = os.getenv("AGENT_GUARD_GITHUB_PREFIX", "/").strip() or "/"
if not _GITHUB_PREFIX.startswith("/"):
    _GITHUB_PREFIX = "/" + _GITHUB_PREFIX
if not _GITHUB_PREFIX.endswith("/"):
    _GITHUB_PREFIX += "/"

LINK_ALLOWLIST = {
    "linear.app": "/",
    "github.com": _GITHUB_PREFIX,
    _SITE_HOST: "/",
}

NO_HEALTH_DATA = ("Agent diaries and pages hold no one's health data: no values or results, conditions, "
                  "medications or genotypes. Naming a nutrient or biomarker as a topic is fine. Refer to the "
                  "work by its issue (HUD-N) instead.")


class AgentWriteRefused(ValueError):
    """A refused agent write. `code` is a fixed string, safe to log; the
    message explains the rule without quoting the text that broke it."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ─── Health data ──────────────────────────────────────────────────────

# Numbers with a lab or clinical unit. Case-insensitive; each must follow a
# number. Left out on purpose because engineers use them every day: ms, %,
# MB/GB, s, px.
_UNITS = [
    r"mg\s*/\s*dl", r"mg\s*/\s*l", r"g\s*/\s*dl", r"g\s*/\s*l", r"mmol\s*/\s*l", r"mmol\s*/\s*mol",
    r"[uµμ]mol\s*/\s*l", r"nmol\s*/\s*l", r"pmol\s*/\s*l", r"[uµμ]g\s*/\s*l", r"[uµμ]g\s*/\s*dl",
    r"ng\s*/\s*ml", r"ng\s*/\s*dl", r"pg\s*/\s*ml", r"m?iu\s*/\s*m?l", r"m?u\s*/\s*l", r"meq\s*/\s*l",
    r"mm\s*hg", r"mm\s*/\s*hr?", r"bpm", r"beats?\s+per\s+minute", r"kcal", r"cal(?:orie)?s\b",
    r"mcg", r"[uµμ]g\b", r"mg\b", r"iu\b", r"kg(?:\s*/\s*m2)?", r"lbs?\b", r"stone\b",
    r"x?\s*10\^?\d+\s*/\s*l", r"fl\b", r"ml\s*/\s*min", r"drinks?\b", r"units?\s+of\s+alcohol",
    r"cigarettes?\b", r"servings?\b", r"cups?\s+of\s+coffee", r"hours?\s+(?:of\s+)?sleep",
]
_VALUE_RE = re.compile(
    r"(?<![\w.])[-+]?\d+(?:[.,]\d+)?\s*(?:" + "|".join(_UNITS) + r")(?![a-z])", re.IGNORECASE)
# Grams and litres only in lower case after a number ("30 g", "2 L" is upper
# but rare): "5G" and "4G" are networks.
_GRAMS_RE = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?\s*(?:g|ml|mL|L)(?![A-Za-z0-9])")

# Genotypes: an rsID with alleles, APOE status, ε-notation.
_GENOTYPE_RES = (
    re.compile(r"\brs\d{2,}\b\W{0,3}\(?\s*[ACGTDI]\s*[;/]?\s*[ACGTDI]?\s*\)?(?![A-Za-z])"),
    re.compile(r"\bapoe\s*[-:]?\s*[εe]?\s*[234]\b", re.IGNORECASE),
    re.compile(r"(?<![\w])[εe][234]\s*/\s*[εe][234]\b", re.IGNORECASE),
    re.compile(r"ε[234]"),
)

# Not in the registries, but the same rule.
EXTRA_TERMS = (
    # Conditions.
    "diabetes", "prediabetes", "hypertension", "hypotension", "hyperlipidemia", "dyslipidemia",
    "hypothyroidism", "hyperthyroidism", "depression", "depressive", "anxiety", "adhd", "autism",
    "bipolar", "schizophrenia", "insomnia", "sleep apnea", "asthma", "copd", "cancer", "tumor",
    "dementia", "alzheimer", "alzheimer's", "parkinson", "parkinson's", "stroke", "heart attack",
    "myocardial infarction", "atrial fibrillation", "afib", "arrhythmia", "obesity", "obese",
    "fatty liver", "lactose intolerant", "celiac", "coeliac", "nafld", "masld", "kidney disease", "ckd", "anemia", "anaemia", "gout",
    "arthritis", "osteoporosis", "migraine", "covid", "long covid",
    "diagnosed", "prescribed", "pregnant", "pregnancy",
    # Medicine classes and common medicines.
    "atorvastatin", "rosuvastatin", "simvastatin", "ezetimibe", "metformin",
    "sertraline", "fluoxetine", "escitalopram", "citalopram", "bupropion", "diazepam", "lorazepam", "melatonin", "finasteride", "minoxidil",
    "testosterone replacement", "trt", "levothyroxine", "lisinopril", "amlodipine", "losartan",
    "ibuprofen", "paracetamol", "acetaminophen", "semaglutide", "tirzepatide",
    # Brand names people actually say (security review, HUD-240).
    "lexapro", "zoloft", "prozac", "paxil", "celexa", "wellbutrin", "cymbalta", "effexor", "xanax",
    "valium", "ativan", "klonopin", "adderall", "ritalin", "concerta", "vyvanse", "lipitor", "crestor",
    "zocor", "zetia", "synthroid", "eliquis", "xarelto", "plavix", "jardiance", "farxiga", "januvia",
    "glucophage", "viagra", "cialis", "propecia", "accutane", "ambien", "lunesta", "seroquel", "abilify",
    "lamictal", "lyrica", "neurontin", "gabapentin", "humira", "advil", "tylenol", "motrin", "aleve",
    "nexium", "prilosec", "zyrtec", "claritin", "lisinopril", "norvasc", "cozaar", "repatha", "leqembi",
    # Drugs taken, rather than substances discussed.
    "psilocybin", "cocaine", "mdma", "ketamine", "opioid", "opioids",
)

# Words that pass on their own (HUD-244): a nutrient, substance, biomarker,
# medicine class or genetics term is a topic of the product, not a person's
# data. Refused only when tied to a person (_topic_in_context). The
# biomarker registry's names are topics too (see _vocabulary).
TOPIC_TERMS = (
    "alcohol", "caffeine", "nicotine", "cannabis", "marijuana", "thc", "cbd",
    "statin", "statins", "ssri", "ssris", "benzodiazepine", "benzodiazepines", "antibiotic", "antibiotics",
    "antidepressant", "antidepressants", "glp-1", "glp1",
    "pathogenic", "likely pathogenic", "carrier status", "polygenic risk",
    "a1c", "protein", "carbs", "fat", "fiber", "sodium", "sugar",
)


def _norm(term: str) -> str:
    return " ".join((term or "").lower().replace("_", " ").split())


@lru_cache(maxsize=1)
def _vocabulary() -> tuple[re.Pattern, re.Pattern, re.Pattern, re.Pattern, re.Pattern]:
    """(always-refused names, topic names, short acronyms, a short
    acronym with a number after it), compiled once.

    Fails loudly: if a registry can't be read the import of the guard fails
    and no agent write is accepted, rather than one passing unchecked."""
    from . import biomarker_registry as breg
    from .absolute_risk import CONDITIONS
    from .glp1.catalog import DRUGS
    from .supplement_engine import GENETIC_CONDITION_EXCLUSIONS, SUPPLEMENT_DRUG_INTERACTIONS

    topics: set[str] = {_norm(t) for t in TOPIC_TERMS}
    for cid, entry in breg.REGISTRY.items():
        topics.add(_norm(cid))
        topics.add(_norm(entry[0]))
    topics |= {_norm(k) for k in breg.SEED_ALIASES}
    terms: set[str] = set()
    terms |= {_norm(k) for k in CONDITIONS}
    for c in GENETIC_CONDITION_EXCLUSIONS.values():
        terms.add(_norm(c.get("condition_name", "")))
    for drugs in SUPPLEMENT_DRUG_INTERACTIONS.values():
        terms |= {_norm(d) for d in drugs}
    for d in DRUGS:
        terms.add(_norm(d.generic))
        terms |= {_norm(b) for b in d.brands}
    terms |= {_norm(t) for t in EXTRA_TERMS}
    terms.discard("")
    topics.discard("")
    skip = {"other", "other / investigational", "ratio", "total", "free", "active", "random",
            "fasting", "absolute", "serum", "compounded semaglutide", "compounded tirzepatide"}
    always_short = ("iron", "zinc", "urea", "gout", "afib", "copd", "ckd", "trt", "thc", "cbd", "mdma", "ssri")

    def clean(names: set[str]) -> set[str]:
        # Strip a lab's trailing qualifiers ("glucose, serum" -> "glucose") so
        # the core name is what's matched; drop anything that's left too generic.
        out: set[str] = set()
        for t in names:
            core = re.split(r"[,(]", t)[0].strip(" -:/")
            for cand in (t, core):
                if len(cand) >= 2 and not cand.isdigit():
                    out.add(cand)
        return out - skip

    def split(names: set[str]) -> tuple[set[str], set[str]]:
        # Short all-letter names (ALT, AST, TSH, ApoB, Hb...) count only when
        # written with a capital: "alt text" is not a liver enzyme. "abi" is
        # also an everyday engineering word.
        sh = {t for t in names if len(t) <= 4 and t.replace(" ", "").isalpha() and t not in always_short}
        sh.discard("abi")
        return names - sh, sh

    def long_rx(names: set[str]) -> re.Pattern:
        if not names:
            return re.compile(r"(?!x)x")
        return re.compile(
            r"(?<![a-z0-9])(?:" + "|".join(re.escape(t).replace(r"\ ", r"[\s-]+")
                                           for t in sorted(names, key=len, reverse=True)) + r")(?![a-z0-9])",
            re.IGNORECASE)

    def short_rx(names: set[str], tail: str = "") -> re.Pattern:
        if not names:
            return re.compile(r"(?!x)x")
        return re.compile(
            r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(t) for t in sorted(names, key=len, reverse=True))
            + r")" + (tail or r"(?![A-Za-z0-9])"), re.IGNORECASE)

    # TOPIC_TERMS win over the registries that also list them (the supplement
    # table names "statins" as a drug class).
    explicit = clean({_norm(t) for t in TOPIC_TERMS})
    long_a, short_a = split(clean(terms) - explicit)
    long_t, short_t = split(clean(topics) - (clean(terms) - explicit))
    all_short = short_a | short_t
    # Any short name in any case with a number after it: "ldl 190", "tsh 2.1".
    return (long_rx(long_a), long_rx(long_t), short_rx(short_a), short_rx(short_t),
            short_rx(all_short, r"\s*[:=]?\s*[-+]?\d"))


# A topic word is not health data until it is tied to a person or a result
# (HUD-244). Tied means: a number near it, a verdict or trend on it, or a
# person doing something with it. Clauses end at . ; or a line break.
_NUM_WORDS = (r"(?:ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen|twenty|thirty|forty|fifty|sixty|"
              r"seventy|eighty|ninety|hundred|thousand)")
_NUMBER = re.compile(r"\d|\b" + _NUM_WORDS + r"\b", re.IGNORECASE)
# Numbers that are engineering, not measurements.
_NOT_MEASURES = re.compile(
    r"\bHUD-\d+|#\d+|\bm\d+\b|\bv\d+(?:\.\d+)*\b|\b\d+-(?:day|week|step|file|row|test|card|page|line)s?\b|"
    r"\b\d+\s+(?:steps?|files?|rows?|tests?|cards?|pages?|lines?|PRs?|issues?|sources?|entries|items?|modes?|columns?|places|decimals?|recipes?|fields?|tables?|places|times|ways)\b|"
    r"\b(?:per|x|by)\s+\d+(?:\.\d+)?\b|\bto\s+\d+\s+decimals?\b|\b(?:PR|migration|commit|step|round)\s+[0-9a-f]+\b", re.IGNORECASE)
_TREND = (r"(?:high|low|elevated|raised|abnormal|borderline|critical|flagged|rose|fell|dropped|improved|improving|"
          r"worsened|spiked|jumped|doubled|trending|optimal|bad|higher|lower|increased|decreased|declined|[↑↓]|came\s+back|(?:went|goes|going|got|is|was)\s+"
          r"(?:up|down)|(?:up|down)\s+from|(?:above|below|out\s+of|within)\s+range|\([HL]\))")
_TREND_RE = re.compile(r"(?<![A-Za-z0-9])" + _TREND + r"(?![A-Za-z0-9])", re.IGNORECASE)
_BEFORE_PERSON = re.compile(
    r"(?<![A-Za-z0-9'])(?:his|her|my|their|your|mine|"
    r"the\s+(?:patient|user)['’]s|(?:patient|user)\s*#?\d+['’]?s?)\s+(?:[A-Za-z()-]+\s+){0,3}$",
    re.IGNORECASE)
_AFTER_PERSON = re.compile(r"^[,\s]*(?:for|of|from)\s+(?:him|her|them|"
                           r"the\s+(?:patient|user)|(?:patient|user)\s*#?\d+|me)\b", re.IGNORECASE)
# A person doing something with a clinical topic: "the patient drank alcohol", "he takes a statin".
_PERSON_DOES = re.compile(
    r"\b(?:he|she|they|i|(?:patient|user)\s*#?\d*)\s+(?:\w+\s+){0,2}?"
    r"(?:had|has|have|ate|eats|drank|drinks|drinking|quit|quits|takes|take|took|taking|uses|used|is|was|am|are|were|"
    r"on|logged|stopped|started|avoids|avoided|carries|got)\b[^.;\n]{0,40}$", re.IGNORECASE)
_ZYGOUS = re.compile(
    r"\b(?:(?:is|was|am|are|be)\s+(?:a\s+)?(?:(?:homo|hetero)zygous|carriers?)\b|"
    r"(?:homo|hetero)zygous\s+(?:for|at|in|carrier|variant|mutation)\b)", re.IGNORECASE)
_DIET_WORDS = {_norm(t) for t in TOPIC_TERMS}


def _clause(t: str, start: int, end: int) -> tuple[str, str]:
    """The text before and after [start, end) inside the same clause."""
    a = max(t.rfind(c, 0, start) for c in ".;\n") + 1
    ends = [i for i in (t.find(c, end) for c in ".;\n") if i >= 0]
    return t[a:start], t[end:min(ends) if ends else len(t)]


def _topic_in_context(t: str, long_t: re.Pattern, short_t: re.Pattern) -> str | None:
    """The refusal code if a topic word in t is tied to a person or a result, else None."""
    ms = [(m, True) for m in long_t.finditer(t)]
    ms += [(m, any(c.isupper() for c in m.group(0))) for m in short_t.finditer(t)]
    # Other topic names mask out ("HbA1c", "GLP-1" carry digits of their own).
    parts, last = [], 0
    for m, _ in sorted(ms, key=lambda x: x[0].start()):
        if m.start() >= last:
            parts += [t[last:m.start()], "_" * (m.end() - m.start())]
            last = m.end()
    masked = "".join(parts) + t[last:]
    # Bound the work: a clause full of topic words costs the same as a few.
    for m, cased in ms[:200]:
        word = _norm(m.group(0))
        diet = word in _DIET_WORDS
        pre, post = _clause(masked, m.start(), m.end())
        pre_c, post_c = _NOT_MEASURES.sub(" ", pre[-60:]), _NOT_MEASURES.sub(" ", post[:60])
        if _NUMBER.search(post_c[:12 if diet else 30]) or _NUMBER.search(pre_c[-12 if diet else -15:]):
            return "health_value"
        pre, post = _clause(t, m.start(), m.end())
        person = (_BEFORE_PERSON.search(pre[-60:]) or _AFTER_PERSON.search(post[:40])
                  or _PERSON_DOES.search(pre[-80:]))
        if person:
            return "health_term"
        if cased and not diet and (_TREND_RE.search(pre_c[-40:]) or _TREND_RE.search(post_c[:40])):
            return "health_term"
    return None


# Look-alike letters folded to Latin before matching, after NFKC (which
# folds width and compatibility forms but not scripts): a Greek capital
# alpha in "ΑpoB" is still ApoB. Greek epsilon is left alone: ε4 is matched
# as itself (_GENOTYPE_RES).
_HOMOGLYPHS = str.maketrans({
    # Greek capitals and the lower-case ones that pass for Latin.
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O",
    "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X", "ο": "o", "ι": "i", "κ": "k", "ν": "v", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x",
    # Cyrillic.
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T",
    "Х": "X", "У": "Y", "І": "I", "Ј": "J", "Ѕ": "S", "а": "a", "е": "e", "о": "o", "р": "p", "с": "c",
    "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "һ": "h", "ԁ": "d", "ԛ": "q", "ԝ": "w",
    # Others seen in spoofing lists.
    "ı": "i", "ȷ": "j", "ℓ": "l", "ꓲ": "I",
})

# Shapes of health data that aren't a word from a list.
_SHAPE_RES = (
    ("health_value", re.compile(  # 140/90 near BP or pressure, either side
        r"(?:\b(?:bp|pressure)\b[^\n]{0,20}?\b\d{2,3}\s*/\s*\d{2,3}\b)"
        r"|(?:\b\d{2,3}\s*/\s*\d{2,3}\b[^\n]{0,20}?\b(?:bp|pressure)\b)", re.IGNORECASE)),
    ("health_value", re.compile(r"\b(?:r?hrv?|heart\s*rate|pulse|vo2\s*max|spo2)\b\s*[:=]?\s*(?:of\s+|at\s+|was\s+|is\s+)?\d",
                                re.IGNORECASE)),
    ("health_value", re.compile(  # a percentage near body, fat or muscle
        r"(?:\b(?:body|fat|muscle|bf)\b[^\n]{0,20}?\d+(?:[.,]\d+)?\s*%)"
        r"|(?:\d+(?:[.,]\d+)?\s*%[^\n]{0,20}?\b(?:body|fat|muscle|bf)\b)", re.IGNORECASE)),
    ("health_genotype", re.compile(r"(?<![A-Za-z0-9])[A-Z]\d{2,4}[A-Z](?![A-Za-z0-9])")),   # C282Y
    ("health_genotype", re.compile(r"(?<![A-Za-z0-9])[cgp]\.\(?[A-Z*]?\d+")),               # c.1234A>G, p.Arg
    ("health_genotype", re.compile(r"\brs\d{2,}\b[^\n]{0,15}?(?<![A-Za-z0-9])[ACGT]{1,2}(?:\s*[;/]\s*[ACGT])?"
                                   r"(?![A-Za-z0-9])")),
    ("health_genotype", re.compile(r"(?<![A-Za-z0-9-])[A-Za-z][A-Za-z0-9]{1,9}\s+(?:gene\s+)?(?:variants?|mutations?|"
                                   r"deletions?|polymorphisms?|carrier)\b")),
)
# Engineering words that sit in front of "variant" without naming a gene.
_NOT_GENES = {"api", "ui", "ux", "url", "sql", "css", "mcp", "json", "http", "cli", "test", "button", "color",
              "colour", "theme", "style", "layout", "widget", "card", "page", "screen", "a", "an", "the", "this",
              "that", "each", "every", "one", "new", "old", "dark", "light", "mobile", "desktop", "ios", "web",
              "type", "enum", "font", "icon", "badge", "copy", "design", "row", "chart", "variant", "same"}


def _fold(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").translate(_HOMOGLYPHS)
    return re.sub("[\u00ad\u200b-\u200f\u2060\ufeff]", "", t)


def check_health(text: str, strict: bool = False) -> None:
    """Refuse text that looks like a person's health data. Never says what matched.

    strict=True is the email rule (CLAUDE.md, "Email"): there even a bare
    nutrient, biomarker or substance name is refused, because mail leaves
    the building. Diaries and pages use the default (HUD-244)."""
    t = _fold(text)
    for code, rx in _SHAPE_RES:
        for m in rx.finditer(t):
            if code == "health_genotype" and rx is _SHAPE_RES[-1][1] \
                    and m.group(0).split()[0].lower() in _NOT_GENES:
                continue
            what = "a genotype or variant" if code == "health_genotype" else "a health value"
            raise AgentWriteRefused(code, f"Refused: this looks like {what}. " + NO_HEALTH_DATA)
    if _VALUE_RE.search(t) or _GRAMS_RE.search(t):
        raise AgentWriteRefused("health_value", "Refused: this looks like a health value (a number with a "
                                "lab or clinical unit). " + NO_HEALTH_DATA)
    if any(r.search(t) for r in _GENOTYPE_RES) or _ZYGOUS.search(t):
        raise AgentWriteRefused("health_genotype", "Refused: this looks like a genotype. " + NO_HEALTH_DATA)
    long_a, long_t, short_a, short_t, short_value_re = _vocabulary()
    if short_value_re.search(t):
        raise AgentWriteRefused("health_value", "Refused: this looks like a health value (a biomarker with "
                                "a number). " + NO_HEALTH_DATA)
    if long_a.search(t) or any(any(c.isupper() for c in m.group(0)) for m in short_a.finditer(t)):
        raise AgentWriteRefused("health_term", "Refused: this names a condition, medication or supplement. "
                                + NO_HEALTH_DATA)
    if strict and (long_t.search(t) or any(any(c.isupper() for c in m.group(0)) for m in short_t.finditer(t))):
        raise AgentWriteRefused("health_term", "Refused: this names a biomarker, nutrient or substance. "
                                + NO_HEALTH_DATA)
    code = _topic_in_context(t, long_t, short_t)
    if code:
        raise AgentWriteRefused(code, "Refused: this ties a nutrient, biomarker or substance to a person "
                                "or a result. " + NO_HEALTH_DATA)


# ─── Markup and links ─────────────────────────────────────────────────

_LINE_BREAKS = re.compile(r"[\n\r  \u0085\v\f]")
_HTML = re.compile(r"<[/!?]?[A-Za-z]|&#|&[A-Za-z]+;")
_IMAGE = re.compile(r"!\s*\[")
_SCHEMES = re.compile(r"\b(?:javascript|vbscript|data|file|blob|about|mailto|ftp|http)\s*:", re.IGNORECASE)
_URL = re.compile(r"https://[^\s<>()\[\]\"'`]+", re.IGNORECASE)
_MD_LINK_TARGET = re.compile(r"\]\s*\(\s*([^)\s]*)")
_URL_CHARS = re.compile(r"^[A-Za-z0-9\-._~:/?#\[\]@!$&'*+,;=%]+$")


def check_link(url: str) -> str:
    """An allowlisted https URL, returned unchanged, or a refusal."""
    u = (url or "").strip()
    if not u or len(u) > MAX_LINK or not _URL_CHARS.match(u) or any(c in u for c in "()[]'\"`<>"):
        raise AgentWriteRefused("link", "Refused: links must be plain https URLs of at most "
                                f"{MAX_LINK} characters.")
    parts = urlsplit(u)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password or parts.port is not None:
        raise AgentWriteRefused("link", "Refused: links must be plain https URLs with no credentials or port.")
    prefix = LINK_ALLOWLIST.get(host)
    path = parts.path or "/"
    if prefix is None or not (path + ("/" if not path.endswith("/") else "")).startswith(prefix):
        raise AgentWriteRefused("link", "Refused: links may point only at allowlisted hosts.")
    check_health(unquote(u))
    return u


def _check_markup(text: str) -> None:
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") and c not in "\n\t" for c in text):
        raise AgentWriteRefused("control", "Refused: control, invisible or bidirectional characters "
                                "aren't allowed.")
    if _HTML.search(text):
        raise AgentWriteRefused("html", "Refused: raw HTML (and HTML entities) isn't allowed; write "
                                "plain markdown.")
    if _IMAGE.search(text):
        raise AgentWriteRefused("image", "Refused: images aren't allowed in agent text.")
    for target in _MD_LINK_TARGET.findall(text):
        check_link(target)
    stripped = _URL.sub(" ", text)
    # "//" outside an https URL is a protocol-relative or reference-style
    # link in waiting ("[x]: //evil.example"); nothing legitimate needs it.
    if "//" in stripped or "\\\\" in stripped:
        raise AgentWriteRefused("link", "Refused: '//' is only allowed inside an allowlisted https link.")
    if _SCHEMES.search(stripped) or re.search(r"\bwww\.", stripped, re.IGNORECASE):
        raise AgentWriteRefused("link", "Refused: links must be https URLs to allowlisted hosts.")
    for url in _URL.findall(text):
        check_link(url.rstrip(".,;:!"))


def check_line(text: str) -> str:
    """A diary entry: one line of at most MAX_LINE characters, no health data,
    no markup beyond plain markdown. Returns it stripped."""
    t = (text or "").strip()
    if not t:
        raise AgentWriteRefused("empty", "Refused: the entry is empty.")
    if _LINE_BREAKS.search(t):
        raise AgentWriteRefused("multiline", "Refused: a diary entry is one line. Write one entry per "
                                "thing that happened.")
    if len(t) > MAX_LINE:
        raise AgentWriteRefused("too_long", f"Refused: a diary entry is at most {MAX_LINE} characters "
                                f"(this one is {len(t)}). Say less, or link to where the detail lives.")
    _check_markup(t)
    check_health(t)
    return t


def check_page(text: str) -> str:
    """An agent's own wiki page body. Returns it with trailing space trimmed."""
    t = (text or "").rstrip()
    if len(t) > MAX_PAGE:
        raise AgentWriteRefused("too_long", f"Refused: an agent page is at most {MAX_PAGE} characters.")
    _check_markup(t)
    check_health(t)
    return t


# `team::Title` and `team/Title` name the shared team namespace (HUD-259); a
# page can't be titled so, in anyone's namespace, or a link to one would be
# ambiguous.
_TEAM_TITLE = re.compile(r"^\s*team\s*(?:::|/)", re.IGNORECASE)


def check_title(title: str) -> str:
    """An agent page title: one line, no markup, no health data, and not a
    date (diary pages are written only through diary_append)."""
    t = (title or "").strip()
    if not t or len(t) > 200 or _LINE_BREAKS.search(t):
        raise AgentWriteRefused("title", "Refused: a page title is one line of 1 to 200 characters.")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        raise AgentWriteRefused("title", "Refused: dated pages are the diary; write to it with diary_append.")
    if t.startswith("__") or "[[" in t or "]]" in t or _TEAM_TITLE.match(t):
        raise AgentWriteRefused("title", "Refused: that title is reserved.")
    _check_markup(t)
    check_health(t)
    return t


def format_entry(line: str, links: list[str]) -> str:
    """A checked line with its checked links appended as markdown links."""
    if len(links) > MAX_LINKS:
        raise AgentWriteRefused("link", f"Refused: at most {MAX_LINKS} links per entry.")
    out = check_line(line)
    for url in links:
        u = check_link(url)
        parts = urlsplit(u)
        label = (parts.hostname or "") + (parts.path.rstrip("/") or "")
        out += f" [{label[:80]}]({u})"
    return out
