"""Objective metrics: alignment, SNR, an internal NMR, and hooks to ViSQOL / PEAQ when installed.

The internal NMR is a crude Johnston-style model (0.5-Bark bands, Schroeder spreading, global
tonality from spectral flatness, Terhardt threshold in quiet with full scale = 96 dB SPL). It is a
fast regression metric for comparing variants of our own encoder, not a validated quality score:
the decisions (G1, G2) rest on ViSQOL / PEAQ and listening.

External tools (both need 48 kHz input; files are resampled with soxr VHQ):
  VISQOL=/path/to/visqol (default: third_party/visqol/bazel-bin/visqol, audio mode, its built-in
         SVR model; VISQOL_MODEL overrides the model)                   -> "visqol" (MOS-LQO, 1..5)
  PEAQ=/path/to/peaq (GstPEAQ; default third_party/peaq-install/bin/peaq) -> "odg" (basic
       version, -4..0), "odg_adv" (advanced version) and "mms2f" (the 2f-model, ~0..100, from
       two MOVs of the basic version: relative comparisons only, see mms_2f)
  Zimtohrli (pyohrli, from third_party/zimtohrli) -> "zimt" (distance, lower is better; ZIMT=0
       turns it off)
"""
import os
import re
import subprocess
import tempfile
from functools import lru_cache

import numpy as np
import soundfile as sf
import soxr
from scipy.signal import butter, correlate, sosfiltfilt

N_FFT, HOP = 2048, 1024
SPL_FS = 96.0                                   # dB SPL of a full-scale sine


def load(path):
    x, fs = sf.read(path, dtype="float64", always_2d=True)
    return x, fs


def align(ref, deg, max_lag=8192):
    """deg shifted onto ref (integer delay found by cross-correlation of the mono sums); both cut
    to their common length. Returns (ref, deg, delay)."""
    if max_lag < 0:
        raise ValueError("align requires a non-negative maximum lag")
    if (ref.ndim != 2 or deg.ndim != 2 or not ref.shape[1] or
            ref.shape[1] != deg.shape[1]):
        raise ValueError("align requires equally many non-zero channels in both inputs")
    n = min(len(ref), len(deg), 10 * 44100)
    if n <= 0:
        raise ValueError("align requires non-empty inputs")
    # Sum per-channel correlations: averaging L and R first would erase anti-phase stereo.
    c = sum(correlate(deg[:n + max_lag, ch], ref[:n, ch], mode="full", method="fft")
            for ch in range(ref.shape[1]))
    zero = n - 1                                # index of lag 0
    lo, hi = max(0, zero - max_lag), min(len(c), zero + max_lag + 1)
    if hi <= lo:
        raise ValueError("align has no correlation values in the requested lag interval")
    window = np.abs(c[lo:hi])
    if not np.isfinite(window).all() or not np.any(window > 0):
        raise ValueError("align has zero or non-finite correlation")
    lag = int(lo + np.argmax(window) - zero)
    if lag >= 0:
        deg = deg[lag:]
    else:
        ref = ref[-lag:]
    m = min(len(ref), len(deg))
    if m == 0:
        raise ValueError("align found no overlapping samples")
    return ref[:m], deg[:m], lag


def snr_db(ref, deg):
    e = np.sum((deg - ref) ** 2)
    return 10 * np.log10(np.sum(ref ** 2) / max(e, 1e-30))


def _bark(f):
    return 13 * np.arctan(0.00076 * f) + 3.5 * np.arctan((f / 7500.0) ** 2)


@lru_cache(maxsize=4)
def _model(fs):
    f = np.fft.rfftfreq(N_FFT, 1 / fs)
    z = _bark(f)
    band = np.minimum((z * 2).astype(int), int(_bark(fs / 2) * 2))   # 0.5-Bark bands
    nb = band.max() + 1
    zc = np.array([z[band == i].mean() if np.any(band == i) else i / 2 for i in range(nb)])
    dz = zc[:, None] - zc[None, :]              # masker j -> maskee i
    sf_db = 15.81 + 7.5 * (dz + 0.474) - 17.5 * np.sqrt(1 + (dz + 0.474) ** 2)
    spread = 10 ** (sf_db / 10)
    # full-scale sine -> band power, to place the threshold in quiet
    t = np.arange(N_FFT) / fs
    w = np.hanning(N_FFT)
    ps = np.abs(np.fft.rfft(w * np.sin(2 * np.pi * 1000 * t))) ** 2
    fs_power = ps.sum()
    fk = np.maximum(f, 20) / 1000
    ath_db = 3.64 * fk ** -0.8 - 6.5 * np.exp(-0.6 * (fk - 3.3) ** 2) + 1e-3 * fk ** 4
    ath_bin = fs_power * 10 ** ((np.minimum(ath_db, 120) - SPL_FS) / 10)
    ath = np.array([ath_bin[band == i].min() * np.sum(band == i) if np.any(band == i) else np.inf
                    for i in range(nb)])
    return band, nb, zc, spread, ath, w


def _frames(x):
    if not len(x):
        return np.zeros((0, N_FFT))
    if len(x) < N_FFT:
        return np.pad(x, (0, N_FFT - len(x)))[None, :]
    n = 1 + (len(x) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    return x[idx]


def nmr(ref, deg, fs):
    """Internal NMR on aligned signals. Returns dict: nmr_db (total, power mean over frames and
    bands), nmr_max_db (mean over frames of the worst band), adf (fraction of frames whose worst
    band is above 1.5 dB, i.e. likely audible)."""
    band, nb, zc, spread, ath, w = _model(fs)
    tot, worst, disturbed, count = 0.0, 0.0, 0, 0
    for ch in range(ref.shape[1]):
        R = np.abs(np.fft.rfft(_frames(ref[:, ch]) * w, axis=1)) ** 2
        E = np.abs(np.fft.rfft(_frames(deg[:, ch] - ref[:, ch]) * w, axis=1)) ** 2
        Rb = np.zeros((len(R), nb))
        Eb = np.zeros((len(R), nb))
        for i in range(nb):
            m = band == i
            Rb[:, i] = R[:, m].sum(axis=1)
            Eb[:, i] = E[:, m].sum(axis=1)
        C = Rb @ spread.T
        geo = np.exp(np.mean(np.log(R[:, 1:] + 1e-20), axis=1))
        sfm_db = 10 * np.log10(geo / (R[:, 1:].mean(axis=1) + 1e-20) + 1e-20)
        alpha = np.clip(sfm_db / -60.0, 0, 1)[:, None]
        offset = alpha * (14.5 + zc[None, :]) + (1 - alpha) * 5.5
        T = np.maximum(C * 10 ** (-offset / 10), ath[None, :])
        r = Eb / T
        keep = Rb.sum(axis=1) > 1e-9 * N_FFT    # ignore digital silence
        r = r[keep]
        if not len(r):
            continue
        frame = r.mean(axis=1)
        tot += frame.sum()
        worst += (10 * np.log10(r.max(axis=1) + 1e-20)).sum()
        disturbed += int(np.sum(r.max(axis=1) > 10 ** 0.15))
        count += len(r)
    if not count:
        return {"nmr_db": float("nan"), "nmr_max_db": float("nan"), "adf": float("nan")}
    return {"nmr_db": 10 * np.log10(tot / count), "nmr_max_db": worst / count,
            "adf": disturbed / count}


_VISQOL_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "third_party", "visqol", "bazel-bin", "visqol")
_PEAQ_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "third_party", "peaq-install", "bin", "peaq")
_VISQOL_MODEL_DEFAULT = _VISQOL_DEFAULT + ".runfiles/__main__/model/libsvm_nu_svr_model.txt"


def _to48k(x, fs, path):
    y = soxr.resample(x, fs, 48000, quality="VHQ") if fs != 48000 else x
    sf.write(path, np.clip(y, -1, 1), 48000, subtype="PCM_16")


def _peaq_env(peaq, **flags):
    """The environment for the GstPEAQ binary `peaq`: its plugin directory, when it has one, in
    GST_PLUGIN_PATH; flags: variables of the local build (PEAQ_MOVS="1", PEAQ_FRAMES="1",
    eval/gstpeaq-local.patch)."""
    env = dict(os.environ, **flags)
    plug = os.path.join(os.path.dirname(os.path.dirname(peaq)), "lib", "gstreamer-1.0")
    if os.path.isdir(plug):
        env["GST_PLUGIN_PATH"] = plug + os.pathsep + env.get("GST_PLUGIN_PATH", "")
    return env


def peaq_text(ref, deg, fs, **flags):
    """GstPEAQ's output (basic model) for deg against ref, both written at 48 kHz to temporary
    files. flags: see _peaq_env. "" if PEAQ is not installed."""
    peaq = os.environ.get("PEAQ", _PEAQ_DEFAULT)
    if not peaq or not os.path.exists(peaq):
        return ""
    with tempfile.TemporaryDirectory() as d:
        r, g = os.path.join(d, "ref.wav"), os.path.join(d, "deg.wav")
        _to48k(ref, fs, r)
        _to48k(deg, fs, g)
        return _run_retry([peaq, r, g], env=_peaq_env(peaq, **flags))


_PEAQ_LINE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 ]*?):\s*([-+0-9.eEinfa]+)\s*$", re.M)


def peaq_movs(ref, deg, fs):
    """PEAQ basic's ODG ("odg") and every model output variable the local GstPEAQ prints
    (PEAQ_MOVS), by its printed name ("Total NMRB", "ADBB"...; the last value of each)."""
    out = {}
    for name, value in _PEAQ_LINE.findall(peaq_text(ref, deg, fs, PEAQ_MOVS="1")):
        try:
            out[name] = float(value)
        except ValueError:
            pass
    out["odg"] = out.pop("Objective Difference Grade", float("nan"))
    return out


def external(ref, deg, fs):
    """ViSQOL / PEAQ scores for the tools configured in the environment ({} if none)."""
    out = {}
    vis, peaq = os.environ.get("VISQOL", _VISQOL_DEFAULT), os.environ.get("PEAQ", _PEAQ_DEFAULT)
    if vis and not os.path.exists(vis):
        if "VISQOL" in os.environ:
            raise FileNotFoundError(f"VISQOL does not exist: {vis}")
        vis = None
    if peaq and not os.path.exists(peaq):
        if "PEAQ" in os.environ:
            raise FileNotFoundError(f"PEAQ does not exist: {peaq}")
        peaq = None
    if not vis and not peaq:
        return out
    with tempfile.TemporaryDirectory() as d:
        r, g = os.path.join(d, "ref.wav"), os.path.join(d, "deg.wav")
        _to48k(ref, fs, r)
        _to48k(deg, fs, g)
        if vis:
            cmd = [vis, "--reference_file", r, "--degraded_file", g]
            model = os.environ.get("VISQOL_MODEL", _VISQOL_MODEL_DEFAULT)
            if model and not os.path.exists(model) and "VISQOL_MODEL" in os.environ:
                raise FileNotFoundError(f"VISQOL_MODEL does not exist: {model}")
            if os.path.exists(model):           # else the binary looks in ./model/ (cwd)
                cmd += ["--similarity_to_quality_model", model]
            txt = _run_retry(cmd, timeout=1800)
            out["visqol"] = _score(r"MOS-LQO:\s*([-\d.]+)", txt, "ViSQOL")
        if peaq:
            env = _peaq_env(peaq)
            for key, extra in (("odg", []), ("odg_adv", ["--advanced"])):
                txt = _run_retry([peaq, *extra, r, g], env=dict(env, PEAQ_MOVS="1") if not extra else env)
                out[key] = _score(r"Objective Difference Grade:\s*([-\d.]+)", txt, f"PEAQ {key}")
                if not extra:
                    out["mms2f"] = mms_2f(_mov(txt, "AvgModDiff1B"), _mov(txt, "ADBB"))
                    if not np.isfinite(out["mms2f"]):
                        raise ValueError("PEAQ basic: MOVs required by mms2f are missing or non-finite")
    return out


def _mov(txt, name):
    """The last value of a MOV printed by the local GstPEAQ (PEAQ_MOVS), NaN if absent"""
    m = re.findall(rf"^\s*{re.escape(name)}:\s*([-\d.einf]+)", txt, re.M)
    return float(m[-1]) if m else float("nan")


def mms_2f(avg_mod_diff1, adb):
    """The 2f-model (Kastner and Herre, WASPAA 2019): an estimated MUSHRA score from two MOVs of
    PEAQ Basic. Its constants were fitted on another PEAQ implementation: with GstPEAQ the score
    is only meaningful relatively (codec A against codec B, variant against base). Not clipped to
    0..100 (unlike seabass-2f), so that near transparency differences stay visible."""
    if not np.isfinite(avg_mod_diff1) or not np.isfinite(adb):
        return float("nan")
    s = 56.1345 / (1 + (-0.0282 * avg_mod_diff1 - 0.8628) ** 2) - 27.1451 * adb + 86.3515
    return float(s)


def subsonic(x, fs, fc=20.0):
    """Zero-phase high-pass below fc: DC and rumble are inaudible, and some codecs (Opus: 3 Hz DC
    reject) remove them, which would otherwise dominate the error and fool the alignment."""
    sos = butter(4, fc, "highpass", fs=fs, output="sos")
    return sosfiltfilt(sos, x, axis=0)


def _run_retry(cmd, env=None, timeout=600, tries=3):
    """stdout of a successful external measurement; retry timeouts, never hide failures."""
    last_error = None
    for _ in range(tries):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            last_error = e
            continue
        if result.returncode == 0:
            return result.stdout
        raise RuntimeError(f"external measurement failed ({result.returncode}): {cmd[0]}: "
                           f"{result.stderr.strip()}")
    raise RuntimeError(f"external measurement timed out after {tries} attempts: {cmd[0]}") from last_error


def _score(pattern, text, label):
    match = re.search(pattern, text)
    if not match:
        raise ValueError(f"{label}: score missing from external tool output")
    value = float(match.group(1))
    if not np.isfinite(value):
        raise ValueError(f"{label}: non-finite score from external tool")
    return value


def prepare(ref, fs, deg_path):
    """The decoded file at ref's rate and channel count, both signals high-passed (subsonic) and
    aligned, as every measurement sees them: (ref, deg, lag)."""
    deg, fs2 = load(deg_path)
    if fs2 != fs:
        deg = soxr.resample(deg, fs2, fs, quality="VHQ")
    if deg.shape[1] != ref.shape[1]:
        if deg.shape[1] == 1:
            deg = np.repeat(deg, ref.shape[1], axis=1)
        elif ref.shape[1] == 1:
            ref = np.repeat(ref, deg.shape[1], axis=1)  # every degraded channel is measured
        else:
            raise ValueError(f"incompatible channel counts: reference {ref.shape[1]}, degraded {deg.shape[1]}")
    return align(subsonic(ref, fs), subsonic(deg, fs))


def evaluate(ref_path, deg_path):
    ref, fs = load(ref_path)
    ref, deg, lag = prepare(ref, fs, deg_path)
    res = {"delay": lag, "snr_db": snr_db(ref, deg)}
    res.update(nmr(ref, deg, fs))
    res.update(external(ref, deg, fs))
    res.update(zimtohrli(ref, deg, fs))
    return res


def zimtohrli(ref, deg, fs):
    """Zimtohrli (Google; third_party/zimtohrli, its pyohrli module installed in the venv):
    "zimt", the distance (0 = identical, lower is better), mean of the channels, at 48 kHz.
    {} if pyohrli is missing or ZIMT=0."""
    if os.environ.get("ZIMT", "1") == "0":
        return {}
    try:
        import pyohrli
    except ImportError:
        return {}
    z = pyohrli.Pyohrli()
    r48 = soxr.resample(ref, fs, 48000, quality="VHQ")
    d48 = soxr.resample(deg, fs, 48000, quality="VHQ")
    d = [z.distance(np.clip(r48[:, c], -1, 1), np.clip(d48[:, c], -1, 1)) for c in range(ref.shape[1])]
    value = float(np.mean(d))
    if not np.isfinite(value):
        raise ValueError("Zimtohrli returned a non-finite distance")
    return {"zimt": value}
