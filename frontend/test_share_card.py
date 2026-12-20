#!/usr/bin/env python3
"""The shared biological-age card page and share control (HUD-41), pinned at
source level: /s/:token is a public route, Join uses the card's invite code,
and the share copy says no lab values are shared.

`python frontend/test_share_card.py`.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures: list[str] = []


def check(name, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}")
    if not cond:
        failures.append(name)


def read(*p):
    with open(os.path.join(ROOT, *p)) as fh:
        return fh.read()


def _run():
    app = read("frontend", "src", "App.tsx")
    page = read("frontend", "src", "pages", "SharedBioAge.tsx")
    share = read("frontend", "src", "components", "ShareBioAge.tsx")
    bio = read("frontend", "src", "pages", "BiologicalAge.tsx")

    m = re.search(r'<Route path="/s/:token" element=\{(.*?)\} />', app)
    check("/s/:token is its own top-level route", bool(m))
    check("/s/:token is not behind the app routes or login", bool(m) and "AppRoutes" not in m.group(1) and "Login" not in m.group(1))
    check("/s/:token comes before the catch-all", app.index('"/s/:token"') < app.index('path="*"'))
    check("page fetches the public JSON without auth gating", "/api/share/bio-age/${encodeURIComponent(token)}" in page)
    check("Join links to ?invite=<invite_code>", "`/?invite=${encodeURIComponent(code)}`" in page and "joinHref(card.invite_code)" in page)
    check("Join falls back to /", "code ? " in page and ": '/'" in page)
    check("Join button copy", "Join Autome" in page)
    check("inviter shown only when present", "card.inviter_first_name && (" in page)
    check("404 is not-found, other errors are retryable", "status === 404" in page and "Retry" in page)
    check("view event carries no health values", re.search(r"track\('share_card_viewed', \{[^}]*\}", page) and "phenoage:" not in re.search(r"track\('share_card_viewed', \{[^}]*\}", page).group(0))
    check("share copy states no lab values are shared", "No lab values are shared" in share)
    check("share copy states the link is public to holders", "Anyone with the link can see it" in share)
    check("share copy names whole years and month and year", "whole years, and the month and year of your blood tests" in share)
    check("share copy discloses first name and invite code", "Your first name and an invite code will appear" in share and "includeInvite &&" in share)
    check("share copy says revoke stops our copy only", "Revoking stops our copy; previews already fetched by other apps may persist" in share)
    check("page shows provenance line", "Estimated from routine blood tests (PhenoAge)." in page and "Not a medical assessment" not in page)
    check("page hides trend and delta for a single point", "single_point" in page and "!single && (" in page and "!single && delta" in page)
    check("delta reads N yrs older/younger, none at 0", "older' : 'younger'" in page and "delta !== 0" in page)
    check("dates formatted en-US month year", "'en-US'" in page and "monthYear" in page)
    check("invite checkbox defaults checked", "useState(true)" in share and "Include my invite" in share)
    check("invite checkbox only with unused invites", "state === 'unused'" in share and "hasInvite && (" in share)
    check("share control sits on the Biological Age page", "<ShareBioAge />" in bio)
    check("Web Share is feature-detected", "typeof navigator.share === 'function'" in share)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
