"""The avatar generator keeps each agent's diary hue (HUD-379).

frontend/scripts/agent_avatars.py ports PALETTE (components/charts/panelKit.tsx)
and agentHueIndex (lib/agentDiary.ts) to Python. If either side drifts, an
agent's Linear avatar and its diary entries disagree on its color.

Plain Python, no pytest: `python frontend/scripts/test_agent_avatars.py`.
The hard-coded pins always run. When node and esbuild are in
frontend/node_modules, every role is also checked against the TypeScript
function itself.
"""
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parent
PANELKIT = FRONTEND / "src" / "components" / "charts" / "colors.ts"
AGENT_DIARY = FRONTEND / "src" / "lib" / "agentDiary.ts"
ESBUILD = FRONTEND / "node_modules" / ".bin" / "esbuild"

_spec = importlib.util.spec_from_file_location("agent_avatars", HERE / "agent_avatars.py")
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

# agentHueIndex(slug, 5), computed from lib/agentDiary.ts with esbuild + node
# on Oct 21 2026.
PINNED = {
    "backend-engineer": 0,
    "frontend-engineer": 2,
    "ios-engineer": 4,
    "finance": 3,
    "intern": 1,
}


def ts_palette() -> list[str]:
    src = PANELKIT.read_text()
    m = re.search(r"export const PALETTE\s*=\s*\[([^\]]*)\]", src)
    assert m, f"no PALETTE in {PANELKIT}"
    colors = re.findall(r"['\"](#[0-9a-fA-F]{6})['\"]", m.group(1))
    assert colors, f"PALETTE in {PANELKIT} has no hex colors"
    return colors


def test_palette_matches_panelkit():
    assert [c.lower() for c in gen.PALETTE] == [c.lower() for c in ts_palette()], \
        f"generator {gen.PALETTE} != panelKit {ts_palette()}"


def test_pinned_hue_indexes():
    assert len(gen.PALETTE) == 5
    for slug, idx in PINNED.items():
        got = gen.agent_hue_index(slug, 5)
        assert got == idx, f"{slug}: {got} != {idx}"


def test_hash_edges():
    assert gen.agent_hue_index("anything", 0) == 0
    assert gen.agent_hue_index("", 5) == 0
    # A long slug overflows 32 bits; the TS wraps with >>> 0.
    assert 0 <= gen.agent_hue_index("x" * 200, 5) < 5


def test_no_black_tile_and_unique_monograms():
    assert len(set(gen.ROLES.values())) == len(gen.ROLES)
    for role in gen.ROLES:
        assert gen.agent_color(role) in gen.PALETTE, role


def test_every_role_has_a_png():
    out = FRONTEND / "public" / "agent-avatars"
    for role in gen.ROLES:
        assert (out / f"{role}.png").is_file(), f"missing {role}.png; run agent_avatars.py"


def test_matches_typescript_when_node_is_here():
    node = shutil.which("node")
    if not node or not ESBUILD.exists():
        print("  (node or esbuild not here: hard-coded pins only)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        entry = Path(tmp) / "entry.ts"
        entry.write_text(
            f"import {{ agentHueIndex }} from {json.dumps(str(AGENT_DIARY))}\n"
            f"const slugs: string[] = {json.dumps(list(gen.ROLES))}\n"
            "console.log(JSON.stringify(Object.fromEntries(slugs.map(s => [s, agentHueIndex(s, 5)]))))\n"
        )
        bundle = Path(tmp) / "out.cjs"
        subprocess.run([str(ESBUILD), str(entry), "--bundle", "--platform=node", "--format=cjs",
                        "--log-level=error", f"--outfile={bundle}"], check=True, cwd=FRONTEND)
        got = json.loads(subprocess.run([node, str(bundle)], check=True, capture_output=True, text=True).stdout)
    for role in gen.ROLES:
        assert gen.agent_hue_index(role, 5) == got[role], f"{role}: python {gen.agent_hue_index(role, 5)} != ts {got[role]}"
    for slug, idx in PINNED.items():
        assert got[slug] == idx, f"pin for {slug} is stale: ts says {got[slug]}"


def _run() -> int:
    failed = 0
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {e!r}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
