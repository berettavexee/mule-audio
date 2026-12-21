"""Local SQAM screen for encoder-only stereo window optimization.

Compares production, fixed single-pass (rc_k=0 and fixed Opus allocation), and the exact
stereo window search at the fixed measured payload-rate target. Outputs go only to a NEW
directory. SQAM audio and derivatives remain local R&D; no ABX or redistribution is implied.
Only rows with rate_matched=True are controlled actual-payload-rate comparisons; all other rows
are descriptive and must not be used for rate-quality conclusions.
"""
import argparse
import csv
import dataclasses
from datetime import datetime, timezone
import json
import math
import multiprocessing
import os
from pathlib import Path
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
from mule import stereo  # noqa: E402
import refcodecs  # noqa: E402
from twopass_eval import (FIELDS as BASE_FIELDS, encode_file, measure, sha256, validate_items,  # noqa: E402
                          write_json)

FIELDS = BASE_FIELDS + ["stereo_rounds_started", "stereo_iterations_completed",
                        "stereo_converged", "stereo_analysis_calls", "stereo_stop_reason",
                        "stereo_mode_counts"]
DEFAULT_ITEMS = ("sqam24", "sqam49", "sqam50", "sqam57", "sqam59", "sqam65", "sqam69", "sqam70")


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
        rows.append(measure(source, decoded, "fixed", item, nominal, fixed_kbps, fixed_kbps, started))

        started = time.time()
        decoded, audio_bytes = encode_file(x, base, work)
        production_kbps = audio_bytes * 8 / (len(x) / 44100) / 1000
        rows.append(measure(source, decoded, "production", item, nominal, fixed_kbps,
                            production_kbps, started))

        started = time.time()
        policy = stereo.StereoConfig(
            target_kbps=fixed_kbps, opa_kbps=nominal if base.opa_mode else None,
            range_db=config.range_db, step_db=config.step_db,
            transition_weight=config.transition_weight,
            mode_transition_weight=config.mode_transition_weight,
            channel_weight=config.channel_weight, rounds=config.rounds,
            max_evaluations=config.max_evaluations, probe_windows=config.probe_windows,
            window=config.window)
        data, audio_bytes, report = stereo.optimize(x, base, config=policy)
        encoded = work / "encoded.mule"
        decoded = work / "decoded.wav"
        encoded.write_bytes(data)
        subprocess.run([str(ROOT / "build" / "mule-dec"), str(encoded), str(decoded)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        write_json(output / "reports" / f"{item}_{nominal:g}.json", report)
        stereo_kbps = audio_bytes * 8 / (len(x) / 44100) / 1000
        row = measure(source, decoded, "stereo", item, nominal, fixed_kbps, stereo_kbps, started)
        row.update(stereo_rounds_started=report["rounds_started"],
                   stereo_iterations_completed=report["iterations_completed"],
                   stereo_converged=report["converged"],
                   stereo_analysis_calls=report["analysis_calls"],
                   stereo_stop_reason=report["stop_reason"],
                   stereo_mode_counts=json.dumps(report["selected_mode_counts"], sort_keys=True))
        rows.append(row)
    return rows


def safe_job(args):
    try:
        return job(args)
    except Exception as exc:
        item, nominal, _output, _config = args
        row = {key: "" for key in FIELDS}
        row.update(config="job", item=item, nominal_kbps=nominal, status="error",
                   error=f"{type(exc).__name__}: {exc}")
        return [row]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new output directory")
    parser.add_argument("--items", nargs="+", default=list(DEFAULT_ITEMS))
    parser.add_argument("--rates", nargs="+", type=float, default=[128.0])
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--range-db", type=float, default=2.0)
    parser.add_argument("--step-db", type=float, default=1.0)
    parser.add_argument("--transition-weight", type=float, default=0.05)
    parser.add_argument("--mode-transition-weight", type=float, default=0.05)
    parser.add_argument("--channel-weight", type=float, default=0.5)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--max-evaluations", type=int, default=48)
    parser.add_argument("--probe-windows", type=int, default=2)
    parser.add_argument("--window", type=int, default=4)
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
    sources = ["core/enc.c", "core/enc_int.h", "core/enc_tcq.c", "core/mule_enc.h",
               "py/mule/native.py", "py/mule/params.py", "py/mule/stereo.py",
               "py/mule/twopass.py", "py/mule/pathsearch.py", "tools/mule_enc.py",
               "eval/stereo_eval.py", "eval/twopass_eval.py", "eval/metrics.py", "eval/refcodecs.py"]
    environment = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope": "local SQAM R&D; encoder-only stereo windows; descriptive only; no ABX",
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
    print(f"Stereo screen: {len(jobs)} items x 3 variants", flush=True)
    with open(args.output / "raw.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        with ProcessPoolExecutor(args.jobs) as pool:
            futures = {pool.submit(safe_job, job): job for job in jobs}
            for future in as_completed(futures):
                for row in future.result():
                    writer.writerow(row)
                    f.flush()
                    print(row["config"], row["item"], row["nominal_kbps"], row["kbps"],
                          row["odg"], row["visqol"], row["zimt"], row["status"], flush=True)
    print(f"Wrote {args.output / 'raw.csv'}", flush=True)


if __name__ == "__main__":
    multiprocessing.set_start_method("fork")
    main()
