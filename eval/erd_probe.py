"""The erd probe (core/mule_enc.h, eval/results/ERD-PROBE.md) against production, at equal rate.

Per item and target rate R, the production --bitrate settings (params.for_bitrate) with erd 0 at
R x 0.97, R and R x 1.03 (the rate-quality curve of the item), and each erd variant at R. Each
variant's judges are compared with erd 0 interpolated (log rate) at the variant's own rate:
PEAQ basic and advanced, NMR, Zimtohrli over the whole item, and Zimtohrli as the median of
3-second windows (more robust: the whole-item distance can jump by a factor 5 for 2 % of rate on
some items, as on corpus-public pilot-006, and a few windows jump as well; their median does not).

  python eval/erd_probe.py [--set dev] [--dir DIR] [--rates 96,128,160] [--erd 3,1] [-j 8]
                           [--out data/erd/dev.json]

The measurements are resumable (--out is reread; done rows are skipped); --report only prints the
report of an existing --out.
"""
import argparse
import dataclasses
import glob
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing as mp

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "py")]
STRETCH = (0.97, 1.0, 1.03)                     # erd 0's rate points around each target
WIN_S = 3.0


def zimt_windows(ref, deg, fs):
    """Median Zimtohrli distance of WIN_S windows (no overlap), each the mean of the channels."""
    import pyohrli
    import soxr
    z = pyohrli.Pyohrli()
    r48 = soxr.resample(ref, fs, 48000, quality="VHQ")
    d48 = soxr.resample(deg, fs, 48000, quality="VHQ")
    w = int(WIN_S * 48000)
    out = []
    for k in range(0, len(r48) - w + 1, w):
        out.append(np.mean([z.distance(np.clip(r48[k:k + w, c], -1, 1), np.clip(d48[k:k + w, c], -1, 1))
                            for c in range(r48.shape[1])]))
    return float(np.median(out)) if out else float("nan")


def job(arg):
    name, wav, rate, stretch, erd = arg
    import soundfile as sf
    import metrics
    from mule import native, params
    x, fs = sf.read(wav, dtype="float64", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    p = dataclasses.replace(params.for_bitrate(rate * stretch), erd=erd)
    data, audio_bytes = native.c_encode(x[:, :2], p)
    with tempfile.TemporaryDirectory() as w:
        enc, dec, ref = (os.path.join(w, n) for n in ("e.mule", "d.wav", "r.wav"))
        with open(enc, "wb") as f:
            f.write(data)
        subprocess.run([os.path.join(ROOT, "build", "mule-dec"), enc, dec], check=True,
                       stdout=subprocess.DEVNULL)
        sf.write(ref, x[:, :2], fs, subtype="PCM_16")
        m = metrics.evaluate(ref, dec)
        r, d, _lag = metrics.prepare(metrics.load(ref)[0], fs, dec)
        zw = zimt_windows(r, d, fs)
    return dict(item=name, rate=rate, stretch=stretch, erd=erd,
                kbps=audio_bytes * 8 / (len(x) / fs) / 1000,
                odg=m.get("odg"), odg_adv=m.get("odg_adv"), nmr=m.get("nmr_db"),
                zimt=1e4 * m["zimt"] if "zimt" in m else None, zimt_win=1e4 * zw)


JUDGES = (("odg", +1), ("odg_adv", +1), ("nmr", -1), ("zimt", -1), ("zimt_win", -1))


def report(rows):
    for rate in sorted({r["rate"] for r in rows}):
        R = [r for r in rows if r["rate"] == rate]
        items = sorted({r["item"] for r in R})
        for erd in sorted({r["erd"] for r in R if r["erd"]}):
            dr, D = [], {k: [] for k, _ in JUDGES}
            for it in items:
                base = sorted((r for r in R if r["item"] == it and r["erd"] == 0), key=lambda r: r["kbps"])
                var = [r for r in R if r["item"] == it and r["erd"] == erd]
                if len(base) < len(STRETCH) or not var:
                    continue
                v = var[0]
                at = [r for r in base if r["stretch"] == 1.0][0]
                dr.append(100 * (v["kbps"] / at["kbps"] - 1))
                lr = np.log([r["kbps"] for r in base])
                for k, _ in JUDGES:
                    if v[k] is None or any(r[k] is None for r in base):
                        continue
                    D[k].append(v[k] - np.interp(np.log(v["kbps"]), lr, [r[k] for r in base]))
            if not dr:
                continue
            print(f"{rate} kb/s, erd {erd}: {len(dr)} items, rate {np.mean(dr):+.2f} % against erd 0 "
                  f"at the same setting; at equal rate (erd 0 interpolated):")
            for k, sign in JUDGES:
                d = np.array(D[k])
                if not len(d):
                    continue
                se = d.std(ddof=1) / np.sqrt(len(d)) if len(d) > 1 else float("nan")
                print(f"    {k:9s} {d.mean():+.4f} +- {se:.4f}   better on {int((sign * d > 0).sum())}/{len(d)}"
                      f"   worst {d[np.argmin(sign * d)]:+.4f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", default="dev", help="eval/corpus.py subset (default dev)")
    ap.add_argument("--dir", help="audio files (wav, flac) instead of --set")
    ap.add_argument("--rates", default="96,128,160")
    ap.add_argument("--erd", default="3,1", help="the variants measured against erd 0")
    ap.add_argument("-j", type=int, default=os.cpu_count() // 2 or 1)
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "erd", "dev.json"))
    ap.add_argument("--report", action="store_true", help="only the report of --out")
    a = ap.parse_args()
    rows = json.load(open(a.out)) if os.path.exists(a.out) else []
    if not a.report:
        if a.dir:
            wavs = sorted(glob.glob(os.path.join(a.dir, "*.wav")) + glob.glob(os.path.join(a.dir, "*.flac")))
            items = [(os.path.splitext(os.path.basename(w))[0], w) for w in wavs]
        else:
            import corpus
            items = corpus.items(a.set)
        if not items:
            sys.exit("no items")
        rates = [float(r) for r in a.rates.split(",")]
        erds = [int(e) for e in a.erd.split(",")]
        todo = [(n, w, r, s, 0) for n, w in items for r in rates for s in STRETCH]
        todo += [(n, w, r, 1.0, e) for n, w in items for r in rates for e in erds]
        done = {(r["item"], r["rate"], r["stretch"], r["erd"]) for r in rows}
        todo = [t for t in todo if (t[0], t[2], t[3], t[4]) not in done]
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        print(f"{len(items)} items, {len(todo)} encodes to measure", flush=True)
        with ProcessPoolExecutor(a.j, mp_context=mp.get_context("spawn")) as ex:
            futs = [ex.submit(job, t) for t in todo]
            for i, f in enumerate(as_completed(futs), 1):
                rows.append(f.result())
                if i % 20 == 0 or i == len(futs):
                    json.dump(rows, open(a.out, "w"), indent=1)
                    print(f"  {i}/{len(futs)}", flush=True)
    report(rows)


if __name__ == "__main__":
    main()
