#!/usr/bin/env python3
"""The allele table behind the chip PGx rule (HUD-71 §2).

For every gene PharmCAT's named-allele matcher defines (CYP2D6 excepted: a
chip never calls it), writes each named allele's CPIC function, its
frequency per CPIC population group, whether it is *non-normal*, and the
positions that *identify* it:

  * non-normal: CPIC function No / Decreased / Increased function (and, for
    the genes CPIC scores that way, Malignant Hyperthermia associated or
    ivacaftor responsive), a G6PD class I–III, or the effect allele of a
    single-variant gene (VKORC1 rs9923231 T, CYP4F2 *3, IFNL3, ABCG2, F2,
    F5). Uncertain / unknown function does not count.
  * identifying: a position the allele's definition names where it differs
    from every normal-function allele (rs4244285 for CYP2C19 *2; rs11045819
    for SLCO1B1 *14, since rs2306283 is shared with normal *37).

Sources, both pinned: the allele definitions of the PharmCAT release
(`src/main/resources/.../definition/alleles/<GENE>_translation.json` at the
release tag) and the CPIC API's allele table, pulled on the date recorded
in `_meta`. Output: pipeline/data/pgx_alleles_<PharmCAT version>.json;
pipeline/test_pgx_array.py fails when it does not match PHARMCAT_VERSION.

    .venv/bin/python scripts/gen_pgx_alleles.py
    .venv/bin/python scripts/gen_pgx_alleles.py --defs DIR --cpic DIR   # cached inputs
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFS_URL = ("https://raw.githubusercontent.com/PharmGKB/PharmCAT/v{version}/src/main/resources/"
            "org/pharmgkb/pharmcat/definition/alleles/{gene}_translation.json")
GENES_URL = ("https://api.github.com/repos/PharmGKB/PharmCAT/contents/src/main/resources/"
             "org/pharmgkb/pharmcat/definition/alleles?ref=v{version}")
CPIC_URL = ("https://api.cpicpgx.org/v1/allele?genesymbol=eq.{gene}"
            "&select=name,clinicalfunctionalstatus,frequency")

NOT_FROM_CHIP = {"CYP2D6"}
NORMAL = {"Normal function", "IV/Normal"}
NON_NORMAL = {"No function", "Decreased function", "Increased function",
              "Malignant Hyperthermia associated", "ivacaftor responsive"}
# Single-variant genes: the named effect alleles are non-normal whatever
# CPIC says (None = every non-reference allele).
SINGLE_VARIANT = {"VKORC1": ["rs9923231 variant (T)"], "CYP4F2": ["*3"], "IFNL3": None, "ABCG2": None,
                  "F2": None, "F5": None}
AMBIGUITY = set("RYSWKMBDHVN")


def fetch_json(url: str, tries: int = 5):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fulldna-gen-pgx-alleles"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def is_non_normal(gene: str, name: str, function, reference: bool) -> bool:
    if reference:
        return False
    if gene in SINGLE_VARIANT:
        named = SINGLE_VARIANT[gene]
        return named is None or name in named
    if function in NON_NORMAL:
        return True
    return gene == "G6PD" and isinstance(function, str) and function.split("/")[0] in ("I", "II", "III")


def gene_table(gene: str, defs: dict, cpic: list[dict]) -> dict:
    V = defs["variants"]
    names = defs["namedAlleles"]
    ref = next(a for a in names if a.get("reference"))
    cp = {a["name"]: a for a in cpic}

    def value(a, i):
        x = a["alleles"][i]
        return ref["alleles"][i] if x is None else x

    func = {a["name"]: cp.get(a["name"], {}).get("clinicalfunctionalstatus") for a in names}
    normals = [a for a in names if a.get("reference") or func[a["name"]] in NORMAL]
    out = {}
    for a in names:
        nn = is_non_normal(gene, a["name"], func[a["name"]], bool(a.get("reference")))
        ident = []
        if nn:
            for i, v in enumerate(V):
                x = a["alleles"][i]
                if x is None or (len(x) == 1 and x in AMBIGUITY):
                    continue
                if all(value(n, i) != x for n in normals):
                    ident.append([v["chromosome"], int(v["position"]), v.get("rsid")])
        freq = {k: v for k, v in sorted((cp.get(a["name"], {}).get("frequency") or {}).items())}
        out[a["name"]] = {"function": func[a["name"]], "non_normal": nn, "reference": bool(a.get("reference")),
                          "identifying": sorted(ident, key=lambda t: t[1]), "freq": freq}
    return out


def main() -> int:
    from pipeline.genome_tools import PHARMCAT_VERSION
    ap = argparse.ArgumentParser()
    ap.add_argument("--defs", type=Path, help="directory of <GENE>.json definition files (cached)")
    ap.add_argument("--cpic", type=Path, help="directory of cpic_<GENE>.json allele pulls (cached)")
    ap.add_argument("--pulled", help="date of the cached CPIC pull (YYYY-MM-DD)")
    ap.add_argument("--out", type=Path, default=ROOT / "pipeline" / "data" / f"pgx_alleles_{PHARMCAT_VERSION}.json")
    args = ap.parse_args()

    listing = fetch_json(GENES_URL.format(version=PHARMCAT_VERSION))
    genes = sorted(x["name"].removesuffix("_translation.json") for x in listing
                   if x["name"].endswith("_translation.json"))
    genes = [g for g in genes if g not in NOT_FROM_CHIP]
    data: dict = {}
    meta = {"pharmcat_version": PHARMCAT_VERSION,
            "pharmcat_definitions": DEFS_URL.format(version=PHARMCAT_VERSION, gene="<GENE>"),
            "cpic_api": CPIC_URL.format(gene="<GENE>"),
            "cpic_pulled": args.pulled or dt.date.today().isoformat(),
            "generator": "scripts/gen_pgx_alleles.py", "genes": {}}
    for g in genes:
        if args.defs and (args.defs / f"{g}.json").exists():
            defs = json.loads((args.defs / f"{g}.json").read_text())
        else:
            defs = fetch_json(DEFS_URL.format(version=PHARMCAT_VERSION, gene=g))
        if args.cpic and (args.cpic / f"cpic_{g}.json").exists():
            cpic = json.loads((args.cpic / f"cpic_{g}.json").read_text())
        else:
            cpic = fetch_json(CPIC_URL.format(gene=g))
        table = gene_table(g, defs, cpic)
        classified = g in SINGLE_VARIANT or bool(cpic)
        meta["genes"][g] = {"definition_version": defs.get("version"),
                            "definition_modified": defs.get("modificationDate"),
                            "chromosome": defs.get("chromosome"),
                            # Every position the definitions name: what "N of M defining
                            # positions" counts against in the fixtures.
                            "positions": [[v["chromosome"], int(v["position"]), v.get("rsid")]
                                          for v in defs["variants"]],
                            "single_variant": g in SINGLE_VARIANT,
                            # No CPIC functions: the rule can't tell normal from not;
                            # the gene needs every defining position called.
                            "classified": classified,
                            "n_cpic_alleles": len(cpic)}
        data[g] = table
        nn = sum(1 for a in table.values() if a["non_normal"])
        print(f"  {g}: {len(table)} alleles, {nn} non-normal, CPIC {len(cpic)}", flush=True)
    meta["groups"] = sorted({p for t in data.values() for a in t.values() for p in a["freq"]})
    out = {"_meta": meta, **data}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
