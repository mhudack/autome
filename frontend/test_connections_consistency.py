#!/usr/bin/env python3
"""Consistency guards for live device/service connections across the app.

Enforces the single mental model across Settings → Devices, Add Data, and
domain pages (Biometrics, Body Comp, Workouts):

  1. Settings → Devices is the canonical management hub for ALL live
     connections (Oura, Withings, RENPHO, Peloton, Apple Health on both
     iOS and web), each with a stable `#device-*` deep-link anchor.
  2. Add Data separates file uploads (Sources, including RENPHO CSV) from
     live Connections, lists the exact same 5 live integrations in
     Connections, lets you connect directly when disconnected, and links
     to `/settings#device-*` to manage when connected.
  3. Domain pages (Biometrics, Body Comp, Workouts) expose safe Sync /
     Connect / Manage controls for every integration relevant to that page,
     and NEVER place a 1-click destructive Disconnect button in page headers.

`python3 frontend/test_connections_consistency.py`
"""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def read(*parts: str) -> str:
    return (SRC.joinpath(*parts)).read_text(encoding="utf-8")


def test_settings_devices_is_canonical():
    print("\ntest_settings_devices_is_canonical")
    settings = read("pages", "Settings.tsx")
    for section in ("<OuraSection />", "<WithingsSection />", "<RenphoSection />", "<PelotonSection />"):
        check(f"Settings → Devices renders {section}", section in settings)
    for anchor in ("device-oura", "device-withings", "device-renpho", "device-peloton", "device-apple-health"):
        check(f"Settings → Devices exposes #{anchor} anchor", f'id="{anchor}"' in settings)
    check(
        "Settings → Devices shows Apple Health on web as well as iOS",
        "IS_NATIVE ? <AppleHealthItems /> : <AppleHealthWebItem />" in settings,
    )
    check(
        "Settings → Devices exposes #device-apple-health on both web and iOS",
        settings.count('id="device-apple-health"') >= 2,
    )
    renpho = read("components", "settings", "RenphoSection.tsx")
    check("RenphoSection uses Autome copy (no stale FullDNA)", "FullDNA" not in renpho)
    check("RenphoSection confirms disconnect in two steps", "armed" in renpho and "useRenphoDisconnect" in renpho)
    for modal in ("PelotonConnectModal.tsx", "RenphoConnectModal.tsx"):
        m_src = read("components", "devices", modal)
        check(f"{modal} uses mobileSheet and Autome copy", "mobileSheet" in m_src and "FullDNA" not in m_src)
    for hook in ("usePeloton.ts", "useRenpho.ts"):
        h_src = read("hooks", hook)
        check(f"{hook} disables mutation cache retention (gcTime: 0) for credentials", "gcTime: 0" in h_src)


def test_add_data_separates_files_from_connections():
    print("\ntest_add_data_separates_files_from_connections")
    conn = read("components", "import", "Connections.tsx")
    add = read("pages", "AddData.tsx")

    for anchor in (
        "/settings#device-oura",
        "/settings#device-withings",
        "/settings#device-renpho",
        "/settings#device-peloton",
        "/settings#device-apple-health",
    ):
        check(f"Add Data → Connections links to {anchor}", anchor in conn)

    check("Add Data → Connections connects Peloton via shared modal", "<PelotonConnectModal" in conn)
    check("Add Data → Connections connects RENPHO via shared modal", "<RenphoConnectModal" in conn)
    check("Add Data → Connections does not embed CSV import", "RenphoCsvImport" not in conn and "RenphoImport" not in conn)
    check("Add Data → Connections has no error.message leak", ".message" not in conn)

    check("Add Data → Sources includes RENPHO CSV importer", "<RenphoCsvImport />" in add)
    check("Add Data preserves ?import=renpho deep-link", "params.get('import') === 'renpho'" in add)
    check(
        "Add Data header counts all 5 live connections",
        "renphoAuth.data?.connected" in add and "pelotonAuth.data?.connected" in add,
    )
    check("Old mixed RenphoImport.tsx removed", not (SRC / "components" / "import" / "RenphoImport.tsx").exists())


def test_domain_pages_are_safe_and_consistent():
    print("\ntest_domain_pages_are_safe_and_consistent")
    oura = read("pages", "Oura.tsx")
    withings = read("pages", "Withings.tsx")
    workouts = read("pages", "Workouts.tsx")

    check("Biometrics (/oura) header has no 1-click Disconnect", "useOuraDisconnect" not in oura and "disconnectMutation" not in oura)
    check("Biometrics (/oura) links Manage to /settings#device-oura", "/settings#device-oura" in oura)

    check("Body Comp (/scales) supports RENPHO cloud status & sync", "useRenphoStatus" in withings and "useRenphoSync" in withings)
    check("Body Comp (/scales) surfaces RENPHO sync error", "renphoSyncMutation.error" in withings and "renphoSync.error" in withings)
    check("Body Comp (/scales) redirects ?import=renpho to /upload?import=renpho", 'to="/upload?import=renpho"' in withings)
    check("Body Comp (/scales) empty state offers Withings, RENPHO, and CSV", "<RenphoConnectModal" in withings and "/upload?import=renpho" in withings)
    check("Body Comp (/scales) links Manage to Settings → Devices", "/settings#device-withings" in withings and "/settings#device-renpho" in withings)

    check("Workouts (/workouts) supports syncing Peloton & Oura", "usePelotonSync" in workouts and "useOuraSync" in workouts)
    check("Workouts (/workouts) empty state offers Peloton, Oura, and Strong CSV", "<PelotonConnectModal" in workouts and "/upload?type=workouts" in workouts)
    check("Workouts (/workouts) links Manage to Settings → Devices", "/settings#device-peloton" in workouts and "/settings#devices" in workouts)


def _run() -> int:
    test_settings_devices_is_canonical()
    test_add_data_separates_files_from_connections()
    test_domain_pages_are_safe_and_consistent()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
