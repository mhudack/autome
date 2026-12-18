"""The genome_array domain's half of the import kit: providers, the oracle,
the load scenarios and the reference self-checks.

The oracle reads each case's `case.json` (named loci) and `oracle.tsv`
(filler sites), both written by scripts/gen_array_fixtures.py from the
genetics rules (spec §4.3, §10) and the geneticist's table — not from the
importer — and holds the importer's records to them site by site.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REF = HERE / "_reference"
ROOT = HERE.parents[2]

# The closed set the importer must use (spec §3; lead's brief).
REASONS = frozenset({
    "no_call", "nonref_het", "strand_mismatch", "non_acgt", "indel_unresolved",
    "discordant_probes", "duplicate", "liftover_unmapped", "liftover_multimap",
    "liftover_other_chrom", "liftover_alt_contig", "par_out_of_range",
    "heterozygous_haploid", "invalid_row", "apoe_withheld",
})
# Reasons whose row stays as a `./.` record: the site is on the chip.
NO_CALL_REASONS = frozenset({"no_call", "nonref_het", "strand_mismatch", "non_acgt",
                             "heterozygous_haploid", "discordant_probes", "apoe_withheld"})
# Every `./.` row records one of these in no_call_reason (HUD-71 §3.2); a
# position-only row (liftover_other_chrom) is the one addition.
ROW_REASONS = NO_CALL_REASONS | {"liftover_other_chrom"}
CHROMS = {f"chr{c}" for c in list(range(1, 23)) + ["X", "Y", "M"]}
GENOTYPES = {"0/0": "homozygous_ref", "0/1": "heterozygous", "1/1": "homozygous_alt",
             "0": "homozygous_ref", "1": "hemizygous", "./.": "missing", ".": "missing"}
MISSING = {"./.", "."}
RSID = re.compile(r"^(rs|i)[0-9]{1,10}$")


def meta() -> dict:
    return json.loads((REF / "loci.json").read_text())


# ------------------------------------------------------------ providers --

def norm_chrom(c) -> str:
    c = str(c)
    c = c[3:] if c.lower().startswith("chr") else c
    return "MT" if c.upper() in ("M", "MT") else c.upper()


class SliceReference:
    """`bases(loci)` over the committed GRCh38 FASTA slice. Written here,
    independently of the importer's own FastaSliceReference, and strict: a
    locus outside the slice raises, because an importer asking for one is
    asking for a base the fixture never promised."""

    def __init__(self, path: Path = REF / "grch38.slice.fa"):
        self.records = []
        name, seq = None, []
        for line in Path(path).read_text().splitlines():
            if line.startswith(">"):
                if name:
                    self.records.append(self._rec(name, "".join(seq)))
                name, seq = line[1:].strip(), []
            elif line.strip():
                seq.append(line.strip().upper())
        if name:
            self.records.append(self._rec(name, "".join(seq)))
        self.asked: list = []

    @staticmethod
    def _rec(name, seq):
        chrom, span = name.split(":")
        start, end = (int(x) for x in span.split("-"))
        return chrom, start, end, seq

    def base(self, chrom, pos):
        c = norm_chrom(chrom)
        for rc, s, e, seq in self.records:
            if rc == c and s <= int(pos) <= e:
                return seq[int(pos) - s]
        return None

    def bases(self, loci):
        out = {}
        missing = []
        for chrom, pos in loci:
            self.asked.append((chrom, pos))
            b = self.base(chrom, pos)
            if b is None:
                missing.append(f"{chrom}:{pos}")
            else:
                out[(chrom, pos)] = b
        if missing:
            raise KeyError(f"reference asked for {len(missing)} position(s) outside the fixture slice, "
                           f"e.g. {missing[:3]}")
        return out


def production_liftover():
    """The importer's own chain parser over the committed slice (pinned to
    the slice's recorded SHA-256, the same fail-closed path as production)."""
    from backend.services.imports.genome_array import ChainLiftover
    m = meta()
    return ChainLiftover.from_file(REF / m["chain"]["slice"], expected_sha256=m["chain"]["slice_sha256"])


_CONTROL = None
_GEN = None


def generator():
    global _GEN
    if _GEN is None:
        spec = importlib.util.spec_from_file_location("gen_array_fixtures", ROOT / "scripts" / "gen_array_fixtures.py")
        _GEN = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_GEN)
    return _GEN


def _allele_set_control():
    global _CONTROL
    if _CONTROL is None:
        gen = generator()
        _c37, _p37, c38, p38 = gen.allele_set_control(gen.Reference())
        _CONTROL = ("chr" + c38, p38)
    return _CONTROL


PANEL_SLICE = REF / "panel_alleles.slice.tsv"


class LociAlleles:
    """`alleles(loci)` → {(chrom, pos): {alleles}}: the known-allele-set
    provider (review G5). Ensembl's GRCh38 allele strings in loci.json (and
    one T>C entry for the PRS case's union control) stand in for ClinVar and
    PharmCAT; the PRS panels are the importer's own provider over the
    committed slice (`prs=True`), so its union and its APOE-region rule are
    the production code's."""

    def __init__(self, prs: bool = True):
        self.table = {}
        for rec in meta()["loci"]:
            g, a = rec.get("grch38"), rec.get("allele_string38")
            if rec.get("kind") != "snv" or not g or not a:
                continue
            letters = a.split("/")
            if all(len(x) == 1 and x in "ACGT" for x in letters):
                chrom = "chrM" if g["chrom"] == "MT" else "chr" + g["chrom"]
                self.table[(chrom, g["start"])] = set(letters)
        # G5's equality control: a T site whose known set is {T, A, C}.
        self.table[_allele_set_control()] = {"T", "A", "C"}
        gen = generator()
        for k, v in gen.prs_clinvar_stand_in(gen.Reference()).items():
            self.table.setdefault(k, set()).update(v)
        self.prs = None
        if prs:
            from backend.services.imports.genome_array.known_alleles import KnownAlleles
            self.prs = KnownAlleles(prs_table=PANEL_SLICE, log=lambda _m: None)
        self.asked: list = []

    def alleles(self, loci):
        loci = list(loci)
        self.asked += loci
        out = {k: set(self.table[k]) for k in loci if k in self.table}
        if self.prs is not None:
            for k, v in self.prs.alleles(loci).items():
                out.setdefault(k, set()).update(v)
        return out


_LIFT = None


def providers() -> dict:
    global _LIFT
    if _LIFT is None:
        _LIFT = production_liftover()
    return {"liftover": _LIFT, "reference": SliceReference(), "alleles": LociAlleles()}


# --------------------------------------------------------------- oracle --

def _expectations(case) -> list[dict]:
    o = case.get("oracle") or {}
    sites = list(o.get("sites", []))
    filler = o.get("filler")
    if filler:
        path = case["_dir"] / filler["file"]
        lines = path.read_text().splitlines()
        cols = lines[0].split("\t")
        for ln in lines[1:]:
            v = dict(zip(cols, ln.split("\t")))
            e = {"status": v["status"]}
            for k in ("genotype", "zygosity", "alt", "reason"):
                if v.get(k):
                    e[k] = v[k]
            sites.append({"id": v["id"], "chrom": v["chrom"] or None,
                          "pos": int(v["pos"]) if v["pos"] else None, "expect": e})
    return sites


def _check_record(rec, e) -> list[str]:
    out = []
    v = rec.values
    for k in ("genotype", "zygosity", "alt", "ref"):
        if k in e and v.get(k) != e[k]:
            out.append(f"{k} {v.get(k)!r}, expected {e[k]!r}")
    if v.get("no_call_reason") is not None:
        out.append(f"a call with no_call_reason {v.get('no_call_reason')!r}")
    if "strand_ambiguous" in e and bool(v.get("strand_ambiguous")) != e["strand_ambiguous"]:
        out.append(f"strand_ambiguous {v.get('strand_ambiguous')!r}, expected {e['strand_ambiguous']}")
    return out


def _site_problems(site, e, at, skipped) -> list[str]:
    """[] if the records at the site's position satisfy expectation `e`."""
    st = e["status"]
    recs = at.get((site.get("chrom"), site.get("pos")), [])
    if st == "call":
        if not recs:
            return ["no record"]
        if len(recs) > 1:
            return [f"{len(recs)} records at one site"]
        return _check_record(recs[0], e)
    if st == "no_call":
        r = e["reason"]
        if not recs:
            return [f"no ./. record (a no-call is a row: on the chip, no usable call)"]
        bad = [x for x in recs if x.values.get("genotype") not in MISSING or x.values.get("zygosity") != "missing"]
        if bad:
            return [f"stored {bad[0].values.get('genotype')!r}, expected a no-call ({r})"]
        wrong = [x for x in recs if x.values.get("no_call_reason") != r]
        if wrong:
            return [f"no_call_reason {wrong[0].values.get('no_call_reason')!r}, expected {r!r}"]
        if not skipped.get(r):
            return [f"no-call not counted under {r!r} (skipped: {dict(skipped)})"]
        return []
    if st == "skip":
        if recs and not site.get("group"):
            return [f"stored {recs[0].values.get('genotype')!r}; expected the row dropped ({e['reason']})"]
        if not skipped.get(e["reason"]):
            return [f"not counted under {e['reason']!r} (skipped: {dict(skipped)})"]
        return []
    if st == "not_assayed":
        return [f"a record exists ({recs[0].values.get('genotype')!r}) for a site not in the file"] if recs else []
    return [f"unknown status {st}"]


def oracle(case, outcome, ctx) -> list[str]:
    from backend.services.imports.contract import ImportError as CImportError
    o = case.get("oracle") or {}
    if isinstance(outcome, BaseException):
        if isinstance(outcome, CImportError) and o.get("complete"):
            return [f"refused ({type(outcome).__name__}: {outcome}) a file the oracle expects to parse"]
        return []
    result = outcome
    out = []
    variants = [r for r in result.records if r.table == "variants"]
    sources = [r for r in result.records if r.table == "genome_sources"]
    other = sorted({r.table for r in result.records} - {"variants", "genome_sources"})
    if other:
        out.append(f"records for tables an array import must not write: {other}")
    # Every variants row, whatever the case.
    for r in variants:
        v = r.values
        probs = []
        if v.get("chrom") not in CHROMS:
            probs.append(f"chrom {v.get('chrom')!r} (variants use chr1…chr22, chrX, chrY, chrM, as ClinVar)")
        if not isinstance(v.get("pos"), int) or not 1 <= v["pos"] <= 250_000_000:
            probs.append(f"pos {v.get('pos')!r}")
        gt = v.get("genotype")
        if gt not in GENOTYPES:
            probs.append(f"genotype {gt!r}")
        elif v.get("zygosity") != GENOTYPES[gt]:
            probs.append(f"zygosity {v.get('zygosity')!r} for genotype {gt!r}")
        if v.get("assay") != "array":
            probs.append(f"assay {v.get('assay')!r}")
        if str(v.get("user_id")) != str(ctx.user_id):
            probs.append(f"user_id {v.get('user_id')!r}")
        if v.get("rsid") is not None and not RSID.match(str(v["rsid"])):
            probs.append(f"rsid {v.get('rsid')!r}")
        ref = v.get("ref")
        if isinstance(ref, str) and len(ref) == 1 and gt not in MISSING:
            if ref not in "ACGT":
                probs.append(f"ref {ref!r}")
            alt = v.get("alt")
            if gt in ("0/1", "1/1", "1") and (not isinstance(alt, str) or len(alt) != 1 or alt not in "ACGT"
                                              or alt == ref):
                probs.append(f"alt {alt!r} for a {gt} call on ref {ref!r}")
        why = v.get("no_call_reason")
        if gt in MISSING and why not in ROW_REASONS:
            probs.append(f"a ./. row without a known no_call_reason ({why!r})")
        if gt not in MISSING and why is not None:
            probs.append(f"a call with no_call_reason {why!r}")
        if probs:
            out.append(f"{v.get('chrom')}:{v.get('pos')} {v.get('rsid')}: " + "; ".join(probs))
        if len(out) > 8:
            break
    # The reference base, checked against the slice wherever it covers.
    refslice = SliceReference()
    wrong = []
    for r in variants:
        v = r.values
        if isinstance(v.get("ref"), str) and len(v["ref"]) == 1 and v.get("chrom") in CHROMS:
            b = refslice.base(v["chrom"], v["pos"])
            if b and b != v["ref"]:
                wrong.append(f"{v['chrom']}:{v['pos']} ref {v['ref']} (GRCh38 has {b})")
    if wrong:
        out.append(f"{len(wrong)} records whose ref is not the GRCh38 base, e.g. {wrong[:3]}")
    if not o.get("complete"):
        return out
    # Site by site.
    at = {}
    for r in variants:
        at.setdefault((r.values.get("chrom"), r.values.get("pos")), []).append(r)
    skipped = result.summary.skipped or {}
    sites = _expectations(case)
    allowed = set()
    expected_positions = set()
    failures = []
    for s in sites:
        e = s["expect"]
        alts = [e] + ([s["or"]] if s.get("or") else [])
        for x in alts:
            if x.get("reason"):
                allowed.add(x["reason"])
        results = [_site_problems(s, x, at, skipped) for x in alts]
        ok = next((i for i, p in enumerate(results) if not p), None)
        if ok is None:
            failures.append(f"{s['id']} ({s.get('label') or s.get('chrom')}:{s.get('pos')}): {results[0][0]}")
            continue
        chosen = alts[ok]
        if chosen["status"] in ("call", "no_call") and s.get("chrom"):
            expected_positions.add((s["chrom"], s["pos"]))
        if s.get("group") == "agreeing" and chosen["status"] == "call":
            rec = at.get((s["chrom"], s["pos"]), [None])[0]
            if rec is not None and rec.values.get("rsid") != s["id"]:
                failures.append(f"{s['id']}: agreeing duplicate kept {rec.values.get('rsid')!r}; "
                                "the rs id is preferred")
    if failures:
        out.append(f"{len(failures)} of {len(sites)} sites wrong:")
        out += ["  " + f for f in failures[:12]]
        if len(failures) > 12:
            out.append(f"  … {len(failures) - 12} more")
    stray = sorted(set(at) - expected_positions)
    if stray:
        out.append(f"{len(stray)} records at positions the oracle has no call for, e.g. {stray[:3]}")
    extra = sorted(set(skipped) - allowed)
    if extra:
        out.append(f"skip reasons this case should not produce: { {k: skipped[k] for k in extra} }")
    if o.get("rows") is not None and result.summary.parsed != o["rows"]:
        out.append(f"parsed {result.summary.parsed} rows; the file has {o['rows']}")
    # The source record.
    want = o.get("source")
    if want:
        if len(sources) != 1:
            out.append(f"{len(sources)} genome_sources records (expected exactly one)")
        else:
            v = sources[0].values
            for k, x in want.items():
                if v.get(k) != x:
                    out.append(f"genome_sources.{k} is {v.get(k)!r}, expected {x!r}")
            if str(v.get("user_id")) != str(ctx.user_id):
                out.append(f"genome_sources.user_id is {v.get('user_id')!r}")
        det = result.summary.detected or {}
        if det.get("vendor") != want.get("vendor"):
            out.append(f"summary.detected vendor is {det.get('vendor')!r}, expected {want.get('vendor')!r}")
    want_counts = case.get("counts") or {}
    if want_counts and len(sources) == 1:
        counts = sources[0].values.get("counts") or {}
        for k, x in sorted(want_counts.items()):
            got = counts[k] if k in counts else (counts.get("skipped") or {}).get(k, 0)
            if got != x:
                out.append(f"counts.{k} is {got!r}, expected {x!r}")
    sex = o.get("sex")
    if sex and sources:
        got = sources[0].values.get("sex_inferred", (result.summary.detected or {}).get("sex"))
        if got is not None and got != sex:
            out.append(f"sex inferred {got!r}, expected {sex!r}")
    return out


# ---------------------------------------------------------- load scenarios --

def _calls(result):
    return [r.values for r in result.records if r.table == "variants"
            and r.values.get("genotype") not in MISSING]


def _source_rows(db, uid):
    return [r for r in db.rows("genome_sources") if str(r.get("user_id")) == str(uid)]


def _variant_rows(db, uid):
    return [r for r in db.rows("variants") if str(r.get("user_id")) == str(uid)]


def _key(v):
    return (str(v.get("chrom")), str(v.get("pos")), str(v.get("genotype")))


def scenario(case, run) -> list[str]:
    from backend.services.imports.contract import WouldOverwrite
    name = case["load"]["scenario"]
    uid = run.ctx.user_id
    out = []
    calls = _calls(run.result)
    if name == "wgs_primary":
        db = run.new_db()
        db.seed("genome_sources", [{"user_id": uid, "kind": "wgs_vcf", "is_primary": True,
                                    "build_in": "GRCh38", "build_out": "GRCh38"}])
        shared = [dict(c) for c in calls[:5]]
        for c in shared:
            c.pop("source_id", None)
        wgs = [dict(c, assay="wgs", user_id=uid) for c in shared]
        wgs.append({"user_id": uid, "chrom": "chr1", "pos": 1000, "ref": "A", "alt": "G",
                    "genotype": "0/1", "zygosity": "heterozygous", "assay": "wgs"})
        db.seed("variants", wgs)
        before = _variant_rows(db, uid)
        AFTER.clear()
        summary = run.load(db, run.result, run.ctx)
        if any(w.table == "variants" for w in db.writes):
            out.append(f"{sum(1 for w in db.writes if w.table == 'variants')} write(s) to variants "
                       "for an array behind WGS (spec §1: concordance only)")
        if _variant_rows(db, uid) != before:
            out.append("the person's WGS variants changed")
        srcs = _source_rows(db, uid)
        arr = [s for s in srcs if s.get("kind") == "array"]
        if len(arr) != 1:
            out.append(f"{len(arr)} array genome_sources rows (expected one)")
        else:
            a = arr[0]
            if str(a.get("is_primary")).lower() in ("true", "t"):
                out.append("the array became primary over WGS")
            conc = a.get("concordance")
            conc = json.loads(conc) if isinstance(conc, str) else conc
            if not conc:
                out.append("no concordance recorded on the array's source row")
            elif conc.get("sites") != len(shared) or conc.get("rate") != 1.0:
                out.append(f"concordance {conc}, expected {len(shared)} shared sites all agreeing")
        prim = [s for s in srcs if str(s.get("is_primary")).lower() in ("true", "t")]
        if len(prim) != 1 or prim[0].get("kind") != "wgs_vcf":
            out.append(f"primary after load: {[p.get('kind') for p in prim]} (expected the WGS row)")
        if AFTER:
            out.append("after_variants_loaded ran for an array behind WGS (no insights regeneration)")
        if (summary.detected or {}).get("primary") not in (False, None):
            out.append(f"summary says primary={summary.detected.get('primary')!r}")
    elif name == "array_primary":
        db = run.new_db()
        db.seed("genome_sources", [{"user_id": uid, "kind": "array", "vendor": "ancestry",
                                    "is_primary": True, "build_in": "GRCh37", "build_out": "GRCh38"}])
        db.seed("variants", [{"user_id": uid, "chrom": "chr2", "pos": 5000 + i, "ref": "A", "alt": "C",
                              "genotype": "0/1", "zygosity": "heterozygous", "assay": "array"}
                             for i in range(3)])
        run.load(db, run.result, run.ctx)
        got = sorted(_key(v) for v in _variant_rows(db, uid))
        want = sorted(_key(r.values) for r in run.result.records if r.table == "variants")
        if got != want:
            out.append(f"after replacing, the person has {len(got)} variants rows; the new array has "
                       f"{len(want)} (old rows left behind or new ones missing)")
        srcs = _source_rows(db, uid)
        prim = [s for s in srcs if str(s.get("is_primary")).lower() in ("true", "t")]
        if len(prim) != 1 or prim[0].get("vendor") != "23andme":
            out.append(f"primary after replace: {[(p.get('kind'), p.get('vendor')) for p in prim]}")
        if len(srcs) != 2:
            out.append(f"{len(srcs)} source rows (expected the old one kept, not primary, and the new one)")
    elif name == "array_then_wgs":
        # Spec §1: WGS uploaded by someone whose primary is an array replaces
        # it in `variants`, becomes primary, and records concordance with the
        # array; an array arriving after that writes no rows.
        from backend.services.genome_store import GenomeSource, load_genome
        from backend.testing.importkit.fakedb import FakeConn
        db = run.new_db()
        run.load(db, run.result, run.ctx)
        if not any(str(v.get("assay")) == "array" for v in _variant_rows(db, uid)):
            return ["the array did not load as the person's genome"]
        shared = [dict(c) for c in calls[:5]]
        cols = ("chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity", "user_id", "assay")
        wgs = [dict(c, assay="wgs") for c in shared]
        wgs.append({"chrom": "chr1", "pos": 1000, "rsid": None, "ref": "A", "alt": "G",
                    "genotype": "0/1", "zygosity": "heterozygous", "assay": "wgs"})
        lines = ["\t".join("\\N" if (c != "user_id" and w.get(c) is None) else str(uid if c == "user_id" else w[c])
                           for c in cols) for w in wgs]
        outcome = load_genome(FakeConn(db), uid, GenomeSource(kind="wgs_vcf", build_in="GRCh38",
                                                              file_sha256="0" * 64),
                              iter([lines]), cols, log=lambda _m: None, atomic=True, drop_indexes=False)
        rows = _variant_rows(db, uid)
        if any(str(v.get("assay")) != "wgs" for v in rows) or len(rows) != len(wgs):
            out.append(f"after WGS the person has {len(rows)} variants rows "
                       f"({sorted({str(v.get('assay')) for v in rows})}); expected the {len(wgs)} WGS rows only")
        srcs = _source_rows(db, uid)
        prim = [s for s in srcs if str(s.get("is_primary")).lower() in ("true", "t")]
        if len(prim) != 1 or prim[0].get("kind") != "wgs_vcf":
            out.append(f"primary after WGS: {[p.get('kind') for p in prim]} (expected the WGS row)")
        else:
            conc = prim[0].get("concordance")
            conc = json.loads(conc) if isinstance(conc, str) else conc
            if not conc or conc.get("against") != "array":
                out.append(f"no concordance with the array on the WGS source row ({conc})")
            elif conc.get("sites") != len(shared) or conc.get("rate") != 1.0:
                out.append(f"concordance {conc}, expected {len(shared)} shared sites all agreeing")
        if not outcome.primary or outcome.replaced_kind != "array":
            out.append(f"load outcome primary={outcome.primary} replaced={outcome.replaced_kind!r}")
        # The array again, behind the WGS: concordance only.
        n_writes = sum(1 for w in db.writes if w.table == "variants")
        before = _variant_rows(db, uid)
        again, exc = run.parse()
        if exc:
            return out + [f"second parse raised {exc!r}"]
        run.load(db, again, run.ctx)
        if sum(1 for w in db.writes if w.table == "variants") != n_writes or _variant_rows(db, uid) != before:
            out.append("the array wrote variants after WGS became primary (spec §1: concordance only)")
    elif name == "same_file_twice":
        db = run.new_db()
        run.load(db, run.result, run.ctx)
        first = sorted(_key(v) for v in _variant_rows(db, uid))
        n_src = len(_source_rows(db, uid))
        again, exc = run.parse()
        if exc:
            return [f"second parse raised {exc!r}"]
        try:
            run.load(db, again, run.ctx)
            if sorted(_key(v) for v in _variant_rows(db, uid)) != first:
                out.append("the second import of the same file changed the variants")
            if len(_source_rows(db, uid)) != n_src:
                out.append(f"the same file twice left {len(_source_rows(db, uid))} genome_sources rows "
                           f"(spec §1: 'Already imported', no new source)")
        except WouldOverwrite:
            pass
    elif name == "two_users":
        db = run.new_db()
        run.load(db, run.result, run.ctx)
        mine = sorted(_key(v) for v in _variant_rows(db, uid))
        other = run.ctx_for(4343)
        res2, exc = run.parse(4343)
        if exc:
            return [f"parse for the second person raised {exc!r}"]
        try:
            run.load(db, res2, other)
        except WouldOverwrite:
            out.append("the second person's import was refused as a duplicate of the first's "
                       "(dedupe must be per user, T6)")
        if sorted(_key(v) for v in _variant_rows(db, uid)) != mine:
            out.append("the second person's import changed the first person's variants")
        if len(_variant_rows(db, 4343)) != len(mine):
            out.append(f"second person has {len(_variant_rows(db, 4343))} rows, first {len(mine)}")
    else:
        out.append(f"unknown scenario {name}")
    return out


AFTER: list = []


def after_variants_loaded_stub(*args, **kw):
    AFTER.append((args, kw))
    return False


_JOIN = re.compile(r"SELECT (?P<cols>.+?) FROM (?P<t>\w+) (?P<ta>\w+) JOIN variants (?P<va>\w+) ON (?P<on>.+)$",
                   re.I)


def responder(sql, params, db):
    """The concordance query (a join the fake doesn't do itself): calls in a
    temp table matched to the person's variants on (chrom, pos)."""
    m = _JOIN.match(sql)
    if not m:
        return None
    ta, va = m.group("ta"), m.group("va")
    uid = params[0] if params else None
    left = db.rows(m.group("t").lower(), committed=False)
    right = [r for r in db.rows("variants", committed=False) if str(r.get("user_id")) == str(uid)]
    idx = {}
    for r in right:
        idx.setdefault((str(r.get("chrom")), str(r.get("pos"))), []).append(r)
    cols = [c.strip() for c in m.group("cols").split(",")]
    rows = []
    for t in left:
        for v in idx.get((str(t.get("chrom")), str(t.get("pos"))), []):
            row = []
            for c in cols:
                alias, _, col = c.partition(".")
                row.append((t if alias == ta else v).get(col))
            rows.append(tuple(row))
    return rows, cols


# ------------------------------------------------------------ suite checks --

def check_generator() -> list[str]:
    """`gen_array_fixtures.py` (no --refresh) regenerates every case
    byte-for-byte from the committed reference data (F2: reproducible)."""
    from backend.testing.importkit.synth import tree_digest
    spec = importlib.util.spec_from_file_location("gen_array_fixtures", ROOT / "scripts" / "gen_array_fixtures.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    out = []
    with tempfile.TemporaryDirectory(prefix="gen_array_") as tmp:
        gen.generate(Path(tmp))
        fresh = tree_digest(Path(tmp))
    committed = {k: v for k, v in tree_digest(HERE).items()
                 if "/" in k and not k.startswith(("_reference/", "_vendor/"))}
    for k in sorted(set(fresh) | set(committed)):
        if fresh.get(k) != committed.get(k):
            state = "missing from the repo" if k not in committed else (
                "not produced by the generator" if k not in fresh else "differs")
            out.append(f"{k}: {state}")
    if out:
        out.insert(0, "committed fixtures differ from a fresh run of scripts/gen_array_fixtures.py:")
    return out[:10]


def check_reference() -> list[str]:
    """loci.json, the FASTA slice and the chain slice agree with each other:
    every recorded GRCh38 ref is the slice's base, and the generator's own
    chain reader over the *slice* reproduces every lift recorded from the
    full chain."""
    spec = importlib.util.spec_from_file_location("gen_array_fixtures", ROOT / "scripts" / "gen_array_fixtures.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    m = meta()
    out = []
    sl = REF / m["chain"]["slice"]
    if hashlib.sha256(sl.read_bytes()).hexdigest() != m["chain"]["slice_sha256"]:
        out.append("chain slice does not match its recorded SHA-256")
    chains = gen.load_chain_file(sl)
    ref = SliceReference()
    for rec in m["loci"]:
        g = rec.get("grch38")
        if g and g.get("ref") and ref.base(g["chrom"], g["start"]) != g["ref"]:
            out.append(f"{rec['id']}: FASTA slice base differs from loci.json")
        if rec.get("chain_lift") is not None and rec["grch37"] and rec["grch37"]["chrom"] != "MT":
            c = "M" if rec["grch37"]["chrom"] == "MT" else rec["grch37"]["chrom"]
            got = [list(h) for h in gen.lift_with(chains, c, rec["grch37"]["start"])]
            if got != rec["chain_lift"]:
                out.append(f"{rec['id']}: slice lifts to {got}, full chain gave {rec['chain_lift']}")
    for s in m["synthetic"]:
        got = [list(h) for h in gen.lift_with(chains, s["grch37"]["chrom"], s["grch37"]["start"])]
        if [h[:3] for h in got] != [h[:3] for h in s["chain_lift"]]:
            out.append(f"{s['id']}: slice lifts to {got}, full chain gave {s['chain_lift']}")
    disagreements = [n for n in m.get("notes", []) if "differs" in n]
    if disagreements:
        out.append(f"{len(disagreements)} Ensembl/geneticist disagreements recorded: {disagreements[:3]}")
    return out


def check_production_chain() -> list[str]:
    """The importer's chain parser, over the slice, gives the lifts the
    full chain gives (loci.json); and refuses a slice whose hash is off."""
    from backend.services.imports.genome_array import ChainLiftover
    m = meta()
    lift = production_liftover()
    out = []
    for rec in m["loci"] + m["synthetic"]:
        if rec.get("chain_lift") is None or not rec.get("grch37") or rec["grch37"]["chrom"] == "MT":
            continue
        want = [(h[0], h[1], h[2]) for h in rec["chain_lift"]]
        got = [tuple(h[:3]) for h in lift.lift(rec["grch37"]["chrom"], rec["grch37"]["start"])]
        if sorted(got) != sorted(want):
            out.append(f"{rec['id']}: importer lifts {rec['grch37']['chrom']}:{rec['grch37']['start']} "
                       f"to {got}, expected {want}")
    for w in m["windows"]:
        if w["chrom37"] == "MT":
            continue
        got = lift.lift(w["chrom37"], w["start37"])
        want38 = w["start38"] if w["strand"] == "+" else w["start38"] + (w["end37"] - w["start37"])
        if not got or got[0][1] != want38 or got[0][2] != w["strand"]:
            out.append(f"window {w['name']}: importer lifts its start to {got}, expected "
                       f"chr{w['chrom38']}:{want38} ({w['strand']})")
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "tampered.chain"
        text = (REF / m["chain"]["slice"]).read_text()
        bad.write_text(text.replace("chain ", "chain 1", 1))
        try:
            ChainLiftover.from_file(bad, expected_sha256=m["chain"]["slice_sha256"])
            out.append("the importer accepted a chain whose SHA-256 does not match (S2: fail closed)")
        except Exception:  # noqa: BLE001 — refused, as it should be
            pass
    return out


def check_reasons() -> list[str]:
    """The importer's declared reason sets are the closed set this suite
    was written against."""
    import backend.services.imports.genome_array as GA
    out = []
    if set(GA.SKIP_REASONS) != REASONS:
        out.append(f"SKIP_REASONS differs: +{sorted(set(GA.SKIP_REASONS) - REASONS)} "
                   f"-{sorted(REASONS - set(GA.SKIP_REASONS))}")
    if set(GA.NO_CALL_ROW_REASONS) != NO_CALL_REASONS:
        out.append(f"NO_CALL_ROW_REASONS differs: {sorted(GA.NO_CALL_ROW_REASONS)}")
    return out


def check_clinvar_views() -> list[str]:
    """§2.1: the latest definition of each ClinVar matview matches carried
    alleles only. A static read of the migrations; the behavioral test with
    a 0/0 row needs Postgres and lives with the backend."""
    out = []
    migs = sorted((ROOT / "backend" / "migrations").glob("m[0-9]*.py"),
                  key=lambda p: int(re.match(r"m(\d+)", p.name).group(1)))
    for view in ("user_clinvar_variants", "genome_clinvar_hits"):
        last = None
        for p in migs:
            if re.search(rf"CREATE MATERIALIZED VIEW (IF NOT EXISTS )?{view}\b", p.read_text()):
                last = p
        if last is None:
            out.append(f"no migration creates {view}")
            continue
        text = last.read_text()
        if not re.search(r"zygosity IN \('heterozygous', 'homozygous_alt', 'hemizygous'\)", text):
            out.append(f"{view}: latest definition ({last.name}) has no carried-allele zygosity filter")
    return out


SUITE_CHECKS = [("generator", check_generator), ("reference", check_reference),
                ("chain_parser", check_production_chain), ("reason_codes", check_reasons),
                ("clinvar_views", check_clinvar_views)]
