"""Source-level regression guards for the 7 app-wide improvements:
- Books & entire Desk menu gated behind mike_only
- Mobile search trigger + monochrome mobile bottom bar
- Blood Tests biomarker search + Flagged-only toggle
- Landing page CTA hierarchy (Google sign-up primary, demo secondary, no waitlist gate)
- Lazy loading of heavy libraries (html5-qrcode, WikiDocEditor, PlaceVisits, CellEditor, FoodEstimateModal)
- Page monolith splits kept in place

`python frontend/test_app_improvements.py`.
"""

from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"

failures: list[str] = []


def check(label: str, cond: bool, detail: str = ""):
    if cond:
        print(f"  ok   {label}")
    else:
        msg = f"{label}: {detail}" if detail else label
        failures.append(msg)
        print(f"  FAIL {msg}")


def read(rel: str) -> str:
    return (SRC / rel).read_text()


def test_books_and_desk_mike_only():
    routes = read("AppRoutes.tsx")
    layout = read("components/layout/Layout.tsx")
    check("Books route is gated behind mike_only",
          '<FeatureGate flag="mike_only"><Books /></FeatureGate>' in routes)
    check("Books nav item carries mike_only flag",
          bool(re.search(r"path:\s*'/books'[^}]*flag:\s*'mike_only'", layout)))
    check("Desk dropdown is hidden when visibleDesk is empty",
          "visibleDesk.length > 0 &&" in layout)


def test_mobile_search_and_bottom_bar():
    layout = read("components/layout/Layout.tsx")
    check("mobile header has search button", "data-mobile-search-btn" in layout)
    check("mobile bottom bar is rendered for native iOS only",
          "data-mobile-bottom-bar" in layout and "{IS_NATIVE && (\n        <MobileBottomBar" in layout)
    check("top-right mobile hamburger is web-only (!IS_NATIVE)",
          "{!IS_NATIVE && (" in layout and "data-mobile-menu-btn" in layout)
    check("native drawer stops above the bar (header h-14 + bar 3.5rem; sm:h-16 header)",
          "max-h-[calc(100dvh-7rem-env(safe-area-inset-top)-env(safe-area-inset-bottom))]" in layout
          and "sm:max-h-[calc(100dvh-7.5rem-env(safe-area-inset-top)-env(safe-area-inset-bottom))]" in layout)
    check("native footer clears the bar",
          "IS_NATIVE ? 'pb-[calc(3.5rem+env(safe-area-inset-bottom))] md:pb-0'" in layout)
    check("mobile header controls show below md (menu reachable on web)",
          '<div className="flex items-center gap-1 md:hidden">' in layout)
    check("bottom bar hides on desktop and print",
          "md:hidden print:hidden" in layout and "MobileBottomBar" in layout)
    bar_start = layout.index("function MobileBottomBar(")
    bar_end = layout.index("function MobileHelpItems(")
    bar = layout[bar_start:bar_end]
    check("native bottom bar replaces DNA with Workouts",
          'to="/workouts"' in bar and ">Workouts<" in bar and 'to="/dna"' not in bar)
    check("GlobalSearch is controlled by searchOpen state",
          "isOpen={searchOpen}" in layout and "setIsOpen={setSearchOpen}" in layout)


def test_blood_tests_biomarker_search():
    blood = read("pages/BloodTests.tsx")
    layout = read("components/layout/Layout.tsx")
    check("BloodTests renamed to Labs in nav and page heading",
          "label: 'Labs'" in layout and "label: 'Blood Tests'" not in layout
          and bool(re.search(r">\s*Labs\s*</h1>", blood)))
    check("BloodTests removes per-page biomarker search/filter bar (unified via global search)",
          "data-blood-filter-bar" not in blood
          and 'placeholder="Search biomarkers' not in blood
          and "Flagged / watch" not in blood)
    check("BloodTests preserves ?biomarker= deep-link auto-open drawer",
          "searchParams.get('biomarker')" in blood)


def test_landing_cta_hierarchy():
    login = read("pages/Login.tsx")
    waitlist = read("pages/Waitlist.tsx")
    location = read("components/settings/LocationSection.tsx")
    check("Get started with Google is primary CTA", "Get started with Google" in login)
    check("Explore a demo is secondary CTA", "Explore a demo" in login)
    check("Landing does not gate behind Join the waitlist",
          "Join the waitlist" not in login and "Have an invite?" not in login)
    check("No prominent standalone GoogleButton component",
          "function GoogleButton" not in login)
    check("Landing sign-in uses direct Google OAuth across header, hero, and footer",
          "onClick={signIn('header')}" in login
          and "onClick={signIn('hero')}" in login
          and "onClick={signIn('footer')}" in login
          and "intent: 'waitlist'" not in login)
    check("Landing error copy covers unauthorized_email and Google cancel",
          "That Google account doesn't have access." in login
          and "Google sign-in was canceled." in login)
    check("Landing page has no operator-only Granola or location features",
          "Granola" not in login and "Places you visit" not in login and "The places you go" not in login)
    check("Waitlist page uses email input without Google sign-in gate",
          'id="waitlist-email"' in waitlist and 'type="email"' in waitlist and "Continue with Google" not in waitlist)
    check("Waitlist page asks what services people use with common devices/platforms",
          "What services do you use?" in waitlist
          and all(s in waitlist for s in ("Garmin Watch", "Apple Watch", "Withings Scale", "Apple Health", "Google Health", "Samsung Health", "MyFitnessPal", "Strava", "Whoop")))
    check("LocationSection uses Autome branding",
          "Location is denied for Autome." in location and "FullDNA" not in location)


def test_heavy_chunks_lazy_loaded():
    # No top-level value import of html5-qrcode anywhere in Dashboard, Food, or FoodEstimateModal
    value_import = re.compile(r"^\s*import\s+(?!type\b).*['\"]html5-qrcode['\"]", re.M)
    for rel in ("pages/Dashboard.tsx", "pages/Food.tsx", "components/food/FoodEstimateModal.tsx"):
        src = read(rel)
        check(f"{rel} has no static value import of html5-qrcode", not value_import.search(src))
    check("Dashboard dynamically imports html5-qrcode", "import('html5-qrcode')" in read("pages/Dashboard.tsx"))
    check("FoodEstimateModal dynamically imports html5-qrcode",
          "import('html5-qrcode')" in read("components/food/FoodEstimateModal.tsx"))
    check("Food lazy-loads FoodEstimateModal",
          "lazy(" in read("pages/Food.tsx") and "FoodEstimateModal" in read("pages/Food.tsx"))
    for rel in ("pages/Wiki.tsx", "components/wiki/DiaryCard.tsx", "components/wiki/AiNotes.tsx"):
        src = read(rel)
        check(f"{rel} lazy-loads WikiDocEditor",
              "import('./WikiDocEditor')" in src or "import('../components/wiki/WikiDocEditor')" in src)
    check("Wiki lazy-loads PlaceVisits", "import('../components/wiki/PlaceVisits')" in read("pages/Wiki.tsx"))
    check("Collection lazy-loads CellEditor", "import('./CellEditor')" in read("components/wiki/Collection.tsx"))


def test_monoliths_stay_split():
    limits = {
        "pages/Food.tsx": 650,
        "pages/Dashboard.tsx": 1100,
        "pages/HealthHistory.tsx": 150,
        "pages/Wiki.tsx": 750,
    }
    for rel, max_lines in limits.items():
        n = len(read(rel).splitlines())
        check(f"{rel} stays under {max_lines} lines ({n})", n <= max_lines, f"got {n}")


def main() -> int:
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"\n{len(failures)} failed")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
