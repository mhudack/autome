"""HUD-276: the first tick of a long date axis must not be clipped at the left
edge ("ov '25"). Runs edgeAwareAnchor and longTickLabel from panelKit.tsx in
node through the esbuild vite ships."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "pk.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/components/charts/panelKit.tsx"), "--bundle",
                        "--format=esm", "--platform=node", "--jsx=automatic", "--log-level=error",
                        f"--outfile={mod}"], check=True, cwd=FRONTEND)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def test_anchor_starts_at_left_edge_only():
    r = run_js("console.log(JSON.stringify([0, 29, 30, 60, 200].map(m.edgeAwareAnchor)))")
    assert r == ["start", "start", "middle", "middle", "middle"], r


def test_first_tick_label_keeps_its_year():
    r = run_js("console.log(JSON.stringify([m.longTickLabel('2025-11-01',0,false), m.longTickLabel('2026-02-01',1,false), m.longTickLabel('2026-01-01',2,false)]))")
    assert r == ["Nov '25", "Feb", "Jan '26"], r


def test_long_axis_renders_through_edge_tick():
    src = (FRONTEND / "src/components/charts/panelKit.tsx").read_text()
    assert "<EdgeTick" in src[src.index("export function longAxis"):]


def _run():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, e)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
