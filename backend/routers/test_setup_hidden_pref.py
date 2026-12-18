"""setup.hidden: the dashboard's "Get set up" module, hidden per person (HUD-294).

Run: python backend/routers/test_setup_hidden_pref.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi import HTTPException  # noqa: E402

from backend.routers import preferences as P  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


def test_default_and_type():
    check("shown unless hidden", P.DEFAULTS["setup.hidden"] is False)
    check("true or false only (stored values must mean one thing)", "setup.hidden" in P.BOOLEAN_KEYS)
    for bad in ("yes", 1, None):
        try:
            P.set_preferences(P.PreferenceUpdate(values={"setup.hidden": bad}), user=type("U", (), {"user_id": 1})())
            check(f"{bad!r} refused", False)
        except HTTPException as e:
            check(f"{bad!r} refused", e.status_code == 400)


def test_oauth_has_no_welcome_detour():
    from backend.routers import auth
    import inspect
    src = inspect.getsource(auth)
    check("no first-run detour in the authorization", "/welcome" not in src and "_onboarding_detour" not in src)
    from backend.services import device_connect
    check("/welcome is no longer a return path", "/welcome" not in device_connect.RETURN_TO_ALLOWED)


def _run():
    test_default_and_type()
    test_oauth_has_no_welcome_detour()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
