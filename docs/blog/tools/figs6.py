"""Figures of the noise-filling blog post (docs/blog/06-bruit.md), in the style of figs.py.
Figures 1 and 3 are schemas (synthetic curves); figure 2 encodes the EBU SQAM castanets; figure 4 shows spectrograms and statistics of a
copyrighted recording (allowed: no audio is published), encoded here at --bitrate 128.

    .venv/bin/python docs/blog/tools/figs6.py [names...]      (default: all)
"""
import os
import sys

import subprocess
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import figs  # noqa: E402
from figs import BLUE, FILL_BLUE, INK, MUTED, ORANGE, ROOT, plt, save  # noqa: E402

GREY = "#adb5bd"


def b6_fig1_trous():
    """Schema: the three holes of a frame. (a) a band without bits: only its energy is sent;
    (b) a coded band with a coarse step: most of its coefficients rounded to zero; (c) a band right
    in mean energy but still over the frame's 8 short blocks while the original moves."""
    rng = np.random.default_rng(11)
    fig, axs = plt.subplots(1, 3, figsize=(13.5, 4.2))
    # (a)
    a = axs[0]
    k = np.arange(48)
    lev = 1.0 * np.exp(-k / 40) * (0.6 + 0.4 * rng.random(48))
    lo, hi = 18, 32
    a.bar(k[:lo], lev[:lo], width=1, color=GREY, lw=0)
    a.bar(k[hi:], lev[hi:], width=1, color=GREY, lw=0)
    a.axvspan(lo - 0.5, hi - 0.5, color="#f1f3f5", lw=0)
    e = np.sqrt(np.mean(lev[lo:hi] ** 2))
    a.plot([lo - 0.5, hi - 0.5], [e, e], color=ORANGE, lw=2.4, ls="--")
    a.text((lo + hi) / 2 - 0.5, e + 0.08, "seule l'énergie\nest transmise", ha="center", color=ORANGE, fontsize=11)
    a.set_title("1. une bande sans bits", fontsize=13, color=INK)
    a.set_xlabel("fréquence")
    # (b)
    b = axs[1]
    k = np.arange(32)
    orig = np.abs(rng.normal(0, 1, 32)) * 0.5 + 0.1
    q = np.where(orig > 0.62, np.round(orig / 0.5) * 0.5, 0.0)
    b.bar(k, orig, width=0.9, color="none", ec=GREY, lw=1.2, label="l'original")
    b.bar(k, q, width=0.9, color=BLUE, lw=0, label="décodé")
    for i in np.flatnonzero(q == 0):
        b.plot([i], [0.03], marker="x", color=ORANGE, ms=6, mew=1.6)
    b.text(31.5, 1.45, "x : coefficient arrondi à zéro\n(silence en v3)", ha="right", color=ORANGE, fontsize=11)
    b.set_ylim(0, 1.75)
    b.legend(loc="upper left", frameon=False, fontsize=10)
    b.set_title("2. les zéros d'une bande codée", fontsize=13, color=INK)
    b.set_xlabel("coefficients d'une bande")
    # (c)
    c = axs[2]
    blk = np.arange(8)
    en = np.array([0.15, 0.16, 1.0, 0.7, 0.48, 0.33, 0.24, 0.18])
    c.bar(blk, en, width=0.75, color=FILL_BLUE, ec=BLUE, lw=1.2, label="l'original")
    m = np.sqrt(np.mean(en ** 2))
    c.plot([-0.5, 7.5], [m, m], color=ORANGE, lw=2.4, ls="--", label="bruit stationnaire")
    c.legend(loc="upper right", frameon=False, fontsize=10)
    c.set_xticks(blk)
    c.set_xticklabels([str(i + 1) for i in blk])
    c.set_ylim(0, 1.25)
    c.set_title("3. le mouvement dans la trame", fontsize=13, color=INK)
    c.set_xlabel("blocs courts de la trame")
    for ax in axs:
        ax.set_yticks([])
    axs[0].set_ylabel("niveau")
    fig.text(0.5, -0.04, "schéma : ce que le décodeur ne reçoit pas, dans une trame", ha="center", color=MUTED,
             fontsize=11)
    fig.tight_layout()
    save(fig, "b6-fig1-trous")


def b6_fig2_castagnettes():
    """The EBU SQAM castanets, 10 to 20 kHz: the original, MULE (production, --bitrate 128)
    without the zeros' noise (nf_off_db -99: no level sent, the zeros left silent, as in v3) and
    with it. Titles carry the share of spectrogram cells (23 ms x 43 Hz, 12-20 kHz) more than
    10 dB under the original."""
    import soundfile as sf
    from matplotlib.colors import LinearSegmentedColormap
    sys.path[:0] = [os.path.join(ROOT, "py")]
    from mule import native
    from mule import params as mp
    src = os.path.join(ROOT, "data", "corpus", "castanets.wav")
    x, fs = sf.read(src, always_2d=True)
    outs = []
    for kw in ({"nf_off_db": -99.0}, {}):
        data, _ = native.c_encode(x, mp.for_bitrate(128, **kw))
        with tempfile.TemporaryDirectory() as t:
            enc, dec = os.path.join(t, "a.mule"), os.path.join(t, "a.wav")
            open(enc, "wb").write(data)
            subprocess.run([os.path.join(ROOT, "build", "mule-dec"), enc, dec], check=True, capture_output=True)
            outs.append(sf.read(dec, always_2d=True)[0][:len(x)])
    n, hop = 1024, 512

    def stft(a, n=n, hop=hop):
        fr = np.lib.stride_tricks.sliding_window_view(a.mean(axis=1), n)[::hop] * np.hanning(n)
        return 10 * np.log10(np.abs(np.fft.rfft(fr, axis=1)) ** 2 + 1e-20)

    S = [stft(x)] + [stft(o) for o in outs]
    f = np.fft.rfftfreq(n, 1 / fs)
    hb = (f >= 12000) & (f <= 20000)
    live = S[0][:, hb] > S[0][:, hb].max() - 70
    holes = [100 * np.mean((s[:, hb] < S[0][:, hb] - 10)[live]) for s in S[1:]]
    cmap = LinearSegmentedColormap.from_list("ink", ["#ffffff", "#a5d8ff", "#1971c2", "#0b2e59", "#000000"])
    t0, t1, nz, hz = 1.0, 3.0, 512, 128                  # the plot: 2 s, finer in time
    i0, i1 = int(t0 * fs), int(t1 * fs)
    Z = [stft(a[i0:i1], nz, hz) for a in [x] + outs]
    fz = np.fft.rfftfreq(nz, 1 / fs)
    band = (fz >= 10000) & (fz <= 20000)
    tt = t0 + (np.arange(len(Z[0])) * hz + nz / 2) / fs
    hi_db = np.percentile(Z[0][:, band], 99.5)
    fig, axs = plt.subplots(1, 3, figsize=(13.5, 4.6), sharey=True)
    titles = ["l'original", f"MULE sans le bruit des zéros (comme la v3)\ntrous : {holes[0]:.0f} %",
              f"MULE avec (v4, v5)\ntrous : {holes[1]:.0f} %"]
    for ax, s, title in zip(axs, Z, titles):
        ax.pcolormesh(tt, fz[band] / 1000, s[:, band].T, vmin=hi_db - 75, vmax=hi_db, cmap=cmap, shading="auto",
                      rasterized=True)
        ax.set_title(title, fontsize=12, color=INK)
        ax.set_xlabel("temps (s)")
    axs[0].set_ylabel("fréquence (kHz)")
    fig.text(0.5, -0.05, "castagnettes (EBU SQAM), MULE à 128 kb/s, de 1 à 3 s ; trous : sur tout l'extrait, cellules de 12 à 20 kHz "
             "à plus de 10 dB sous l'original", ha="center", color=MUTED, fontsize=11)
    fig.tight_layout()
    save(fig, "b6-fig2-castagnettes")
    print(f"holes: without {holes[0]:.1f} %, with {holes[1]:.1f} %")


def b6_fig3_pente_enveloppe():
    """Schema, two panels. Left: a band without bits between two coded neighbours, in dB over
    frequency: flat noise (a step) against the v4 slope (the line through the neighbours' levels,
    within +-6 dB at the band's edges, same energy). Right: a cymbal hit in one long frame, the
    energy of the 8 short blocks against their mean (stationary noise); the peak 5 dB above the
    mean makes the envelope guard code the band."""
    rng = np.random.default_rng(5)
    fig, (a, b) = plt.subplots(1, 2, figsize=(13, 4.6), gridspec_kw={"width_ratios": [1.25, 1]})

    # left: the slope
    edges = [0, 10, 22, 36]                      # three bands, the middle one without bits
    lv = [-20.0, None, -38.0]                    # the neighbours' levels (dB)
    f = np.arange(0, 36)
    orig = -16 - 0.62 * f + 1.6 * rng.standard_normal(len(f))
    for i in (0, 2):
        lo, hi = edges[i], edges[i + 1]
        a.bar(f[lo:hi], orig[lo:hi] + 60, bottom=-60, width=1, color=GREY, lw=0)
        a.plot([lo - 0.5, hi - 0.5], [lv[i]] * 2, color=INK, lw=1.4)
    lo, hi = edges[1], edges[2]
    a.axvspan(lo - 0.5, hi - 0.5, color="#f1f3f5", lw=0)
    a.plot(f[lo:hi], orig[lo:hi], color=MUTED, lw=1.2, ls=":")
    a.text(lo + 7, orig[lo + 7] - 5, "l'original", color=MUTED, fontsize=10)
    c0, c1 = (edges[0] + edges[1]) / 2 - 0.5, (edges[2] + edges[3]) / 2 - 0.5
    x = np.linspace(lo - 0.5, hi - 0.5, 50)
    line = lv[0] + (lv[2] - lv[0]) * (x - c0) / (c1 - c0)
    mid = line.mean()
    line = mid + np.clip(line - mid, -6, 6)       # within +-6 dB at the edges
    e = 10 * np.log10(np.mean(10 ** (orig[lo:hi] / 10)))   # the band's energy, kept exact
    line += e - 10 * np.log10(np.mean(10 ** (line / 10)))
    a.plot([lo - 0.5, hi - 0.5], [e, e], color=ORANGE, lw=2.4, ls="--")
    a.plot(x, line, color=BLUE, lw=2.6)
    a.annotate("bruit plat (v3)", (lo + 1.5, e), (lo - 1, e + 10), color=ORANGE, fontsize=11,
               arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.2))
    a.annotate("bruit en pente (v4)", (hi - 3, line[-8]), (hi - 1, line[-8] - 11), color=BLUE, fontsize=11,
               arrowprops=dict(arrowstyle="->", color=BLUE, lw=1.2))
    a.text((lo + hi) / 2 - 0.5, -64, "bande sans bits", ha="center", va="top", color=INK, fontsize=11, clip_on=False)
    a.text(c0, -64, "codée", ha="center", va="top", color=INK, fontsize=11, clip_on=False)
    a.text(c1, -64, "codée", ha="center", va="top", color=INK, fontsize=11, clip_on=False)
    a.set_ylim(-60, -5)
    a.set_xlim(-1, 36)
    a.set_xticks([])
    a.set_yticks([])
    a.set_xlabel("fréquence", labelpad=34)
    a.set_ylabel("niveau (dB)")
    a.set_title("la pente : suivre les voisines, sans un bit", fontsize=13, color=INK)

    # right: the envelope guard
    blk = np.arange(8)
    en = np.array([-30.0, -29.5, -14.0, -17.5, -21.0, -24.0, -26.5, -28.5])   # a hit in block 2
    mean = 10 * np.log10(np.mean(10 ** (en / 10)))
    b.bar(blk, en + 40, bottom=-40, width=0.75, color=FILL_BLUE, ec=BLUE, lw=1.2)
    b.plot([-0.5, 7.5], [mean, mean], color=ORANGE, lw=2.4, ls="--")
    b.plot([-0.5, 7.5], [mean + 5, mean + 5], color=INK, lw=1.2, ls=":")
    b.text(7.45, mean - 3.2, "moyenne : bruit stationnaire", ha="right", color=ORANGE, fontsize=11)
    b.text(7.45, mean + 5.6, "moyenne + 5 dB", ha="right", color=INK, fontsize=11)
    b.annotate("crête au-dessus :\nla bande est codée", (2, en[2] + 0.3), (3.6, -9.5), color=BLUE, fontsize=11,
               arrowprops=dict(arrowstyle="->", color=BLUE, lw=1.2))
    b.set_ylim(-40, -4)
    b.set_xlim(-0.6, 7.6)
    b.set_xticks(blk)
    b.set_xticklabels([str(i + 1) for i in blk])
    b.set_yticks([])
    b.set_xlabel("les 8 blocs courts de la trame (2,9 ms de pas)")
    b.set_ylabel("énergie de la bande (dB)")
    b.set_title("la garde d'enveloppe : un coup de cymbale", fontsize=13, color=INK)

    fig.text(0.5, -0.04, "schéma : les deux cas d'une bande haute sans bits dans une trame longue",
             ha="center", color=MUTED, fontsize=11)
    fig.tight_layout()
    save(fig, "b6-fig3-pente-enveloppe")


def b6_fig4_television():
    """Beethoven, piano concerto no. 4 (corpus item b_ludwig_van_beethoven59, test set): the
    recording carries a CRT's line-scan whistle at 15 625 Hz, in MULE's band 20 (13.4-17.2 kHz),
    below MULE's hearing threshold there. Top: the original and MULE (production, --bitrate 128)
    spectrograms of the band; bottom: the line's level over time, steady in the original, flickering
    in MULE (coded in one frame, noise in the next)."""
    import soundfile as sf
    from matplotlib.colors import LinearSegmentedColormap
    src = os.path.join(ROOT, "data", "corpus", "b_ludwig_van_beethoven59.wav")
    with tempfile.TemporaryDirectory() as t:
        enc, dec = os.path.join(t, "a.mule"), os.path.join(t, "a.wav")
        subprocess.run([os.path.join(ROOT, "tools", "mule-enc"), "--quiet", "--bitrate", "128", src, enc],
                       check=True)
        subprocess.run([os.path.join(ROOT, "build", "mule-dec"), enc, dec], check=True, capture_output=True)
        y, fs = sf.read(dec)
    x, fs = sf.read(src)
    n, hop, f0 = 4096, 1024, 15625.0
    w = np.hanning(n)

    def stft(a):
        fr = np.lib.stride_tricks.sliding_window_view(a[:len(x)].mean(axis=1), n)[::hop] * w
        return 10 * np.log10(np.abs(np.fft.rfft(fr, axis=1)) ** 2 + 1e-20)

    X, Y = stft(x), stft(y)
    f = np.fft.rfftfreq(n, 1 / fs)
    tt = (np.arange(len(X)) * hop + n / 2) / fs
    band = (f >= 13400) & (f <= 17200)
    k = int(round(f0 * n / fs))
    line = lambda S: 10 * np.log10((10 ** (S[:, k - 2:k + 3] / 10)).sum(axis=1))   # noqa: E731
    lx, ly = line(X), line(Y)
    jumps = lambda v: 100 * np.mean(np.abs(np.diff(v)) > 6)                        # noqa: E731
    cmap = LinearSegmentedColormap.from_list("ink", ["#ffffff", "#a5d8ff", "#1971c2", "#0b2e59", "#000000"])
    lo_db, hi_db = np.percentile(X[:, band], 20), np.percentile(X[:, k], 90) + 2
    fig = plt.figure(figsize=(13, 7.4))
    gs = fig.add_gridspec(2, 2, height_ratios=[1.25, 1], hspace=0.42, wspace=0.08)
    for i, (S, title) in enumerate(((X, "l'original"), (Y, "MULE, 128 kb/s"))):
        ax = fig.add_subplot(gs[0, i])
        ax.pcolormesh(tt, f[band] / 1000, S[:, band].T, vmin=lo_db, vmax=hi_db, cmap=cmap, shading="auto",
                      rasterized=True)
        ax.set_title(title, fontsize=13, color=INK)
        ax.set_xlabel("temps (s)")
        if i == 0:
            ax.set_ylabel("fréquence (kHz)")
            ax.annotate("15 625 Hz : le balayage\nligne d'un téléviseur", (3.0, 15.63), (4.2, 16.55), color=ORANGE,
                        fontsize=11, arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.4),
                        bbox=dict(boxstyle="round,pad=0.3", fc="white", ec=ORANGE, lw=1))
        else:
            ax.set_yticklabels([])
    ax = fig.add_subplot(gs[1, :])
    ax.plot(tt, lx - lx.max(), color=INK, lw=1.6, label=f"l'original ({jumps(lx):.1f} % de sauts de plus de 6 dB)")
    ax.plot(tt, ly - lx.max(), color=BLUE, lw=1.4, label=f"MULE ({jumps(ly):.0f} % de sauts de plus de 6 dB)")
    ax.set_xlim(tt[0], tt[-1])
    ax.set_xlabel("temps (s)")
    ax.set_ylabel("niveau de la raie (dB)")
    ax.set_title("la raie à 15 625 Hz, pas à pas (23 ms)", fontsize=13, color=INK)
    ax.legend(loc="lower left", frameon=False, fontsize=11)
    fig.text(0.5, 0.0, "Beethoven, concerto pour piano n° 4 (Pollini, Barenboim) ; bande 20 de MULE, 13,4 à 17,2 kHz",
             ha="center", color=MUTED, fontsize=11)
    save(fig, "b6-fig4-television")


ALL = [b6_fig1_trous, b6_fig2_castagnettes, b6_fig3_pente_enveloppe, b6_fig4_television]

if __name__ == "__main__":
    figs.style()
    want = sys.argv[1:]
    for fn in ALL:
        if not want or any(w in fn.__name__ for w in want):
            fn()
