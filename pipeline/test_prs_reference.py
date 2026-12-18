"""Regression tests for the PRS reference builder's chromosome loop.

The loop was rewritten for the dense psychiatric scores — streamed instead of
buffered, checkpointed per chromosome, three attempts with backoff. That code
is meant to run unattended for 12-20 hours, so the failure paths are the point:
a chromosome that dies half way must not leave its partial dosages in the
running total, and a run that dies at chr20 must resume at chr20.

No network and no tabix: subprocess.Popen is replaced with a fake that streams
canned VCF text. Pure-stdlib — `python pipeline/test_prs_reference.py`.
"""

import gzip
import json
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "backend", "services"))
sys.path.insert(0, os.path.join(REPO, "pipeline"))

import prs_reference as P  # noqa: E402
from prs import ScoreVariant  # noqa: E402


# Three samples, two superpopulations.
SAMPLES = ["S1", "S2", "S3"]
PANEL = {"S1": "EUR", "S2": "EUR", "S3": "AFR"}


def _vcf(chrom, sites):
    """Minimal VCF text: header line then one row per (pos, ref, alt, gts)."""
    head = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t" + "\t".join(SAMPLES)
    rows = [head]
    for pos, ref, alt, gts in sites:
        rows.append(f"{chrom}\t{pos}\t.\t{ref}\t{alt}\t.\t.\t.\tGT\t" + "\t".join(gts))
    return "\n".join(rows) + "\n"


class _FakeProc:
    """Enough of Popen to drive the loop, including dying part way through."""

    def __init__(self, text, die_after=None, returncode=0):
        self._lines = text.splitlines(keepends=True)
        self._die_after = die_after
        self.returncode = returncode
        self.stderr = _FakeStream("boom" if returncode else "")
        self.stdout = self
        self._closed = False
        self._n = 0

    def __iter__(self):
        for line in self._lines:
            if self._die_after is not None and self._n >= self._die_after:
                raise OSError("connection reset by peer")
            self._n += 1
            yield line

    def close(self):
        self._closed = True

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        pass


class _FakeStream:
    def __init__(self, text):
        self._text = text

    def read(self):
        return self._text

    def close(self):
        pass


def _install_fake_popen(script):
    """script: chrom -> list of _FakeProc factories, one per attempt."""
    calls = {"n": 0}

    def fake_popen(cmd, **kwargs):
        # cmd is ["tabix", "-h", "-R", bedpath, url]; the url carries the chrom
        url = cmd[-1]
        chrom = next(c for c in script if f"{c}." in url or url.endswith(c))
        attempts = script[chrom]
        proc = attempts[min(calls["n"], len(attempts) - 1)] if callable(attempts) else attempts.pop(0)
        calls["n"] = 0
        return proc() if callable(proc) else proc

    P.subprocess.Popen = fake_popen
    return calls


def _variants():
    """Two chromosomes, two sites each. Weights make the maths checkable."""
    return [
        ScoreVariant(chrom="chr1", pos=100, effect_allele="A", other_allele="G", weight=1.0),
        ScoreVariant(chrom="chr1", pos=200, effect_allele="T", other_allele="C", weight=2.0),
        ScoreVariant(chrom="chr2", pos=300, effect_allele="A", other_allele="G", weight=10.0),
        ScoreVariant(chrom="chr2", pos=400, effect_allele="T", other_allele="C", weight=20.0),
    ]


def _setup(tmp):
    P.OUT_DIR = tmp
    P.kg_vcf_url = lambda chrom: f"http://example.invalid/{chrom}.vcf.gz"
    P.BACKOFF_SECONDS = 0
    P.CHROM_TIMEOUT = 3600


def test_happy_path_scores_and_clears_checkpoint():
    tmp = tempfile.mkdtemp()
    _setup(tmp)
    chr1 = _vcf("chr1", [(100, "G", "A", ["0|1", "1|1", "0|0"]),
                         (200, "C", "T", ["0|0", "0|1", "1|1"])])
    chr2 = _vcf("chr2", [(300, "G", "A", ["1|1", "0|0", "0|0"]),
                         (400, "C", "T", ["0|0", "0|0", "0|1"])])
    P.subprocess.Popen = lambda cmd, **kw: _FakeProc(chr1 if "chr1" in cmd[-1] else chr2)

    art = P.score_reference("PGSTEST", _variants(), PANEL)

    # S1: chr1 one A (1.0) + chr2 two A (20.0) = 21.0
    assert art["n_used"] == 4, art["n_used"]
    assert art["coverage"] == 1.0
    assert art["skipped_chromosomes"] == []
    eur = art["distributions"]["EUR"]
    assert eur["n"] == 2
    assert art["distributions"]["ALL"]["n"] == 3
    # the checkpoint is cleaned up on success
    assert not os.path.exists(os.path.join(tmp, ".PGSTEST.ckpt.json.gz"))


def test_a_chromosome_that_dies_does_not_leak_partial_dosages():
    """The failure this rewrite exists for: a half-streamed chromosome has
    already added dosages, and they cannot be taken back out of a total."""
    tmp = tempfile.mkdtemp()
    _setup(tmp)
    chr1 = _vcf("chr1", [(100, "G", "A", ["0|1", "1|1", "0|0"]),
                         (200, "C", "T", ["0|0", "0|1", "1|1"])])
    chr2 = _vcf("chr2", [(300, "G", "A", ["1|1", "0|0", "0|0"]),
                         (400, "C", "T", ["0|0", "0|0", "0|1"])])

    def popen(cmd, **kw):
        if "chr2" in cmd[-1]:
            # dies after the header + first site, every attempt
            return _FakeProc(chr2, die_after=2)
        return _FakeProc(chr1)

    P.subprocess.Popen = popen
    art = P.score_reference("PGSTEST2", _variants(), PANEL)

    # chr2 contributed nothing at all — not even the site it managed to read.
    assert art["n_used"] == 2, art["n_used"]
    assert art["skipped_chromosomes"] == ["chr2"]
    assert art["coverage"] == 0.5
    # chr1 alone gives [1.0, 4.0, 4.0]. chr2's weights are 10 and 20, so a
    # leaked partial chromosome shows up as a score in double figures.
    scores = art["distributions"]["ALL"]["sorted_scores"]
    assert scores == [1.0, 4.0, 4.0], scores
    assert max(scores) < 10.0, scores
    # and the site it half-read is not in the variant list either
    assert all(v["chrom"] == "chr1" for v in art["variants"]), art["variants"]


def test_a_retry_that_succeeds_counts_the_chromosome_once():
    tmp = tempfile.mkdtemp()
    _setup(tmp)
    chr1 = _vcf("chr1", [(100, "G", "A", ["0|1", "1|1", "0|0"]),
                         (200, "C", "T", ["0|0", "0|1", "1|1"])])
    chr2 = _vcf("chr2", [(300, "G", "A", ["1|1", "0|0", "0|0"]),
                         (400, "C", "T", ["0|0", "0|0", "0|1"])])
    state = {"chr2_attempts": 0}

    def popen(cmd, **kw):
        if "chr2" in cmd[-1]:
            state["chr2_attempts"] += 1
            if state["chr2_attempts"] == 1:
                return _FakeProc(chr2, die_after=2)   # first go dies
            return _FakeProc(chr2)                     # second go is clean
        return _FakeProc(chr1)

    P.subprocess.Popen = popen
    art = P.score_reference("PGSTEST3", _variants(), PANEL)

    assert state["chr2_attempts"] == 2
    assert art["n_used"] == 4, art["n_used"]          # not 5 — no double count
    assert art["skipped_chromosomes"] == []


def test_resume_picks_up_where_the_checkpoint_left_off():
    tmp = tempfile.mkdtemp()
    _setup(tmp)
    # A checkpoint that says chr1 is already scored.
    ckpt = os.path.join(tmp, ".PGSTEST4.ckpt.json.gz")
    with gzip.open(ckpt, "wt") as f:
        json.dump({"raw": {"S1": 1.0, "S2": 4.0, "S3": 4.0},
                   "eaf": {"chr1:100": 0.5, "chr1:200": 0.5},
                   "used_variants": [{"chrom": "chr1", "pos": 100, "ref": "G",
                                      "effect": "A", "other": "G", "weight": 1.0},
                                     {"chrom": "chr1", "pos": 200, "ref": "C",
                                      "effect": "T", "other": "C", "weight": 2.0}],
                   "n_used": 2, "samples": SAMPLES,
                   "done": ["chr1"], "skipped": []}, f)

    chr2 = _vcf("chr2", [(300, "G", "A", ["1|1", "0|0", "0|0"]),
                         (400, "C", "T", ["0|0", "0|0", "0|1"])])
    seen = {"chroms": []}

    def popen(cmd, **kw):
        seen["chroms"].append("chr1" if "chr1" in cmd[-1] else "chr2")
        return _FakeProc(chr2)

    P.subprocess.Popen = popen
    art = P.score_reference("PGSTEST4", _variants(), PANEL)

    assert seen["chroms"] == ["chr2"], seen["chroms"]   # chr1 never re-read
    assert art["n_used"] == 4                            # 2 resumed + 2 fresh


def test_checkpoint_is_written_after_each_chromosome():
    tmp = tempfile.mkdtemp()
    _setup(tmp)
    chr1 = _vcf("chr1", [(100, "G", "A", ["0|1", "1|1", "0|0"]),
                         (200, "C", "T", ["0|0", "0|1", "1|1"])])
    seen = []

    def popen(cmd, **kw):
        # chr2 always fails, so the run ends with a checkpoint on disk that
        # records chr1's work — the thing that makes an overnight crash cheap.
        if "chr2" in cmd[-1]:
            seen.append(os.path.exists(os.path.join(tmp, ".PGSTEST5.ckpt.json.gz")))
            return _FakeProc(chr1, die_after=0)
        return _FakeProc(chr1)

    P.subprocess.Popen = popen
    P.score_reference("PGSTEST5", _variants(), PANEL)

    assert seen and seen[0] is True, "chr1 was not checkpointed before chr2 ran"


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
