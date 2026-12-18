"""Feature flag for hosted "Order a genome" flow + genome.computer recommendation.

Verifies:
1. `ORDER_GENOME` defaults to False for everyone (operators included) when
   PostHog is off, undefined, unreachable, or missing an analytics id; honors
   `ORDER_GENOME_ENABLED` and fails closed on invalid env typos.
2. `GET /api/me/features` exposes `order_genome` (False when off, True when on).
3. `POST /api/genome/connect` returns 404 when `order_genome` is off and passes
   the flag gate when on; `GET /api/genome/connect` preserves `has_genome`,
   hides ordering for no-row / expired / abandoned-stub rows when off, keeps
   live in-progress trackers readable (with `can_order: False`), and lets
   existing orders continue via `/permissions` and `/import`.
4. `fly.toml` explicitly sets `ORDER_GENOME_ENABLED = "false"`.
5. Frontend surfaces gate "Order a genome" behind `features?.order_genome`,
   guard against expired-order duplication and loading flashes, validate
   `EmptyState` `href` schemes, and recommend `https://genome.computer` for
   users without whole-genome sequencing.

`python backend/routers/test_order_genome_flag.py`.
"""

import asyncio
import contextlib
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402

from backend.auth.dependencies import User  # noqa: E402
from backend.routers import features as F  # noqa: E402
from backend.routers import genome_connect as GC_ROUTER  # noqa: E402
from backend.services import analytics as A  # noqa: E402
from backend.services import genome_computer as GC  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def test_flag_defaults_off_and_respects_env():
    print("\ntest_flag_defaults_off_and_respects_env")
    saved_env = os.environ.get("ORDER_GENOME_ENABLED")
    saved_ph = os.environ.get("POSTHOG_ENABLED")
    saved_remote = A._remote_flag
    saved_id_fn = A.id_for_user
    try:
        os.environ.pop("ORDER_GENOME_ENABLED", None)
        os.environ.pop("POSTHOG_ENABLED", None)
        A._flag_cache.clear()
        check("ORDER_GENOME is in DEFAULT_OFF_FLAGS", A.ORDER_GENOME in A.DEFAULT_OFF_FLAGS)
        check("off by default for operator when PostHog disabled",
              A.feature_enabled(1, A.ORDER_GENOME, is_operator=True) is False)
        check("off by default for non-operator when PostHog disabled",
              A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is False)

        os.environ["POSTHOG_ENABLED"] = "1"
        A.TOKEN = "phc_test_placeholder_token"
        A._ids[1] = "11111111-1111-4111-8111-111111111111"
        A._ids[2] = "22222222-2222-4222-8222-222222222222"

        A._flag_cache.clear()
        A._remote_flag = lambda did, key, op: None
        check("undefined in PostHog → False for operator",
              A.feature_enabled(1, A.ORDER_GENOME, is_operator=True) is False)
        check("undefined in PostHog → False for non-operator",
              A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is False)

        def boom(did, key, op):
            raise RuntimeError("posthog unreachable")

        A._flag_cache.clear()
        A._remote_flag = boom
        check("PostHog outage → False for operator",
              A.feature_enabled(1, A.ORDER_GENOME, is_operator=True) is False)
        check("PostHog outage → False for non-operator",
              A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is False)

        A._flag_cache.clear()
        A.id_for_user = lambda uid: None
        check("operator with no analytics_id → False for DEFAULT_OFF_FLAGS",
              A.feature_enabled(99, A.ORDER_GENOME, is_operator=True) is False)
        A.id_for_user = saved_id_fn

        A._flag_cache.clear()
        A._remote_flag = lambda did, key, op: True
        check("PostHog True enables ORDER_GENOME when no env override",
              A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is True)

        os.environ["ORDER_GENOME_ENABLED"] = "false"
        A._flag_cache.clear()
        check("ORDER_GENOME_ENABLED=false overrides PostHog True",
              A.feature_enabled(1, A.ORDER_GENOME, is_operator=True) is False
              and A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is False)

        os.environ["ORDER_GENOME_ENABLED"] = "flase"
        A._flag_cache.clear()
        check("unrecognized ORDER_GENOME_ENABLED typo fails closed (False)",
              A.feature_enabled(1, A.ORDER_GENOME, is_operator=True) is False
              and A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is False)

        os.environ["ORDER_GENOME_ENABLED"] = "   "
        A._flag_cache.clear()
        check("whitespace-only ORDER_GENOME_ENABLED defers to PostHog",
              A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is True)

        os.environ["ORDER_GENOME_ENABLED"] = "true"
        A._flag_cache.clear()
        A._remote_flag = lambda did, key, op: False
        check("ORDER_GENOME_ENABLED=true enables flag",
              A.feature_enabled(2, A.ORDER_GENOME, is_operator=False) is True)
    finally:
        A._remote_flag = saved_remote
        A.id_for_user = saved_id_fn
        A._flag_cache.clear()
        A._ids.pop(1, None)
        A._ids.pop(2, None)
        if saved_env is None:
            os.environ.pop("ORDER_GENOME_ENABLED", None)
        else:
            os.environ["ORDER_GENOME_ENABLED"] = saved_env
        if saved_ph is None:
            os.environ.pop("POSTHOG_ENABLED", None)
        else:
            os.environ["POSTHOG_ENABLED"] = saved_ph


def test_features_and_genome_connect_endpoints():
    print("\ntest_features_and_genome_connect_endpoints")
    saved_env = os.environ.get("ORDER_GENOME_ENABLED")
    saved_ph = os.environ.get("POSTHOG_ENABLED")
    saved_cfg = GC_ROUTER._cfg_or_none
    saved_db = GC_ROUTER.get_db_context
    saved_has = GC_ROUTER._has_genome
    saved_row = GC_ROUTER._row
    saved_refresh = GC_ROUTER._refresh
    saved_req_perms = GC.request_permissions
    saved_start_import = GC_ROUTER.start_import
    saved_save = GC_ROUTER._save

    class DummyConn:
        def commit(self):
            pass

    @contextlib.contextmanager
    def dummy_db():
        yield DummyConn()

    prod_cfg = GC.config({
        "GENOME_COMPUTER_ENV": "production",
        "GENOME_COMPUTER_API_KEY": "gc_live_test",
    })
    staging_cfg = GC.config({
        "GENOME_COMPUTER_STAGING_API_KEY": "gc_test_key",
        "GENOME_COMPUTER_TEST_EMAILS": "other@example.com",
    })

    try:
        os.environ["ORDER_GENOME_ENABLED"] = "false"
        os.environ.pop("POSTHOG_ENABLED", None)
        user = User("user@example.com", "Test", "", user_id=42)
        GC_ROUTER.get_db_context = dummy_db

        feats_off = asyncio.run(F.my_features(user))
        check("/api/me/features returns order_genome=False when flag is off",
              feats_off.get("order_genome") is False, str(feats_off))

        # cfg is None and available_to is False preserve has_genome
        GC_ROUTER._cfg_or_none = lambda: None
        GC_ROUTER._has_genome = lambda conn, uid: True
        st_unconf = GC_ROUTER.connect_status(user)
        check("cfg=None preserves has_genome=True and returns can_order=False",
              st_unconf == {"available": False, "has_genome": True, "can_order": False}, str(st_unconf))

        GC_ROUTER._cfg_or_none = lambda: staging_cfg
        st_unavail = GC_ROUTER.connect_status(user)
        check("available_to=False preserves has_genome=True and returns can_order=False",
              st_unavail == {"available": False, "has_genome": True, "can_order": False}, str(st_unavail))

        # Flag OFF with prod_cfg
        GC_ROUTER._cfg_or_none = lambda: prod_cfg
        GC_ROUTER._row = lambda conn, uid, env: None
        st_has = GC_ROUTER.connect_status(user)
        check("flag OFF + has_genome=True preserves has_genome=True",
              st_has == {"available": False, "has_genome": True, "can_order": False}, str(st_has))

        GC_ROUTER._has_genome = lambda conn, uid: False
        st_no_row = GC_ROUTER.connect_status(user)
        check("flag OFF + no row returns available=False, can_order=False, has_genome=False",
              st_no_row == {"available": False, "has_genome": False, "can_order": False}, str(st_no_row))

        refreshed = []
        GC_ROUTER._refresh = lambda conn, cfg, row: (refreshed.append(row), row)[1]

        # Flag OFF with expired or abandoned stub row short-circuits without refreshing GC
        for label, row in [
            ("expired", {"id": 1, "genome_connection_id": "gconn_exp", "status": "expired"}),
            ("abandoned stub", {"id": 2, "genome_connection_id": None, "status": "awaiting_customer"}),
        ]:
            GC_ROUTER._row = lambda conn, uid, env, r=row: r
            st = GC_ROUTER.connect_status(user)
            check(f"flag OFF + {label} row returns available=False, can_order=False without refreshing",
                  st == {"available": False, "has_genome": False, "can_order": False} and not refreshed, str(st))

        got_404 = False
        try:
            GC_ROUTER.connect_start(user)
        except HTTPException as exc:
            got_404 = exc.status_code == 404
        check("POST /api/genome/connect returns 404 when flag is off", got_404)

        # Existing live order still tracks, can request permissions, and can import while flag is OFF
        live_row = {
            "id": 9, "user_id": 42, "environment": "production",
            "genome_connection_id": "gconn_1", "status": "connected",
            "access_status": "active", "journey": "new_order",
            "stage": "ready", "permissions": [{"permission": "genome_bundle_downloads", "status": "granted"}],
            "updated_at": GC_ROUTER._now(), "stage_updated_at": None,
            "imported_at": None, "imported_bundle_version": None, "bundle_version": None,
        }
        GC_ROUTER._row = lambda conn, uid, env: live_row
        GC_ROUTER._save = lambda conn, rid, fields: None
        GC.request_permissions = lambda cfg, gid, idem: {"customer_url": "https://gc.test/perms"}
        GC_ROUTER.start_import = lambda uid, env, force=False: True

        tracked = GC_ROUTER.connect_status(user)
        check("existing live order still tracks when flag is off, with can_order=False",
              tracked.get("available") is True and tracked.get("can_order") is False
              and tracked.get("connection", {}).get("stage") == "ready", str(tracked))
        perms = GC_ROUTER.connect_permissions(user)
        check("existing live order can still request permissions when flag is off",
              perms.get("customer_url") == "https://gc.test/perms", str(perms))
        imp = GC_ROUTER.connect_import(user)
        check("existing live order can still trigger import when flag is off",
              imp == {"started": True}, str(imp))

        # Flag ON behavior across endpoints
        os.environ["ORDER_GENOME_ENABLED"] = "true"
        feats_on = asyncio.run(F.my_features(user))
        check("/api/me/features returns order_genome=True when flag is on",
              feats_on.get("order_genome") is True, str(feats_on))

        GC_ROUTER._row = lambda conn, uid, env: None
        GC_ROUTER._has_genome = lambda conn, uid: False
        st_on = GC_ROUTER.connect_status(user)
        check("flag ON + no genome + no row returns available=True, can_order=True",
              st_on.get("available") is True and st_on.get("can_order") is True, str(st_on))

        GC_ROUTER._row = lambda conn, uid, env: {
            "id": 1, "user_id": 42, "environment": "production",
            "genome_connection_id": "gconn_exp", "status": "expired",
            "access_status": None, "journey": "new_order", "stage": "awaiting_customer",
            "permissions": "[]", "updated_at": GC_ROUTER._now(),
            "stage_updated_at": None, "imported_at": None,
            "imported_bundle_version": None, "bundle_version": None,
        }
        st_on_exp = GC_ROUTER.connect_status(user)
        check("flag ON + no genome + expired row returns can_order=True",
              st_on_exp.get("available") is True and st_on_exp.get("can_order") is True, str(st_on_exp))

        GC_ROUTER._has_genome = lambda conn, uid: True
        GC_ROUTER._row = lambda conn, uid, env: None
        st_on_has = GC_ROUTER.connect_status(user)
        check("flag ON + has_genome=True returns can_order=False",
              st_on_has.get("available") is True and st_on_has.get("can_order") is False, str(st_on_has))

        # POST /api/genome/connect passes flag gate when ON (hits 409 already-has-genome rather than 404)
        got_409 = False
        try:
            GC_ROUTER.connect_start(user)
        except HTTPException as exc:
            got_409 = exc.status_code == 409
        check("POST /api/genome/connect passes flag gate when ON", got_409)
    finally:
        GC_ROUTER._cfg_or_none = saved_cfg
        GC_ROUTER.get_db_context = saved_db
        GC_ROUTER._has_genome = saved_has
        GC_ROUTER._row = saved_row
        GC_ROUTER._refresh = saved_refresh
        GC.request_permissions = saved_req_perms
        GC_ROUTER.start_import = saved_start_import
        GC_ROUTER._save = saved_save
        if saved_env is None:
            os.environ.pop("ORDER_GENOME_ENABLED", None)
        else:
            os.environ["ORDER_GENOME_ENABLED"] = saved_env
        if saved_ph is None:
            os.environ.pop("POSTHOG_ENABLED", None)
        else:
            os.environ["POSTHOG_ENABLED"] = saved_ph


def test_fly_toml_and_frontend_wiring():
    print("\ntest_fly_toml_and_frontend_wiring")
    if (ROOT / "fly.toml").exists():
        fly = (ROOT / "fly.toml").read_text()
        check("fly.toml explicitly sets ORDER_GENOME_ENABLED = \"false\"",
              'ORDER_GENOME_ENABLED = "false"' in fly)

    src = ROOT / "frontend" / "src"
    fe_features = (src / "hooks" / "useFeatures.ts").read_text()
    check("useFeatures.ts declares order_genome flag", "order_genome: boolean" in fe_features)

    genome_src = (src / "hooks" / "useGenomeSource.ts").read_text()
    check("useGenomeSource.hasWgs covers legacy pre-m155 wgs_vcf/genome_bundle sources",
          "genome?.source === 'wgs_vcf'" in genome_src and "genome?.source === 'genome_bundle'" in genome_src)

    empty_state = (src / "components" / "common" / "EmptyState.tsx").read_text()
    check("EmptyState validates href scheme and uses noopener noreferrer",
          "/^https?:\\/\\//i.test(a.href)" in empty_state and 'rel="noopener noreferrer"' in empty_state)

    order_tsx = (src / "components" / "genome" / "GenomeOrder.tsx").read_text()
    check("GenomeOrderCard gates offer behind features?.order_genome",
          "!features?.order_genome" in order_tsx and "data.can_order" in order_tsx)
    check("GenomeComputerRecommendation links safely to https://genome.computer",
          "GENOME_COMPUTER_URL = 'https://genome.computer'" in order_tsx
          and 'target="_blank"' in order_tsx and 'rel="noreferrer"' in order_tsx)

    no_genome = (src / "components" / "genome" / "NoGenome.tsx").read_text()
    check("NoGenomeState gates ordering, avoids loading flash, and recommends genome.computer",
          "!!features?.order_genome" in no_genome and "featuresLoading" in no_genome
          and "GENOME_COMPUTER_URL" in no_genome)

    dna = (src / "pages" / "DNA.tsx").read_text()
    check("DNA.tsx array header gates ordering, suppresses rec during active order/load, and links genome.computer",
          "!!features?.order_genome" in dna and "orderUnderWay" in dna
          and "GENOME_COMPUTER_URL" in dna)

    connections = (src / "components" / "import" / "Connections.tsx").read_text()
    check("Connections.tsx gates ordering, prevents expired-order duplicate card, avoids flash, and recommends genome.computer",
          "!!features?.order_genome" in connections and "!genomeSource.hasWgs" in connections
          and "c.status !== 'expired' && <GenomeOrderCard" in connections
          and "!genome.isLoading && !featuresLoading" in connections
          and "GENOME_COMPUTER_URL" in connections)

    genome_import = (src / "components" / "import" / "GenomeImport.tsx").read_text()
    check("GenomeImport.tsx shows GenomeComputerRecommendation only when loaded, !hasWgs, no active order, and !canOrder",
          "<GenomeComputerRecommendation" in genome_import and "!hasWgs" in genome_import
          and "!orderUnderWay && !canOrder" in genome_import)


def _run():
    test_flag_defaults_off_and_respects_env()
    test_features_and_genome_connect_endpoints()
    test_fly_toml_and_frontend_wiring()
    if failures:
        print(f"\nFAILED: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
