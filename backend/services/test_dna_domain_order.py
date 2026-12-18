#!/usr/bin/env python3
"""The order of /dna's life domains (HUD-367 step 3), and that it is not a
regeneration input.

DOMAINS is the one order: /api/dna/insights lists domains in it and the
frontend renders them as sent, so the web app, the iOS bundle and anything
reading the API see Medications first. Moving a domain must never
regenerate anyone's insights: the startup reconcile keys only on
PROMPT_VERSION + PAYLOAD_VERSION, neither of which is built from DOMAINS.

    .venv/bin/python backend/services/test_dna_domain_order.py
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import dna_insights as D  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(os.path.dirname(HERE), "routers", "insights.py")
VERSIONS = os.path.join(HERE, "pipeline_versions.py")
VALIDATOR = os.path.join(HERE, "insight_validator.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def read(path):
    with open(path) as f:
        return f.read()


def test_domain_order_is_pinned():
    slugs = [slug for slug, _ in D.DOMAINS]
    check("Medications is first", slugs[:1] == ["medications"], slugs)
    check("the full order", slugs == [
        "medications", "heart-metabolic", "cancer", "brain", "immune",
        "nutrition-fitness", "sleep", "carrier", "traits", "other",
    ], slugs)
    check("Medications keeps its label", dict(D.DOMAINS)["medications"] == "Medications")
    check("no slug twice", len(slugs) == len(set(slugs)), slugs)
    check("DOMAIN_SLUGS is the same set", D.DOMAIN_SLUGS == set(slugs))


def test_api_lists_domains_in_that_order():
    router = read(ROUTER)
    check("/api/dna/insights builds its domains from DOMAINS, in order",
          re.search(r'"domains": \[\s*\{"domain": slug, "label": label, "insights": by_domain\[slug\]\}\s*'
                    r'for slug, label in DOMAINS\s*if slug in by_domain\s*\]', router) is not None)


def test_order_is_not_a_regeneration_input():
    versions = read(VERSIONS)
    check("the prompt reconcile keys on PROMPT_VERSION + PAYLOAD_VERSION only",
          'reconcile(conn, "prompt_version", f"{PROMPT_VERSION}+{PAYLOAD_VERSION}", prompt_changed' in versions)
    check("pipeline_versions does not read DOMAINS", "DOMAINS" not in versions)
    check("PROMPT_VERSION is a literal, not derived",
          re.search(r'^PROMPT_VERSION = "[^"]+"$', read(os.path.join(HERE, "dna_insights.py")), re.M) is not None)
    check("PAYLOAD_VERSION is a literal, not derived",
          re.search(r'^PAYLOAD_VERSION = "[^"]+"$', read(VALIDATOR), re.M) is not None)
    check("insight_validator does not read DOMAINS", "DOMAINS" not in read(VALIDATOR))


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
