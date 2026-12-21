"""Inter-channel redundancy, estimated on the encoder's trace (no format change made).

The encoder codes the whole of channel 0 (energies, allocations, coefficients) before channel 1
(core/enc.c), and both share the frame's groups and M/S flags: when channel 1 is decoded, all of
channel 0 is known. Nothing in the format uses it today. Two uses are measured here, each with
the real adaptive models (resets at key packets) and its own initial tables trained apart:

Piste 1, coefficients (the `coef` stream, 8 symbols, 96 contexts): channel 1's context also sees
channel 0 at the same line, u0 (its TCQ index), or u0 rescaled to channel 1's units as the
inter-frame prediction is (spec 5.3: x 2^(e/4), e = Q0 - Q1 + a1 - a0):
  base      the format's contexts (tables trained here: the reference of every difference)
  split     control: channel 1 in its own 96 contexts, without channel 0's values
  xraw      channel 1: x 6 contexts, min(u0, 3) or "band 0 not coded"
  xsc       channel 1: x 8, the rescaled px in 6 classes, or not coded
  xnb       channel 1: x 8, px[k-1] + 2 px[k] + px[k+1] in 6 classes, or not coded
  xmerge    96 contexts: px mixed into the inter-frame term pm (no new table)
  xmerge2   xmerge, channel 1 in its own 96 contexts
Piste 2, energies (the `energy` stream, 16 symbols with escape, 9 contexts): channel 1's residual
r1 against channel 0's residual r0 in the same frame, group and band:
  ectx      channel 1: x 6 contexts, clip(r0, -2, 2), M/S bands apart (x 11)
  pB        channel 1's prediction + round(B r0) (all bands), contexts recomputed (B = .25 .5 .75 1)
  pLR B / pMS B   the same in L/R bands / in M/S bands only
Energy costs include the escapes (the shared `eaesc` model, its suffix bits and sign).

  python eval/xch_lab.py [--rate 128] [--step 1]          train on `train`, measure on `dev`
  python eval/xch_lab.py --dir PATH [--rate 128]          any audio files: 2-fold (each half
                                                          measured with tables trained on the other)
(prints only; writes nothing)
"""
import argparse
import glob
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "py"), os.path.join(ROOT, "eval")]
import corpus  # noqa: E402
from ctx_lab import C, EN, ctx_from  # noqa: E402
from mule import native, params as mp  # noqa: E402

F = 1024
B = {k: i for i, k in enumerate(native.TRACE_FIELDS["band"])}
BETAS = (0.25, 0.5, 0.75, 1.0)
COEF_VARIANTS = {"base": 96, "split": 192, "xraw": 96 * 6, "xsc": 96 * 8, "xnb": 96 * 8,
                 "xmerge": 96, "xmerge2": 192}
EN_VARIANTS = (["base", "split", "ectx"] + [f"p{b:g}" for b in BETAS] + [f"pLR{b:g}" for b in BETAS]
               + [f"pMS{b:g}" for b in BETAS])


def _classes(v, edges):
    return np.searchsorted(np.asarray(edges, float), v, side="right")


def _band_class(b):
    return np.where(b < 8, 0, np.where(b < 16, 1, 2))


# ---------------------------------------------------------------- coefficients
def coef_streams(tr, keys):
    """{variant: (nctx, ctx, sym, resets)} for the coef stream."""
    co = tr[tr[:, 0] == 0]
    bd = tr[tr[:, 0] == 2]
    sym = np.minimum(co[:, C["mag"]], 7)
    ctx0 = co[:, C["ctx"]].astype(np.int64)
    res = np.searchsorted(co[:, C["op"]], keys)
    ch = co[:, C["ch"]]
    fr = co[:, C["frame"]].astype(np.int64)
    line = co[:, C["line"]].astype(np.int64)
    band = co[:, C["band"]].astype(np.int64)
    nfr = int(tr[:, 2].max()) + 1
    # the group of each coefficient row: the last band record before it (same frame and channel)
    bop = bd[:, B["op"]]
    gi = np.searchsorted(bop, co[:, C["op"]], side="right") - 1
    assert (bd[gi, B["frame"]] == fr).all() and (bd[gi, B["ch"]] == ch).all()
    grp = bd[gi, B["group"]].astype(np.int64)
    G = int(bd[:, B["group"]].max()) + 1
    A = np.zeros((nfr, 2, G, 22), np.int64)
    Q = np.zeros((nfr, 2, G, 22), np.int64)
    A[bd[:, B["frame"]], bd[:, B["ch"]], bd[:, B["group"]], bd[:, B["band"]]] = bd[:, B["a"]]
    Q[bd[:, B["frame"]], bd[:, B["ch"]], bd[:, B["group"]], bd[:, B["band"]]] = bd[:, B["q"]]
    # channel 0's index at every (frame, line); -1: not coded
    U0 = np.full(nfr * F + 2, -1, np.int64)
    m0 = ch == 0
    U0[1 + fr[m0] * F + line[m0]] = co[m0, C["mag"]]
    i1 = np.flatnonzero(ch == 1)
    f1, l1, b1, g1 = fr[i1], line[i1], band[i1], grp[i1]
    u0 = U0[1 + f1 * F + l1]
    have = (u0 >= 0) & (A[f1, 0, g1, b1] > 0)
    e = Q[f1, 0, g1, b1] - Q[f1, 1, g1, b1] + A[f1, 1, g1, b1] - A[f1, 0, g1, b1]
    sc = 2.0 ** (e / 4)
    px = np.where(have, u0 * sc, -1.0)
    nb = (np.maximum(U0[f1 * F + l1], 0) + np.maximum(U0[2 + f1 * F + l1], 0)) * sc  # k-1, k+1
    s = np.where(have, 2 * px + nb, -1.0)
    out = {"base": ctx0, "split": ctx0 + 96 * ch}
    c = ctx0.copy()
    c[i1] = 96 * (1 + np.where(have, np.minimum(u0, 3), 4)) + ctx0[i1]
    out["xraw"] = c
    c = ctx0.copy()
    c[i1] = 96 * (1 + np.where(have, _classes(px, [0.5, 1.5, 2.5, 4.5, 8.5]), 6)) + ctx0[i1]
    out["xsc"] = c
    c = ctx0.copy()
    c[i1] = 96 * (1 + np.where(have, _classes(s, [0.5, 2.5, 4.5, 8.5, 16.5]), 6)) + ctx0[i1]
    out["xnb"] = c
    pm = co[i1, C["pm"]].astype(np.int64)
    pxi = np.minimum(np.floor(px + 0.5), 31).astype(np.int64)
    pmx = np.where(have, np.where(pm >= 0, (np.minimum(pm, 31) + pxi + 1) >> 1, pxi), pm)
    c = ctx0.copy()
    c[i1] = ctx_from(co[i1], pmx)
    out["xmerge"] = c
    out["xmerge2"] = c + 96 * ch
    return {k: (COEF_VARIANTS[k], v, sym, res) for k, v in out.items()}, float(np.mean(have)), \
        float(np.mean(ctx_from(co, co[:, C["pm"]].astype(np.int64)) == ctx0))


# ---------------------------------------------------------------- energies
def _esc(r):
    """(energy symbol, eaesc symbol or -1, raw bits) of residuals r (spec 5.4)."""
    a = np.abs(r)
    s = np.where(a <= 7, r + 7, 15)
    v = np.maximum(a - 8, 0)
    k = np.floor(np.log2(v + 1)).astype(np.int64)
    k = np.where(a <= 7, -1, k)
    raw = np.where(a <= 7, 0, k + 1).sum()
    return s, k, float(raw)


def _ctx_of(r, en):
    """The format's energy contexts from residuals r in coding order: band class x |r_prev|."""
    b = en[:, EN["band"]]
    prev = np.r_[0, r[:-1]]
    prev = np.where(b == 0, 0, prev)
    return _band_class(b) * 3 + np.minimum(np.abs(prev), 2)


def energy_streams(tr, keys):
    """{variant: [(stream, nsyms, nctx, ctx, sym, resets)], raw bits} for energies + escapes."""
    en = tr[tr[:, 0] == 1]
    r = en[:, EN["r"]].astype(np.int64)
    ch = en[:, EN["ch"]]
    ms = en[:, EN["ms"]]
    nfr = int(tr[:, 2].max()) + 1
    G = int(en[:, EN["group"]].max()) + 1
    R0 = np.zeros((nfr, G, 22), np.int64)
    m0 = ch == 0
    R0[en[m0, EN["frame"]], en[m0, EN["group"]], en[m0, EN["band"]]] = r[m0]
    r0 = R0[en[:, EN["frame"]], en[:, EN["group"]], en[:, EN["band"]]]
    ctx0 = en[:, EN["ctx"]].astype(np.int64)
    assert (_ctx_of(r, en) == ctx0).all()
    i1 = ch == 1

    def pack(rr, ctx, nctx):
        s, k, raw = _esc(rr)
        eo = en[:, EN["op"]]
        esc = k >= 0
        return [("energy", 16, nctx, ctx, s, np.searchsorted(eo, keys)),
                ("eaesc", 16, 1, np.zeros(esc.sum(), np.int64), k[esc], np.searchsorted(eo[esc], keys))], raw

    out = {"base": pack(r, ctx0, 9), "split": pack(r, ctx0 + 9 * ch, 18)}
    c = ctx0.copy()
    c[i1] = 9 * (1 + np.clip(r0[i1], -2, 2) + 2 + 5 * ms[i1]) + ctx0[i1]
    out["ectx"] = pack(r, c, 99)
    for b in BETAS:
        for name, sel in ((f"p{b:g}", i1), (f"pLR{b:g}", i1 & (ms == 0)), (f"pMS{b:g}", i1 & (ms == 1))):
            rr = np.where(sel, r - np.floor(b * r0 + 0.5).astype(np.int64), r)
            out[name] = pack(rr, _ctx_of(rr, en), 9)
    stats = {}
    for m in (0, 1):
        sel = i1 & (ms == m)
        if sel.sum() > 2:
            stats[m] = (int(sel.sum()), float(np.corrcoef(r[sel], r0[sel])[0, 1]))
    return out, stats


# ---------------------------------------------------------------- jobs
def _trace(wav, rate):
    x, fs = sf.read(wav, dtype="float64", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    p = mp.for_bitrate(rate)
    _m, _v, fstart, tr = native.c_trace(x, p)
    keys = fstart[np.arange(0, len(fstart) - 1, p.keyframe)]
    return x, fs, p, tr, keys


def _all_streams(tr, keys):
    cs, have, ok = coef_streams(tr, keys)
    es, stats = energy_streams(tr, keys)
    out = {f"c:{k}": ([("coef", 8, n, ctx, sym, res)], 0.0) for k, (n, ctx, sym, res) in cs.items()}
    out.update({f"e:{k}": v for k, v in es.items()})
    return out, have, ok, stats


def _train_job(args):
    wav, rate = args
    _x, _fs, _p, tr, keys = _trace(wav, rate)
    st, *_ = _all_streams(tr, keys)
    counts = {}
    for var, (lst, _raw) in st.items():
        for sname, ns, nctx, ctx, sym, _res in lst:
            counts[(var, sname)] = np.bincount(ctx * ns + sym, minlength=nctx * ns).reshape(nctx, ns).astype(float)
    return counts


def _eval_job(args):
    wav, rate, init = args
    x, fs, p, tr, keys = _trace(wav, rate)
    data, _ab = native.c_encode(x, p)
    st, have, ok, stats = _all_streams(tr, keys)
    cost = {}
    for var, (lst, raw) in st.items():
        cost[var] = raw + sum(native.stream_cost(ns, nctx, ctx, sym, res, init[(var, sname)])
                              for sname, ns, nctx, ctx, sym, res in lst)
    return dict(name=os.path.basename(wav), secs=len(x) / fs, bytes=len(data), cost=cost, have=have,
                ok=ok, stats=stats)


def train(ex, wavs, rate):
    counts = {}
    for c in ex.map(_train_job, [(w, rate) for w in wavs]):
        for k, v in c.items():
            counts[k] = counts.get(k, 0) + v
    return {k: native.counts_to_cdf(v) for k, v in counts.items()}


def report(res, label):
    secs = sum(r["secs"] for r in res)
    kbps = sum(r["bytes"] for r in res) * 8 / secs / 1000
    print(f"\n{len(res)} items, {secs:.0f} s, {label}: {kbps:.1f} kb/s")
    print(f"context rule reproduced: {np.mean([r['ok'] for r in res]):.4%} of coefficients; "
          f"channel 1 coefficients with channel 0 coded at the same line: "
          f"{np.mean([r['have'] for r in res]):.1%}")
    for m, lab in ((0, "L/R"), (1, "M/S")):
        n = sum(r["stats"].get(m, (0, 0))[0] for r in res)
        if n:
            cc = sum(r["stats"][m][0] * r["stats"][m][1] for r in res if m in r["stats"]) / n
            print(f"energy residuals, {lab} bands: corr(r1, r0) {cc:+.3f} (mean over items, {n} values)")
    for part, title in (("c", "piste 1, coefficient symbols"), ("e", "piste 2, energies (escapes included)")):
        b0 = np.array([r["cost"][f"{part}:base"] for r in res])
        print(f"\n{title}: base {b0.sum() / secs / 1000:.2f} kb/s")
        print(f"{'variant':10s} {'kb/s':>8s} {'stream %':>9s} {'total %':>8s} {'better':>8s}")
        for k in [k for k in res[0]["cost"] if k.startswith(part + ":")]:
            b = np.array([r["cost"][k] for r in res])
            d = (b.sum() - b0.sum()) / 1000 / secs
            print(f"{k[2:]:10s} {d:+8.3f} {100 * (b.sum() / b0.sum() - 1):+9.2f} {100 * d / kbps:+8.2f} "
                  f"{int((b < b0 - 1e-6).sum()):>3d}/{len(b)}")
    print("\nper item, piste 1 (xnb, xraw) and 2 (ectx), % of the item's total rate:")
    for r in sorted(res, key=lambda r: r["cost"]["c:xnb"] - r["cost"]["c:base"]):
        tot = r["bytes"] * 8
        print(f"  {r['name'][:40]:40s} {r['bytes'] * 8 / r['secs'] / 1000:6.1f} kb/s  " + "  ".join(
            f"{k} {100 * (r['cost'][k] - r['cost'][k[:2] + 'base']) / tot:+6.2f}" for k in ("c:xnb", "c:xraw", "e:ectx")))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rate", type=int, default=128)
    ap.add_argument("--step", type=int, default=1, help="every step-th item of train and dev")
    ap.add_argument("--dir", help="audio files (wav, flac) measured 2-fold instead of train/dev")
    a = ap.parse_args()
    with ProcessPoolExecutor() as ex:
        if a.dir:
            wavs = sorted(glob.glob(os.path.join(a.dir, "*.wav")) + glob.glob(os.path.join(a.dir, "*.flac")))
            res = []
            for k in (0, 1):
                tr_w, ev_w = wavs[k::2], wavs[1 - k::2]
                print(f"fold {k}: training on {len(tr_w)}, measuring {len(ev_w)}...", file=sys.stderr, flush=True)
                init = train(ex, tr_w, a.rate)
                res += list(ex.map(_eval_job, [(w, a.rate, init) for w in ev_w]))
            report(res, f"{a.dir}, 2-fold, --bitrate {a.rate}")
        else:
            tr_w = [w for _n, w in corpus.items("train")[::a.step]]
            ev_w = [w for _n, w in corpus.items("dev")[::a.step]]
            print(f"training on {len(tr_w)} train items...", file=sys.stderr, flush=True)
            init = train(ex, tr_w, a.rate)
            print(f"measuring {len(ev_w)} dev items...", file=sys.stderr, flush=True)
            res = list(ex.map(_eval_job, [(w, a.rate, init) for w in ev_w]))
            report(res, f"dev, --bitrate {a.rate}")


if __name__ == "__main__":
    main()
