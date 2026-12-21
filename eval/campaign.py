"""A large comparison of MULE, Opus and Apple AAC on a music library: tracks drawn at random, a
30-second excerpt from the middle of each, every codec at several settings, the judges of
eval/metrics.py (Zimtohrli, PEAQ basic and advanced, NMR), then each codec interpolated per item
at the setting whose mean rate over the corpus is 96, 128 and 160 kb/s, and paired statistics.

  campaign.py prepare LIBRARY [--n 300] [--seed 2026]   tracks and excerpts (data/campaign/)
  campaign.py calibrate [--items 40]                    rates only: the settings' mean kb/s
  campaign.py run [-j N]                                every item x configuration (resumable;
                                                        VISQOL= to leave ViSQOL out)
  campaign.py report                                    rate matching and statistics (Markdown)

Selection by rounds: the artists that have FLAC tracks (artist = first folder below LIBRARY) in a
random order (the seed), one track of each per round, until n tracks: no artist weighs more than
another (a large box set no more than a single album); tracks of at least 40 s. Excerpts: 44.1 kHz, 16-bit stereo (mono duplicated), from the middle of the track.
Everything is written under data/campaign/ (git-ignored): the track list stays private, and the
excerpts are never published (copyrighted music); only the statistics are.
"""
import argparse
import csv
import fcntl
import glob
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "data", "campaign")
SRC = os.path.join(OUT, "src")
RESULTS = os.path.join(OUT, "results.csv")
TRACKS = os.path.join(OUT, "tracks.json")
PROVENANCE = RESULTS + ".provenance.json"
FAILURES = os.path.join(OUT, "failures.json")
RESULTS_LOCK = RESULTS + ".lock"
EXCERPT_S = 30.0
RATES = (96, 128, 160)
# Historical c224 (a CRT line scan in a Beethoven recording) must not be excluded by item ID:
# IDs are local to each prepared corpus. Reintroduce an exclusion only with its excerpt SHA-256
# bound in tracks.json; validated_exclusions() refuses an unbound or mismatched identity.
EXCLUDE = {}

# the settings of each codec, from the calibration on the first 40 excerpts (their mean rates
# must bracket RATES): Opus 88.0 96.3 128.7 160.8 176.7 kb/s; Apple AAC (TVBR: its steps of 9)
# 92.1 106.9 120.8 137.2 152.9 185.7; MULE about 90 103 121 136 150 171
CONFIGS = {                     # (MULE first: A in the report's comparisons)
    "mule": [f"mule_{q:g}" for q in (-2.5, -4, -6, -7.5, -9, -11)],
    "opus": [f"opusnd_{k}" for k in (88, 96, 128, 160, 176)],
    "aac": [f"aapl_q{q}" for q in (45, 54, 63, 73, 82, 91)],
}
# encoder variants measured after the campaign (run --families NAME, report --families ...): the
# threshold in quiet (refcodecs.Mule's ath20, athrg), a wider q range since their rates move
FAMILIES = {**CONFIGS, **{f"mule_{v}": [f"mule-{v}_{q:g}" for q in (-1, -2.5, -4, -6, -7.5, -9, -11, -12.5)]
                          for v in ("ath20", "athrg", "athl")},
            # the target rate mode (params.for_bitrate, mule-enc --bitrate: the rate leveler)
            "mule_br": [f"mule-br_{k}" for k in (80, 96, 112, 128, 144, 160, 176, 192)],
            # with Opus' band allocation mixed in (opa_mode 3, 75 % of the masks; 24/11/2026)
            "mule_brC75": [f"mule-brC75_{k}" for k in (80, 96, 112, 128, 144, 160, 176, 192)],
            # the CMA-ES settings found at 128 kb/s (refcodecs brB9r128), around 128 only
            "mule_brB9r128": [f"mule-brB9r128_{k}" for k in (112, 128, 144)],
            # the slopes' reallocation below 13 kHz (refcodecs brS<R>; 25/11/2026), each around its rate
            **{f"mule_brS{r}": [f"mule-brS{r}_{k}" for k in (r - 16, r, r + 16)] for r in (96, 128, 160)},
            # ... and with 13-20 kHz too, the whole reallocation (refcodecs brF<R>)
            **{f"mule_brF{r}": [f"mule-brF{r}_{k}" for k in (r - 16, r, r + 16)] for r in (96, 128, 160)},
            # the reallocation as a law of the rate (refcodecs brR<end>), the whole grid
            **{f"mule_brR{e}": [f"mule-brR{e}_{k}" for k in (80, 96, 112, 128, 144, 160, 176, 192)] for e in (128, 144)},
            # exhale's pitch veto and TNS cue on the --bitrate of 25/11 (refcodecs prPN, brR128 being that
            # production): --bitrate since 26/11/2026, the whole grid
            "mule_prPN": [f"mule-prPN_{k}" for k in (80, 96, 112, 128, 144, 160, 176, 192)]}


def probe_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                        "csv=p=0", path], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json_atomic(path, value):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".",
                                    suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, indent=1, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def track_meta():
    with open(TRACKS, encoding="utf-8") as f:
        return json.load(f)


def file_identity(path):
    """Path and content hash of one runtime file; an absent optional tool is explicit."""
    if not path:
        return None
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return {"path": path, "missing": True}
    if not os.path.isfile(path):
        raise RuntimeError(f"runtime path is not a regular file: {path}")
    return {"path": path, "sha256": file_sha256(path)}


def runtime_evidence():
    """External code and settings that can change rates or objective scores."""
    import importlib.metadata
    import importlib.util
    import metrics

    vis = os.environ.get("VISQOL", metrics._VISQOL_DEFAULT)
    model = os.environ.get("VISQOL_MODEL", metrics._VISQOL_MODEL_DEFAULT)
    peaq = os.environ.get("PEAQ", metrics._PEAQ_DEFAULT)
    evidence = {
        "environment": {k: os.environ.get(k) for k in
                        ("VISQOL", "VISQOL_MODEL", "PEAQ", "ZIMT", "MULE_BUILD", "CC", "CFLAGS")},
        "visqol": file_identity(vis), "visqol_model": file_identity(model),
        "peaq": file_identity(peaq), "peaq_real": file_identity(peaq + "-real" if peaq else None),
        "commands": {name: file_identity(shutil.which(name)) for name in
                     ("ffmpeg", "ffprobe", "opusenc", "opusdec", "oggenc", "oggdec", "aac-enc", "wine")},
        "qaac": file_identity(os.path.join(ROOT, "third_party", "qaac", "bin", "qaac64.exe")),
        "loudness": file_identity(os.environ.get("MULE_TRACK_LUFS", os.path.join(OUT, "loudness.json"))),
    }
    if vis and not os.path.exists(model):
        evidence["visqol_model_fallback_cwd"] = os.getcwd()
    plugins = os.path.join(os.path.dirname(os.path.dirname(peaq)), "lib", "gstreamer-1.0") if peaq else ""
    evidence["peaq_plugins"] = []
    if os.path.isdir(plugins):
        for dp, dns, fns in os.walk(plugins):
            dns.sort()
            for fn in sorted(fns):
                path = os.path.join(dp, fn)
                evidence["peaq_plugins"].append({"relative": os.path.relpath(path, plugins),
                                                 **file_identity(path)})
    evidence["pyohrli"] = {"disabled": os.environ.get("ZIMT", "1") == "0", "distributions": {}}
    for name in ("pyohrli", "zimtohrli"):
        try:
            evidence["pyohrli"]["distributions"][name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            evidence["pyohrli"]["distributions"][name] = None
    if not evidence["pyohrli"]["disabled"]:
        try:
            spec = importlib.util.find_spec("pyohrli")
            evidence["pyohrli"]["module"] = file_identity(spec.origin if spec else None)
        except ImportError as e:
            evidence["pyohrli"]["module_error"] = repr(e)
    return evidence


def campaign_fingerprint(runtime=None):
    """Identity of the exact excerpts, code and external tools behind results.csv."""
    digest = hashlib.sha256()
    with open(TRACKS, "rb") as f:
        raw = f.read()
        digest.update(raw)
    for track in json.loads(raw)["tracks"]:
        item = track["item"]
        if not item or os.path.basename(item) != item:
            raise RuntimeError(f"unsafe excerpt item ID in tracks.json: {item!r}")
        digest.update(item.encode())
        digest.update(file_sha256(os.path.join(SRC, item + ".wav")).encode())
    runtime = runtime_evidence() if runtime is None else runtime
    digest.update(json.dumps(runtime, sort_keys=True, ensure_ascii=False).encode())
    paths = [__file__, os.path.join(HERE, "campaign_report.py"), os.path.join(HERE, "metrics.py"),
             os.path.join(HERE, "refcodecs.py"), os.path.join(ROOT, "Makefile"),
             os.path.join(ROOT, "tools", "mule_dec.c"),
             os.path.join(ROOT, "py", "mule", "native.py"), os.path.join(ROOT, "py", "mule", "params.py"),
             os.path.join(ROOT, "py", "mule", "oggfile.py"), os.path.join(ROOT, "py", "mule", "replaygain.py")]
    paths += glob.glob(os.path.join(ROOT, "core", "*.[ch]"))
    for path in sorted(set(paths)):
        digest.update(os.path.relpath(path, ROOT).encode())
        digest.update(file_sha256(path).encode())
    return digest.hexdigest()


def verify_provenance():
    if not os.path.exists(PROVENANCE):
        raise RuntimeError("results.csv has no provenance; refusing to resume or report a legacy campaign")
    with open(PROVENANCE, encoding="utf-8") as f:
        expected = json.load(f).get("fingerprint")
    if expected != campaign_fingerprint():
        raise RuntimeError("corpus, code or measurement tools changed since results.csv was written; "
                           "start a new campaign")


def load_failures():
    if not os.path.exists(FAILURES):
        return {}
    with open(FAILURES, encoding="utf-8") as f:
        rows = json.load(f)
    return {(row["config"], row["item"]): row["error"] for row in rows}


def save_failures(failures):
    if failures:
        write_json_atomic(FAILURES, [{"config": cfg, "item": item, "error": error}
                                    for (cfg, item), error in sorted(failures.items())])
    elif os.path.exists(FAILURES):
        os.unlink(FAILURES)


@contextmanager
def results_lock():
    os.makedirs(OUT, exist_ok=True)
    with open(RESULTS_LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _prepare_locked(a):
    if os.path.exists(RESULTS):
        raise RuntimeError("results.csv already exists; move the old campaign away before preparing another corpus")
    if os.path.exists(PROVENANCE) or os.path.exists(FAILURES):
        raise RuntimeError("orphaned campaign provenance/failures; move the old campaign away before preparing")
    if os.path.exists(TRACKS):
        os.unlink(TRACKS)               # an interrupted preparation must not leave a usable old manifest
    lib = os.path.abspath(a.library)
    rng = random.Random(a.seed)
    pools = []                                  # per artist: its FLAC tracks, shuffled
    for art in sorted(d for d in os.listdir(lib) if os.path.isdir(os.path.join(lib, d))):
        tracks = sorted(os.path.join(dp, f) for dp, _dn, fs in os.walk(os.path.join(lib, art))
                        for f in fs if f.lower().endswith(".flac"))
        if tracks:
            rng.shuffle(tracks)
            pools.append(tracks)
    rng.shuffle(pools)
    os.makedirs(SRC, exist_ok=True)
    chosen = []
    while len(chosen) < a.n and any(pools):
        for pool in pools:                      # a round: the next track of each artist
            if len(chosen) >= a.n:
                break
            while pool:
                t = pool.pop(0)
                dur = probe_duration(t)
                if dur >= 40:
                    break
            else:
                continue
            item = f"c{len(chosen):03d}"
            start = max(0.0, dur / 2 - EXCERPT_S / 2)
            wav = os.path.join(SRC, item + ".wav")
            fd, temporary = tempfile.mkstemp(prefix="." + item + ".", suffix=".wav.tmp", dir=SRC)
            os.close(fd)
            try:
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t",
                                str(EXCERPT_S), "-i", t, "-ac", "2", "-ar", "44100", "-af",
                                "aresample=resampler=soxr:precision=28", "-c:a", "pcm_s16le", temporary],
                               check=True)
                os.replace(temporary, wav)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            chosen.append({"item": item, "path": os.path.relpath(t, lib),
                           "artist": os.path.relpath(t, lib).split(os.sep)[0],
                           "duration": round(dur, 1), "start": round(start, 3),
                           "excerpt_sha256": file_sha256(wav)})
            print(item, os.path.relpath(t, lib), flush=True)
    write_json_atomic(TRACKS, {"library": lib, "seed": a.seed, "excerpt_s": EXCERPT_S, "tracks": chosen})
    print(f"{len(chosen)} excerpts in {SRC}")


def prepare(a):
    with results_lock():
        _prepare_locked(a)


def items():
    return [t["item"] for t in track_meta()["tracks"]]


def all_configs(families=None):
    return [c for fam in (families or CONFIGS) for c in FAMILIES[fam]]


def _rate_job(args):
    sys.path.insert(0, HERE)
    import refcodecs
    cfg, item = args
    wav = os.path.join(SRC, item + ".wav")
    with tempfile.TemporaryDirectory() as work:
        _dec, _enc, kbps = refcodecs.run(cfg, wav, work)
    return cfg, item, kbps


def _calibrate_locked(a):
    its = items()[:a.items]
    jobs = [(c, i) for c in all_configs() for i in its]
    rates = {}
    with ProcessPoolExecutor(a.j) as ex:
        for cfg, _item, kbps in ex.map(_rate_job, jobs):
            rates.setdefault(cfg, []).append(kbps)
    for cfg in all_configs():
        print(f"{cfg:14s} {np.mean(rates[cfg]):6.1f} kb/s")


def calibrate(a):
    with results_lock():
        _calibrate_locked(a)


def _job(args):
    # athrg: the whole track's loudness (loudness.json: BS.1770 of each source track and excerpt)
    os.environ.setdefault("MULE_TRACK_LUFS", os.path.join(OUT, "loudness.json"))
    sys.path.insert(0, HERE)
    import metrics
    import refcodecs
    cfg, item = args
    wav = os.path.join(SRC, item + ".wav")
    t0 = time.time()
    with tempfile.TemporaryDirectory() as work:
        dec, _enc, kbps = refcodecs.run(cfg, wav, work)
        res = metrics.evaluate(wav, dec)
    return {"config": cfg, "item": item, "kbps": kbps, **res, "seconds": round(time.time() - t0, 1)}


FIELDS = ["config", "item", "kbps", "delay", "snr_db", "nmr_db", "nmr_max_db", "adf", "odg",
          "odg_adv", "mms2f", "zimt", "seconds"]


def completed_rows():
    """(needs a header, completed config/item keys), rejecting crash-truncated CSV rows."""
    new = not os.path.exists(RESULTS) or os.path.getsize(RESULTS) == 0
    if new:
        return True, set()
    required = ("config", "item", "kbps", "delay", "snr_db", "nmr_db", "nmr_max_db", "adf", "seconds")
    keys = []
    with open(RESULTS, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != FIELDS:
            raise RuntimeError("invalid results.csv header; refusing to resume")
        for line, row in enumerate(reader, 2):
            if (None in row or any(row.get(k) is None for k in FIELDS) or
                    any(not row.get(k) for k in required)):
                raise RuntimeError(f"truncated results.csv row at line {line}; refusing to resume")
            keys.append((row["config"], row["item"]))
    if len(keys) != len(set(keys)):
        raise RuntimeError("duplicate config/item rows in results.csv; refusing to resume")
    return False, set(keys)


def _run_locked(a):
    new = not os.path.exists(RESULTS) or os.path.getsize(RESULTS) == 0
    if new and not os.path.exists(PROVENANCE):
        if os.path.exists(FAILURES):
            raise RuntimeError("orphaned campaign failures; move the old campaign away before running")
        runtime = runtime_evidence()
        write_json_atomic(PROVENANCE, {"fingerprint": campaign_fingerprint(runtime), "runtime": runtime})
    else:
        verify_provenance()
    failures = load_failures()
    new, done = completed_rows()
    for key in done:
        failures.pop(key, None)       # a flushed success wins over an older, not-yet-saved failure
    # item by item (all configurations of an item together): a partial run already holds
    # complete items for the report
    jobs = [(c, i) for i in items() for c in all_configs(a.families) if (c, i) not in done]
    print(f"{len(jobs)} jobs to do ({len(done)} done)", flush=True)
    with open(RESULTS, "a", newline="", encoding="utf-8") as f, ProcessPoolExecutor(a.j) as ex:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        futs = {ex.submit(_job, j): j for j in jobs}
        n, t0 = 0, time.time()
        for fut in as_completed(futs):
            try:
                row = fut.result()
            except Exception as e:                  # noqa: BLE001 (recorded, the run goes on)
                cfg, item = futs[fut]
                failures[(cfg, item)] = repr(e)
                print(f"FAILED {(cfg, item)}: {e!r}", flush=True)
                continue
            failures.pop((row["config"], row["item"]), None)
            w.writerow(row)
            f.flush()
            n += 1
            if n % 50 == 0:
                el = time.time() - t0
                print(f"progress {n}/{len(jobs)} ({el / 3600:.2f} h, "
                      f"{el / n * (len(jobs) - n) / 3600:.2f} h left)", flush=True)
    save_failures(failures)
    if failures:
        raise RuntimeError(f"{len(failures)} jobs failed; see {FAILURES}; no complete report is allowed")
    print("run complete", flush=True)


def run(a):
    with results_lock():
        _run_locked(a)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("prepare")
    p.add_argument("library")
    p.add_argument("--n", type=int, default=300)
    p.add_argument("--seed", type=int, default=2026)
    p = sp.add_parser("calibrate")
    p.add_argument("--items", type=int, default=40)
    p.add_argument("-j", type=int, default=10)
    p = sp.add_parser("run")
    p.add_argument("-j", type=int, default=10)
    p.add_argument("--families", nargs="+", choices=list(FAMILIES))
    p = sp.add_parser("report")
    p.add_argument("--families", nargs="+", choices=list(FAMILIES), help="(default: " + " ".join(CONFIGS)
                   + "); other than that, written to report_<families>.md and matched_<...>.csv")
    a = ap.parse_args()
    if a.cmd == "report":
        with results_lock():
            verify_provenance()
            failures = load_failures()
            if failures:
                raise RuntimeError(f"{len(failures)} recorded job failures; resolve them before reporting")
            sys.path.insert(0, HERE)
            import campaign_report
            fams = a.families or list(CONFIGS)
            tag = "" if fams == list(CONFIGS) else "_" + "-".join(fams)
            campaign_report.main(RESULTS, TRACKS, {f: FAMILIES[f] for f in fams}, RATES, tag, EXCLUDE)
    else:
        {"prepare": prepare, "calibrate": calibrate, "run": run}[a.cmd](a)
