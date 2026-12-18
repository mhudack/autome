"""The demo's data is synthetic by construction, and its AI answers come from
it alone (HUD-30, D-04 and D-05).

D-04
  * The generator imports nothing that reads a database or the network, and
    reads no file at all.
  * Regenerating into a temp directory reproduces the committed fixtures byte
    for byte. A hand edit, or anything pasted from a real record, fails here.
  * No real name, place or address from CLAUDE.md; every email is
    @example.com/.org; "Demo" is in the display name.
  * Every person-id field is the sentinel -1; no other *_id key exists
    unreviewed.
  * No secret-shaped string.
  * Labs agree with themselves: flag from range, derived markers computed,
    units and categories the registry's canonical ones.
  * PGx: every diplotype maps to its phenotype by an independent CPIC table.

D-05
  * Every number in every answer is recomputed from the fixtures by its
    recorded derivation, or appears in them verbatim.
  * Every gene an answer names carries the fixture's diplotype and phenotype.
  * Every date is a `{{day:N}}` placeholder inside the fixtures' year.
  * The model id and prompt are committed beside the answers.

`python backend/routers/test_demo_fixtures.py`.
"""

import ast
import filecmp
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

DATA = ROOT / "backend" / "data" / "demo"
GEN = ROOT / "scripts" / "gen_demo_fixtures.py"
GENERATED = ("persona.json", "daily.json", "workouts.json", "labs.json", "pgx.json", "journal.json")


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def walk(obj, path=""):
    """(path, key, value) for every key in a JSON tree, and (path, None, v)
    for every leaf string or number."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path, k, v
            yield from walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, None, obj


# ── D-04 ───────────────────────────────────────────────────────────────────

def test_generator_imports_nothing_that_reaches_data():
    tree = ast.parse(GEN.read_text())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mods.add((node.module or "").split(".")[0])
    banned = {"backend", "database", "psycopg", "psycopg2", "sqlite3", "httpx", "requests",
              "urllib", "socket", "subprocess", "mcp_server", "anthropic", "os", "glob", "shutil"}
    assert not (mods & banned), f"generator imports {sorted(mods & banned)}"
    assert mods <= {"__future__", "argparse", "json", "math", "random", "sys", "pathlib"}, sorted(mods)


def test_generator_reads_no_file():
    tree = ast.parse(GEN.read_text())
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            calls.add(getattr(f, "attr", None) or getattr(f, "id", None))
    for bad in ("open", "read_text", "read_bytes", "load", "loads", "glob", "iterdir", "urlopen"):
        assert bad not in calls, f"generator calls {bad}()"
    src = GEN.read_text()
    for bad in ('"/data', "'/data", "~/.claude", ".vcf", "genome.computer", "Random()", "expanduser", "environ"):
        assert bad not in src, f"generator mentions {bad}"
    assert "random.Random(SEED)" in src and "SEED = 30" in src


def test_regenerating_reproduces_the_committed_fixtures_byte_for_byte():
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run([sys.executable, "-I", str(GEN), "--out", d], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        produced = sorted(p.name for p in Path(d).iterdir())
        assert produced == sorted(GENERATED), produced
        _, mismatch, errors = filecmp.cmpfiles(d, DATA, GENERATED, shallow=False)
        assert not mismatch and not errors, f"committed fixtures differ from the generator: {mismatch or errors}"


DENY_WORDS = ["Daniel"]
DENY_SUBSTRINGS = ["fulldna", "/data/", "openclaw"]


def _all_text(name):
    """The file's text. In answers.json the `written` statement names the
    product to say its tools weren't used; it is checked on its own below."""
    if name == "answers.json":
        a = load(name)
        assert a["written"].startswith("Written on ") and "No Autome tool" in a["written"]
        a.pop("written")
        return json.dumps(a, ensure_ascii=False)
    return (DATA / name).read_text(encoding="utf-8")


def test_no_real_names_places_or_domains():
    for name in GENERATED + ("answers.json",):
        text = _all_text(name)
        for w in DENY_WORDS:
            assert not re.search(rf"\b{w}\b", text, re.I), f"{name} contains {w!r}"
        for s in DENY_SUBSTRINGS:
            assert s.lower() not in text.lower(), f"{name} contains {s!r}"


def test_every_email_is_an_example_address_and_the_name_says_demo():
    found = []
    for name in GENERATED + ("answers.json",):
        for addr in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", _all_text(name)):
            found.append(addr)
            assert re.search(r"@example\.(com|org)$", addr), f"{name}: {addr}"
    assert found == ["robin.sample@example.com"], found
    p = load("persona.json")["persona"]
    assert "Demo" in p["display_name"], p["display_name"]
    assert p["photo"] is None and p["address"] is None
    assert p["user_id"] == -1


PERSON_KEYS = {"user_id", "owner", "owner_id", "person_id", "inviter_user_id", "account_id"}
REVIEWED_ID_KEYS = {"canonical_id"}


def test_person_ids_are_the_sentinel():
    for name in GENERATED + ("answers.json",):
        for path, key, value in walk(load(name)):
            if key is None:
                continue
            if key in PERSON_KEYS or key.endswith("user_id"):
                assert value == -1, f"{name}{path}.{key} = {value!r}"
            elif key.endswith("_id") and key not in REVIEWED_ID_KEYS:
                raise AssertionError(f"{name}{path}.{key}: an id key nobody reviewed")


SECRETS = [r"sk-ant-", r"phc_", r"eyJ[\w-]{8,}\.[\w-]{8,}", r"\bBearer\s", r"AKIA[0-9A-Z]{12}",
           r"ghp_[\w]{20}", r"xox[bp]-", r"-----BEGIN", r"\b[0-9a-f]{32,}\b", r"wh_[a-z0-9]{8}"]


def test_no_secret_shaped_strings():
    for name in GENERATED + ("answers.json",):
        text = _all_text(name)
        for pat in SECRETS:
            assert not re.search(pat, text), f"{name} matches {pat}"


def test_markers_are_on_every_file():
    for name in GENERATED + ("answers.json",):
        assert load(name)["marker"] == "SYNTHETIC DEMO FIXTURE", name


def _registry():
    from backend.services.biomarker_registry import REGISTRY
    return REGISTRY


def test_labs_agree_with_themselves_and_the_registry():
    reg = _registry()
    reports = load("labs.json")["reports"]
    assert len(reports) == 3
    age = load("persona.json")["persona"]["age_years"]
    for rep in reports:
        res = {r["canonical_id"]: r for r in rep["results"]}
        for r in rep["results"]:
            lo, hi, v = r["range_low"], r["range_high"], r["value"]
            expect = "L" if lo is not None and v < lo else "H" if hi is not None and v > hi else None
            assert r["flag"] == expect, (rep["day"], r["name"], v, lo, hi, r["flag"])
            assert lo is None or hi is None or lo < hi, r
            entry = reg.get(r["canonical_id"])
            assert entry, f"{r['canonical_id']} is not a registry id"
            assert r["unit"] == entry[2], (r["canonical_id"], r["unit"], entry[2])
            assert r["category"] == entry[3], (r["canonical_id"], r["category"], entry[3])
        v = lambda k: res[k]["value"]  # noqa: E731
        assert abs(v("non_hdl_cholesterol") - (v("total_cholesterol") - v("hdl_cholesterol"))) <= 0.051
        assert abs(v("total_cholesterol") - (v("ldl_cholesterol") + v("hdl_cholesterol") + v("triglycerides") / 2.2)) <= 0.051
        assert abs(v("haematocrit") - v("haemoglobin") * 0.003) <= 0.02
        scr = v("creatinine") / 88.4
        a = age - (1 if rep["day"] < -200 else 0)
        egfr = 142 * min(scr / 0.7, 1) ** -0.241 * max(scr / 0.7, 1) ** -1.2 * 0.9938 ** a * 1.012
        assert abs(v("egfr") - egfr) <= 1.0, (v("egfr"), egfr)


def test_food_adds_up():
    for row in load("daily.json")["rows"]:
        kcal = 4 * row["protein_g"] + 4 * row["carbs_g"] + 9 * row["fat_g"] + 98 * row["alcohol_drinks"]
        assert abs(row["calories"] - kcal) <= 9, row


# An independent CPIC table, written here rather than imported, so a mistake
# in the generator's rules can't pass by agreeing with itself.
CPIC = {
    "CYP2C19": {"*1/*1": "Normal metabolizer", "*1/*17": "Rapid metabolizer", "*17/*17": "Ultrarapid metabolizer",
                "*1/*2": "Intermediate metabolizer", "*1/*3": "Intermediate metabolizer",
                "*2/*17": "Intermediate metabolizer", "*3/*17": "Intermediate metabolizer",
                "*2/*2": "Poor metabolizer", "*2/*3": "Poor metabolizer", "*3/*3": "Poor metabolizer"},
    "CYP2C9": {"*1/*1": ("Normal metabolizer", 2.0), "*1/*2": ("Intermediate metabolizer", 1.5),
               "*1/*3": ("Intermediate metabolizer", 1.0), "*2/*2": ("Intermediate metabolizer", 1.0),
               "*2/*3": ("Poor metabolizer", 0.5), "*3/*3": ("Poor metabolizer", 0.0)},
    "CYP2D6": {"*1/*1": ("Normal metabolizer", 2.0), "*1/*2": ("Normal metabolizer", 2.0),
               "*2/*2": ("Normal metabolizer", 2.0), "*1/*41": ("Normal metabolizer", 1.5),
               "*2/*41": ("Normal metabolizer", 1.5), "*1/*10": ("Normal metabolizer", 1.25),
               "*1/*4": ("Intermediate metabolizer", 1.0), "*2/*4": ("Intermediate metabolizer", 1.0),
               "*41/*41": ("Intermediate metabolizer", 1.0), "*4/*41": ("Intermediate metabolizer", 0.5),
               "*4/*10": ("Intermediate metabolizer", 0.25), "*4/*4": ("Poor metabolizer", 0.0),
               "*4/*5": ("Poor metabolizer", 0.0), "*1/*5": ("Intermediate metabolizer", 1.0),
               "*2/*5": ("Intermediate metabolizer", 1.0)},
    "CYP3A5": {"*3/*3": "Poor metabolizer", "*1/*3": "Intermediate metabolizer", "*1/*1": "Normal metabolizer"},
    "SLCO1B1": {"*1/*1": "Normal function", "*1/*5": "Decreased function", "*1/*15": "Decreased function",
                "*5/*15": "Poor function", "*15/*15": "Poor function", "*5/*5": "Poor function"},
    "ABCG2": {"rs2231142 G/G": "Normal function", "rs2231142 G/T": "Decreased function",
              "rs2231142 T/T": "Poor function"},
    "TPMT": {"*1/*1": "Normal metabolizer", "*1/*3A": "Intermediate metabolizer",
             "*1/*3C": "Intermediate metabolizer", "*1/*2": "Intermediate metabolizer"},
    "DPYD": {"Reference/Reference": ("Normal metabolizer", 2.0)},
}


def test_pgx_phenotypes_follow_from_diplotypes():
    genes = load("pgx.json")["genes"]
    assert len(genes) >= 5
    for g in genes:
        table = CPIC[g["gene"]]
        assert g["diplotype"] in table, f"{g['gene']} {g['diplotype']}: not in the independent table; add it after checking CPIC"
        expect = table[g["diplotype"]]
        if isinstance(expect, tuple):
            assert (g["phenotype"], g["activity_score"]) == expect, (g["gene"], g["diplotype"], g["phenotype"], g["activity_score"])
        else:
            assert g["phenotype"] == expect, (g["gene"], g["diplotype"], g["phenotype"])
        if g["gene"] in ("SLCO1B1", "ABCG2"):
            assert g["guidance"] == [], f"{g['gene']}'s statin guidance belongs in 'statins'"
        else:
            assert g["guidance"] and all(x["source"] == "CPIC" for x in g["guidance"]), g["gene"]
        for x in g["guidance"]:
            assert x["text"].startswith(("Prescribe", "Avoid", "Increase", "Reduce", "Consider", "For ", "Start", "No ")), \
                (g["gene"], x["text"])


# An independent statin table (CPIC 2022, PMC9035072), written from the
# guideline rather than imported, including the two combined-genotype drugs.
# Function codes: N normal, D decreased, P poor; CYP2C9 N/I/P metabolizer.
_USUAL = "Prescribe the usual starting dose."
_CAP20_ALT = "Prescribe 20 mg a day or less as a starting dose; if more is needed, consider an alternative statin or combination therapy."
SLCO1B1_ONLY = {
    "Simvastatin": {"N": _USUAL, "D": "Prescribe an alternative statin; if simvastatin is used, under 20 mg a day.", "P": "Prescribe an alternative statin."},
    "Atorvastatin": {"N": _USUAL, "D": "Prescribe 40 mg a day or less as a starting dose; myopathy risk may rise at 40 mg.",
                     "P": "Prescribe 20 mg a day or less as a starting dose; if more is needed, consider rosuvastatin or combination therapy."},
    "Lovastatin": {"N": _USUAL, "D": "Prescribe an alternative statin; if lovastatin is used, 20 mg a day or less.", "P": "Prescribe an alternative statin."},
    "Pitavastatin": {"N": _USUAL, "D": "Prescribe 2 mg a day or less as a starting dose; if more is needed, consider an alternative statin or combination therapy.",
                     "P": "Prescribe 1 mg a day or less as a starting dose; if more is needed, consider an alternative statin or combination therapy."},
    "Pravastatin": {"N": _USUAL, "D": "Prescribe the usual starting dose; myopathy risk may rise above 40 mg a day.",
                    "P": "Prescribe 40 mg a day or less as a starting dose; if 40 mg is tolerated but more is needed, consider a higher dose, an alternative statin or combination therapy."},
}
ROSUVASTATIN = {  # (SLCO1B1, ABCG2)
    ("N", "N"): _USUAL, ("N", "D"): _USUAL, ("N", "P"): "Prescribe 20 mg a day or less as a starting dose.",
    ("D", "N"): "Prescribe the usual starting dose; myopathy risk may rise above 20 mg a day.",
    ("D", "D"): "Prescribe the usual starting dose; myopathy risk may rise above 20 mg a day.",
    ("D", "P"): "Prescribe 10 mg a day or less as a starting dose.",
    ("P", "N"): "Prescribe 20 mg a day or less as a starting dose.",
    ("P", "D"): "Prescribe 20 mg a day or less as a starting dose.",
    ("P", "P"): "Prescribe 10 mg a day or less as a starting dose.",
}
FLUVASTATIN = {  # (CYP2C9, SLCO1B1)
    ("N", "N"): _USUAL, ("I", "N"): "Prescribe 40 mg a day or less as a starting dose.", ("P", "N"): _CAP20_ALT,
    ("N", "D"): "Prescribe the usual starting dose; myopathy risk may rise above 40 mg a day.", ("I", "D"): _CAP20_ALT,
    ("P", "D"): "Prescribe an alternative statin.",
    ("N", "P"): "Prescribe 40 mg a day or less as a starting dose.", ("I", "P"): "Prescribe an alternative statin.", ("P", "P"): "Prescribe an alternative statin.",
}


def _code(phenotype):
    return {"Normal function": "N", "Decreased function": "D", "Poor function": "P",
            "Normal metabolizer": "N", "Intermediate metabolizer": "I", "Poor metabolizer": "P"}[phenotype]


def test_statin_guidance_follows_the_genotypes():
    pgx = load("pgx.json")
    ph = {g["gene"]: _code(g["phenotype"]) for g in pgx["genes"]}
    statins = {s["drugs"]: s for s in pgx["statins"]}
    assert set(statins) == set(SLCO1B1_ONLY) | {"Rosuvastatin", "Fluvastatin"}, sorted(statins)
    for drug, rows in SLCO1B1_ONLY.items():
        assert statins[drug]["text"] == rows[ph["SLCO1B1"]], (drug, statins[drug]["text"])
        assert statins[drug]["genes"] == ["SLCO1B1"]
    assert statins["Rosuvastatin"]["text"] == ROSUVASTATIN[(ph["SLCO1B1"], ph["ABCG2"])]
    assert statins["Rosuvastatin"]["genes"] == ["SLCO1B1", "ABCG2"]
    assert statins["Fluvastatin"]["text"] == FLUVASTATIN[(ph["CYP2C9"], ph["SLCO1B1"])]
    assert statins["Fluvastatin"]["genes"] == ["CYP2C9", "SLCO1B1"]


def test_the_generator_agrees_with_the_statin_table_for_every_combination():
    """The unseeded rows too: every SLCO1B1 × ABCG2 and CYP2C9 × SLCO1B1
    combination, not only the one the seed drew."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_demo", GEN)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    for (slco, abcg2), text in ROSUVASTATIN.items():
        assert gen.rosuvastatin(slco, abcg2) == text, (slco, abcg2)
    for (cyp, slco), text in FLUVASTATIN.items():
        assert gen.fluvastatin(cyp, slco) == text, (cyp, slco)
    for drug, rows in SLCO1B1_ONLY.items():
        assert gen.STATIN_SLCO1B1[drug] == rows, drug


# ── D-05 ───────────────────────────────────────────────────────────────────

NUM = re.compile(r"(?<![\w*.:/])\d+(?:\.\d+)?(?![\w*]|:\d)")
PLACEHOLDER = re.compile(r"\{\{day:(-?\d{1,3})\}\}")


def _rows(source):
    if source == "daily":
        return load("daily.json")["rows"]
    if source == "workouts":
        return load("workouts.json")["workouts"]
    raise KeyError(source)


def _where(rows, where):
    if not where:
        return rows
    field, op, val = where
    ops = {"==": lambda a: a == val, ">=": lambda a: a >= val, "<=": lambda a: a <= val}
    return [r for r in rows if ops[op](r[field])]


def _pace(sec):
    s = int(round(sec))
    return f"{s // 60}:{s % 60:02d}"


def compute(fact):
    src = fact["source"]
    if src in ("daily", "workouts"):
        rows = _rows(src)
        inside = [r for r in rows if fact["from"] <= r["day"] <= fact["to"]]
        if fact["agg"] == "mean_outside":
            inside = [r for r in rows if not (fact["from"] <= r["day"] <= fact["to"])]
        inside = _where(inside, fact.get("where"))
        agg = fact["agg"]
        if agg == "count":
            return len(inside)
        if agg == "per_n_days_outside":
            # Rows outside the window, per n days of the rest of the year.
            outside = [r for r in rows if not (fact["from"] <= r["day"] <= fact["to"])]
            days_outside = len(load("daily.json")["rows"]) - (fact["to"] - fact["from"] + 1)
            return len(outside) / days_outside * fact["n"]
        vals = [r[fact["field"]] for r in inside if r[fact["field"]] is not None]
        if agg in ("mean", "mean_outside"):
            m = sum(vals) / len(vals)
            if fact.get("format") == "hm":
                mins = int(round(m * 60))
                return f"{mins // 60}h {mins % 60:02d}m"
            return m
        if agg == "per_week":
            return sum(vals) / len(inside) * 7
        if agg == "mean_pace":
            secs = [int(v.split(":")[0]) * 60 + int(v.split(":")[1]) for v in vals]
            return _pace(sum(secs) / len(secs))
        raise KeyError(agg)
    if src == "labs":
        rep = load("labs.json")["reports"][fact["report"]]
        r = next(x for x in rep["results"] if x["canonical_id"] == fact["canonical_id"])
        return r[fact["field"]]
    if src == "pgx" and "statin" in fact:
        st = next(x for x in load("pgx.json")["statins"] if x["drugs"] == fact["statin"])
        assert fact["contains"] in st["text"], (fact["statin"], fact["contains"], st["text"])
        return fact["text"]
    if src == "pgx":
        g = next(x for x in load("pgx.json")["genes"] if x["gene"] == fact["gene"])
        if fact["field"] == "guidance":
            text = " ".join(x["text"] for x in g["guidance"])
            assert fact["contains"] in text, (fact["gene"], fact["contains"])
            return fact["text"]
        return g[fact["field"]]
    if src == "journal":
        pg = next(x for x in load("journal.json")["pages"] if x["day"] == fact["day"])
        assert fact["contains"] in pg["body"], fact
        return fact["text"]
    raise KeyError(src)


def _matches(stated: str, value) -> bool:
    if isinstance(value, str):
        return stated == value
    decimals = len(stated.split(".")[1]) if "." in stated else 0
    return abs(float(stated) - float(value)) <= 0.5 * 10 ** -decimals + 1e-9


def _fixture_numbers() -> set:
    out = set()
    for name in GENERATED:
        for _, key, value in walk(load(name)):
            if key is not None:
                continue
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                out.add(float(value))
            elif isinstance(value, str):
                out.update(float(m) for m in NUM.findall(value))
    return out


def test_every_fact_recomputes_from_the_fixtures():
    for a in load("answers.json")["answers"]:
        assert a["facts"], a["slug"]
        for f in a["facts"]:
            got = compute(f)
            assert _matches(f["text"], got), f"{a['slug']}: says {f['text']}, fixtures give {got}"
            assert re.search(rf"(?<![\w.]){re.escape(f['text'])}(?![\w]|\.\d)", a["answer"]), \
                f"{a['slug']}: fact {f['text']} isn't in the answer"


def test_every_number_in_an_answer_is_accounted_for():
    literal = _fixture_numbers()
    for a in load("answers.json")["answers"]:
        text = PLACEHOLDER.sub(" ", a["answer"])
        facts = {f["text"] for f in a["facts"]}
        for f in sorted(facts, key=len, reverse=True):
            text = re.sub(rf"(?<![\w.]){re.escape(f)}(?![\w]|\.\d)", " ", text)
        stray = [n for n in NUM.findall(text) if float(n) not in literal]
        assert not stray, f"{a['slug']}: numbers from nowhere: {stray}"


def test_dates_are_placeholders_inside_the_year():
    for a in load("answers.json")["answers"]:
        for m in PLACEHOLDER.finditer(a["answer"]):
            assert -364 <= int(m.group(1)) <= 0, (a["slug"], m.group(0))
        months = r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d"
        assert not re.search(months, a["answer"]), f"{a['slug']}: a literal date"
        assert not re.search(r"\b20\d\d\b", a["answer"]), f"{a['slug']}: a literal year"


def test_genes_named_carry_the_fixture_call():
    genes = load("pgx.json")["genes"]
    for a in load("answers.json")["answers"]:
        plain = a["answer"].replace("\\*", "*")
        for g in genes:
            if re.search(rf"\b{g['gene']}\b", plain):
                assert g["diplotype"] in plain, (a["slug"], g["gene"], g["diplotype"])
                assert g["phenotype"].lower() in plain.lower(), (a["slug"], g["gene"], g["phenotype"])
        for gene in re.findall(r"\b(CYP\w+|SLCO1B1|ABCG2|TPMT|DPYD|VKORC1|NUDT15|HLA-\w+|UGT1A1)\b", plain):
            assert any(g["gene"] == gene for g in genes), f"{a['slug']} names {gene}, not in the fixture"


def test_no_names_or_links_outside_the_persona():
    for a in load("answers.json")["answers"]:
        text = a["answer"] + a["question"]
        assert "http" not in text and "@" not in text and "](" not in text, a["slug"]
        for w in DENY_WORDS:
            assert not re.search(rf"\b{w}\b", text, re.I), (a["slug"], w)


def test_model_and_prompt_are_committed():
    a = load("answers.json")
    assert a["model"] == "claude-opus-5-5", a["model"]
    prompt = (DATA / "answers_prompt.md").read_text()
    assert "claude-opus-5-5" in prompt
    for ans in a["answers"]:
        assert ans["question"] in prompt, ans["question"]


def test_served_answers_have_dates_and_no_facts():
    from datetime import date
    from backend.services import demo_fixtures as fx
    body = json.loads(fx.payload("answers", date(2026, 10, 11))[0])
    assert body["model_name"] == "Claude Opus 5.5"
    for a in body["answers"]:
        assert "{{" not in a["answer"], a["slug"]
        assert "facts" not in a, a["slug"]
    first = next(a for a in body["answers"] if a["slug"] == "hrv-alcohol")
    assert "Apr 9, 2026" in first["answer"], first["answer"][:120]


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
