#!/usr/bin/env python3
"""Local SQAM screen for the experimental two-pass worst-case encoder.

For each item and nominal rate, this compares:
  production : mule-prPN_<rate>, the current --bitrate settings;
  fixed      : the same settings with rc_k=0 and fixed Opus allocation;
  two_pass   : the offline DP, targeting fixed's measured payload rate with identical other settings.

All outputs go to a NEW directory. Existing campaigns are never resumed or modified. SQAM audio
and decoded files remain local R&D only. `rate_matched` marks comparisons within 2% actual
payload-rate tolerance; mismatched rows are descriptive and must not be used for controlled
rate-quality conclusions. This is an excerpt-local debugging screen, not held-out evidence, a
listening test, or a generalization claim.
"""
import argparse
import csv
import dataclasses
from datetime import datetime, timezone
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))
sys.path.insert(0, str(ROOT / "eval"))
os.environ["MULE_BUILD"] = "build"
os.environ["BUILD"] = "build"
from mule import native, params as mule_params, twopass  # noqa: E402
import metrics  # noqa: E402
import refcodecs  # noqa: E402

FIELDS = ["config", "item", "nominal_kbps", "fixed_kbps", "kbps", "rate_error_percent",
          "rate_matched", "delay", "snr_db", "nmr_db", "nmr_max_db", "adf", "odg", "odg_adv", "mms2f",
          "visqol", "zimt", "path_iterations_completed", "path_rounds_started",
          "path_converged", "path_analysis_calls", "path_stop_reason", "seconds", "status", "error"]
DEFAULT_ITEMS = ("sqam05", "sqam27", "sqam33", "sqam49", "sqam59", "sqam60", "sqam63", "sqam69")
ACTUAL_RATE_TOLERANCE = 0.02
ITEM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_items(items):
    """Item IDs are path components in both the SQAM input and report output trees."""
    for item in items:
        if not isinstance(item, str) or not ITEM_ID.fullmatch(item):
            raise ValueError(f"unsafe item id: {item!r}")
    return list(items)


def actual_rate_matched(kbps, fixed_kbps, tolerance=ACTUAL_RATE_TOLERANCE):
    """Whether a quality comparison is restricted to the actual-payload-rate tolerance."""
    return bool(fixed_kbps > 0 and abs(kbps / fixed_kbps - 1) <= tolerance)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def encode_file(x, params, work, qoffset=None):
    data, audio_bytes = native.c_encode(x, params, qoffset=qoffset)
    encoded = work / "encoded.mule"
    decoded = work / "decoded.wav"
    encoded.write_bytes(data)
    subprocess.run([str(ROOT / "build" / "mule-dec"), str(encoded), str(decoded)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return decoded, audio_bytes


def measure(source, decoded, config, item, nominal, fixed_kbps, kbps, started):
    result = metrics.evaluate(str(source), str(decoded))
    row = {key: "" for key in FIELDS}
    row.update(config=config, item=item, nominal_kbps=nominal, fixed_kbps=fixed_kbps,
               kbps=kbps, rate_error_percent=100 * (kbps / fixed_kbps - 1),
               rate_matched=actual_rate_matched(kbps, fixed_kbps), **result)
    row["seconds"] = round(time.time() - started, 3)
    row["status"] = "ok"
    return row


def job(args):
    item, nominal, output, config = args
    validate_items([item])
    source = ROOT / "data" / "sqam" / "excerpts" / f"{item}.flac"
    x, fs = sf.read(source, dtype="float64", always_2d=True)
    if fs != 44100:
        raise RuntimeError(f"Unexpected sample rate for {source}: {fs}")
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    base = refcodecs.get(f"mule-prPN_{nominal:g}").params
    fixed = dataclasses.replace(base, rc_k=0.0,
                                opa_kbps=nominal if base.opa_mode else base.opa_kbps)
    rows = []
    with tempfile.TemporaryDirectory(dir=output / "work") as temporary:
        work = Path(temporary)
        started = time.time()
        decoded, audio_bytes = encode_file(x, fixed, work)
        fixed_kbps = audio_bytes * 8 / (len(x) / 44100) / 1000
        row = measure(source, decoded, "fixed", item, nominal, fixed_kbps, fixed_kbps, started)
        rows.append(row)

        started = time.time()
        decoded, audio_bytes = encode_file(x, base, work)
        production_kbps = audio_bytes * 8 / (len(x) / 44100) / 1000
        row = measure(source, decoded, "production", item, nominal, fixed_kbps,
                      production_kbps, started)
        rows.append(row)

        started = time.time()
        policy = twopass.TwoPassConfig(
            target_kbps=fixed_kbps, opa_kbps=nominal if base.opa_mode else None,
            range_db=config.range_db, step_db=config.step_db, margin_db=config.margin_db,
            mean_weight=config.mean_weight, worst_weight=config.worst_weight,
            transition_weight=config.transition_weight,
            lambda_iterations=config.lambda_iterations,
            path_iterations=config.path_iterations,
            path_max_evaluations=config.path_max_evaluations,
            path_probe_frames=config.path_probe_frames)
        data, audio_bytes, report = twopass.encode(x, base, config=policy)
        encoded = work / "encoded.mule"
        decoded = work / "decoded.wav"
        encoded.write_bytes(data)
        subprocess.run([str(ROOT / "build" / "mule-dec"), str(encoded), str(decoded)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        report_path = output / "reports" / f"{item}_{nominal:g}.json"
        write_json(report_path, report)
        two_pass_kbps = audio_bytes * 8 / (len(x) / 44100) / 1000
        row = measure(source, decoded, "two_pass", item, nominal, fixed_kbps,
                      two_pass_kbps, started)
        row.update(path_iterations_completed=report["path_iterations_completed"],
                   path_rounds_started=report["path_rounds_started"],
                   path_converged=report["path_converged"],
                   path_analysis_calls=report["path_analysis_calls"],
                   path_stop_reason=report["path_stop_reason"])
        rows.append(row)
    return rows


def safe_job(args):
    try:
        return job(args)
    except Exception as exc:  # keep the other items running and make failures visible in CSV
        item, nominal, _output, _config = args
        row = {key: "" for key in FIELDS}
        row.update(config="job", item=item, nominal_kbps=nominal, status="error",
                   error=f"{type(exc).__name__}: {exc}")
        return [row]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new output directory")
    parser.add_argument("--items", nargs="+", default=list(DEFAULT_ITEMS))
    parser.add_argument("--rates", nargs="+", type=float, default=[160.0])
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--range-db", type=float, default=2.0)
    parser.add_argument("--step-db", type=float, default=1.0)
    parser.add_argument("--margin-db", type=float, default=0.0)
    parser.add_argument("--mean-weight", type=float, default=0.1)
    parser.add_argument("--worst-weight", type=float, default=1.0)
    parser.add_argument("--transition-weight", type=float, default=0.05)
    parser.add_argument("--lambda-iterations", type=int, default=16)
    parser.add_argument("--path-iterations", type=int, default=0)
    parser.add_argument("--path-max-evaluations", type=int, default=24)
    parser.add_argument("--path-probe-frames", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if any(not math.isfinite(rate) or rate <= 0 for rate in args.rates):
        parser.error("--rates must be positive and finite")
    try:
        args.items = validate_items(args.items)
    except ValueError as e:
        parser.error(str(e))
    if args.output.exists():
        parser.error(f"refusing to overwrite existing output: {args.output}")
    (args.output / "reports").mkdir(parents=True)
    (args.output / "work").mkdir()

    config = vars(args).copy()
    config["output"] = str(config["output"])
    sources = ["core/enc.c", "core/enc_tcq.c", "core/mule_enc.h", "py/mule/native.py",
               "py/mule/params.py", "py/mule/twopass.py", "py/mule/pathsearch.py",
               "tools/mule_enc.py", "eval/twopass_eval.py",
               "eval/metrics.py", "eval/refcodecs.py"]
    environment = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope": "local SQAM R&D; excerpt-local two-pass; descriptive only; no ABX",
        "branch": subprocess.check_output(["git", "-C", str(ROOT), "branch", "--show-current"],
                                          text=True).strip(),
        "commit": subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                          text=True).strip(),
        "config": config,
        "source_sha256": {name: sha256(ROOT / name) for name in sources},
        "libmule_sha256": sha256(ROOT / "build" / "libmule.so"),
        "mule_decoder_sha256": sha256(ROOT / "build" / "mule-dec"),
        "sqam_manifest_sha256": sha256(ROOT / "data" / "sqam" / "manifest.json"),
        "metric_install_sha256": sha256(ROOT / "third_party" / "metrics-install.json"),
    }
    write_json(args.output / "environment.json", environment)
    write_json(args.output / "raw.csv.provenance.json", {
        "environment_sha256": sha256(args.output / "environment.json"),
        "sqam_manifest_sha256": environment["sqam_manifest_sha256"],
    })

    jobs = [(item, rate, args.output, args) for rate in args.rates for item in args.items]
    print(f"Two-pass screen: {len(jobs)} items x 3 variants", flush=True)
    with open(args.output / "raw.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        with ProcessPoolExecutor(args.jobs) as pool:
            futures = {pool.submit(safe_job, job): job for job in jobs}
            for future in as_completed(futures):
                rows = future.result()
                for row in rows:
                    writer.writerow(row)
                    f.flush()
                    print(row["config"], row["item"], row["nominal_kbps"], row["kbps"],
                          row["odg"], row["visqol"], row["zimt"], row["status"], flush=True)
    print(f"Wrote {args.output / 'raw.csv'}", flush=True)


if __name__ == "__main__":
    multiprocessing.set_start_method("fork")
    main()
