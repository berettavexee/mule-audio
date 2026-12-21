#!/usr/bin/env python3
"""Reproducible objective MULE/Opus campaign for the public pilot corpus.

The dev split is used for the logistics preflight. The test split is opened only after the
code, corpus, configurations, resolved MULE parameters and tool versions have been frozen in
results/environment.json. The train split is never encoded by this campaign.

Run from the repository root:
  .venv/bin/python corpus-public/run_campaign.py all -j 4
  .venv/bin/python corpus-public/run_campaign.py report

Results stay local. No listening test is implied by these objective measurements.
"""
import argparse
import csv
import dataclasses
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone

import numpy as np

CORPUS = Path(__file__).resolve().parent
ROOT = CORPUS.parent
sys.path.insert(0, str(CORPUS))
import prepare as corpus_prepare  # noqa: E402

RESULTS = CORPUS / "results"
AUDIO = CORPUS / "build" / "audio"
PREFLIGHT = RESULTS / "preflight.csv"
RAW = RESULTS / "raw.csv"
ENVIRONMENT = RESULTS / "environment.json"
CONFIG = RESULTS / "campaign-config.json"
PARAMS = RESULTS / "mule-params.json"
REPORT = RESULTS / "report.md"
MATCHED = RESULTS / "matched.csv"
RATES = (96.0, 128.0, 160.0)
CONFIGS = {
    # Wider than the private-library grid after the public dev preflight: the extra endpoints
    # avoid extrapolating the 96/160 kb/s targets on items with different rate distributions.
    "mule": [f"mule_{q:g}" for q in (0, -1, -2.5, -4, -6, -7.5, -9, -11, -13)],
    "opus": [f"opusnd_{k}" for k in (72, 80, 88, 96, 128, 160, 176)],
}
FIELDS = ["config", "item", "kbps", "delay", "snr_db", "nmr_db", "nmr_max_db", "adf",
          "odg", "odg_adv", "mms2f", "zimt", "seconds", "status", "error"]
METRICS = {
    "snr_db": ("SNR (dB)", 1),
    "nmr_db": ("NMR (dB)", -1),
    "nmr_max_db": ("NMR max (dB)", -1),
    "adf": ("ADF", -1),
    "odg": ("PEAQ basic ODG", 1),
    "odg_adv": ("PEAQ advanced ODG", 1),
    "mms2f": ("2f-model", 1),
    "zimt": ("Zimtohrli distance", -1),
}
BOOT = 10000
SEED = 2026
SPLITS = {
    "train": ("pilot-001", "pilot-006", "pilot-010"),
    "dev": ("pilot-003", "pilot-007", "pilot-009"),
    "test": ("pilot-002", "pilot-004", "pilot-005", "pilot-008", "pilot-011", "pilot-012"),
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate_split_membership(manifest, built):
    """Pin the pre-declared membership so a manifest edit cannot silently move an item."""
    items = manifest["items"]
    ids = [item["id"] for item in items]
    expected_ids = {item for split in SPLITS.values() for item in split}
    if len(ids) != len(set(ids)) or set(ids) != expected_ids:
        raise RuntimeError("Manifest item IDs differ from the frozen public pilot membership")
    artists = {}
    for split, expected in SPLITS.items():
        members = [item for item in items if item["split"] == split]
        if {item["id"] for item in members} != set(expected):
            raise RuntimeError(f"Split {split} differs from the pre-declared membership")
        artists[split] = {item["artist"].casefold() for item in members}
    for i, left in enumerate(SPLITS):
        for right in list(SPLITS)[i + 1:]:
            if artists[left] & artists[right]:
                raise RuntimeError(f"Artists are not disjoint between {left} and {right}")
    listening = {item["id"] for item in items if item["listening"]}
    if listening != set(SPLITS["test"]):
        raise RuntimeError("The listening subset differs from the six pre-declared test items")
    if [item["id"] for item in built["items"]] != ids:
        raise RuntimeError("Build manifest item order/membership differs from MANIFEST.json")
    metadata = {item["id"]: item for item in items}
    for item in built["items"]:
        source = metadata[item["id"]]
        if item["split"] != source["split"] or item["artist"] != source["artist"]:
            raise RuntimeError(f"Build metadata mismatch for {item['id']}")


def configure_tools():
    """Use the local, unprivileged opus-tools extraction; no system installation is needed."""
    if os.environ.get("MULE_BUILD", "build") != "build" or os.environ.get("BUILD", "build") != "build":
        raise RuntimeError("The campaign requires MULE_BUILD=build and BUILD=build for unambiguous binaries")
    os.environ["MULE_BUILD"] = "build"
    os.environ["BUILD"] = "build"
    root = ROOT / "third_party" / "opus-tools" / "root"
    binary = root / "usr" / "bin"
    lib = root / "usr" / "lib" / "x86_64-linux-gnu"
    if not (binary / "opusenc").is_file() or not (binary / "opusdec").is_file():
        raise RuntimeError("Local opus-tools are missing; see results/README.md for setup.")
    os.environ["PATH"] = str(binary) + os.pathsep + os.environ.get("PATH", "")
    os.environ["LD_LIBRARY_PATH"] = str(lib) + os.pathsep + os.environ.get("LD_LIBRARY_PATH", "")
    sys.path.insert(0, str(ROOT / "py"))
    sys.path.insert(0, str(ROOT / "eval"))


def verify_corpus():
    manifest_path = CORPUS / "MANIFEST.json"
    build_path = CORPUS / "BUILD-MANIFEST.json"
    manifest = load_json(manifest_path)
    built = load_json(build_path)
    try:
        corpus_prepare.verify(manifest_path, build_path, CORPUS / "build", with_audio=True)
    except (corpus_prepare.CorpusError, OSError, ValueError) as e:
        raise RuntimeError(f"Corpus verification failed: {e}") from e
    validate_split_membership(manifest, built)
    policy = manifest["source_policy"]
    if not policy["require_lossless"]:
        raise RuntimeError("The campaign requires the lossless source policy")
    for item in manifest["items"]:
        if not item["source_codec_lossless"] or item["source_codec"] not in policy["allowed_codecs"]:
            raise RuntimeError(f"Forbidden source for {item['id']}")
    return manifest, built


def write_frozen_assets(manifest):
    config = {
        "schema_version": 1,
        "corpus": manifest["corpus"],
        "corpus_version": manifest["version"],
        "rates_kbps": RATES,
        "configs": CONFIGS,
        "preflight_split": "dev",
        "evaluation_split": "test",
        "unused_split": "train",
        "split_membership": SPLITS,
        "rate_definition": "audio payload only; Ogg framing and header packets excluded",
        "rate_matching": "one interpolation weight per codec and split; equal split-mean rate, "
                         "with per-item rates and metrics interpolated using that same weight",
        "opus": "opusenc --music --vbr; opusdec --rate 44100 --no-dither",
        "bootstrap_repetitions": BOOT,
        "bootstrap_seed": SEED,
    }
    write_json(CONFIG, config)
    configure_tools()
    import refcodecs
    params = {c: dataclasses.asdict(refcodecs.get(c).params) for c in CONFIGS["mule"]}
    write_json(PARAMS, params)


def command_output(cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def source_status():
    return command_output(["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all",
                           "--", "Makefile", "core", "py", "tools", "spec", "bench",
                           "eval/refcodecs.py", "eval/metrics.py"])


def build_mule():
    configure_tools()
    subprocess.run(["make", "-s", "-C", str(ROOT), "BUILD=build", "all"], check=True)


def require_mule_current():
    result = subprocess.run(["make", "-q", "-C", str(ROOT), "BUILD=build",
                             "build/libmule.so", "build/mule-dec"], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("MULE binaries are stale or make failed; rebuild before freezing: " +
                           result.stderr.strip())


def opus_evidence():
    """Hashes of both executables and every shared library reported by ldd."""
    configure_tools()
    evidence = {"executables": {}, "libraries": {}}
    for name in ("opusenc", "opusdec"):
        executable = shutil.which(name)
        if not executable:
            raise RuntimeError(f"Missing {name}")
        executable = str(Path(executable).resolve())
        evidence["executables"][name] = {"path": executable, "sha256": sha256(executable)}
        evidence[name + "_version"] = command_output([executable, "--version"]).splitlines()[0]
        for line in command_output(["ldd", executable]).splitlines():
            match = re.search(r"=>\s+(/\S+)", line) or re.search(r"^\s*(/\S+)", line)
            if match:
                library = str(Path(match.group(1)).resolve())
                evidence["libraries"][library] = sha256(library)
    return evidence


def file_evidence(path):
    path = os.path.abspath(os.path.expanduser(path)) if path else None
    available = bool(path and os.path.isfile(path))
    return {"configured_path": path, "available": available,
            "sha256": sha256(path) if available else None}


def runtime_evidence():
    """Everything that can change metrics without changing eval/metrics.py itself."""
    import importlib.metadata
    import scipy
    import soundfile
    import soxr
    import imageio_ffmpeg
    import metrics

    peaq = os.environ.get("PEAQ", metrics._PEAQ_DEFAULT)
    visqol = os.environ.get("VISQOL", metrics._VISQOL_DEFAULT)
    visqol_model = os.environ.get("VISQOL_MODEL", metrics._VISQOL_MODEL_DEFAULT)
    try:
        import pyohrli
        zimt_module = file_evidence(pyohrli.__file__)
        zimt_version = importlib.metadata.version("pyohrli")
    except ImportError:
        zimt_module = {"configured_path": None, "available": False, "sha256": None}
        zimt_version = None
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    return {
        "metric_versions": {
            "eval/metrics.py_sha256": sha256(ROOT / "eval" / "metrics.py"),
            "eval/refcodecs.py_sha256": sha256(ROOT / "eval" / "refcodecs.py"),
            "eval/campaign_report.py_sha256": sha256(ROOT / "eval" / "campaign_report.py"),
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "soundfile": soundfile.__version__,
            "soxr_python": soxr.__version__,
            "PEAQ": file_evidence(peaq),
            "ViSQOL": {"binary": file_evidence(visqol), "model": file_evidence(visqol_model)},
            "Zimtohrli": {"enabled": os.environ.get("ZIMT", "1") != "0",
                          "version": zimt_version, "module": zimt_module},
            "environment": {key: os.environ.get(key) for key in
                            ("PEAQ", "VISQOL", "VISQOL_MODEL", "ZIMT", "GST_PLUGIN_PATH")},
        },
        "ffmpeg_version": command_output([ffmpeg, "-hide_banner", "-version"]).splitlines()[0],
        "soxr_version": soxr.__version__,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
    }


def provenance_path(output):
    return Path(str(output) + ".provenance.json")


def build_environment(manifest, frozen):
    configure_tools()
    require_mule_current()
    from mule import native

    head = command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"])
    status = source_status()
    if status:
        raise RuntimeError("MULE/evaluation sources are not clean at HEAD:\n" + status)
    opus = opus_evidence()
    runtime = runtime_evidence()
    env = {
        "schema_version": 1,
        "corpus_version": manifest["version"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mule_commit": head,
        "mule_source_clean_at_head": True,
        "Makefile_sha256": sha256(ROOT / "Makefile"),
        "libmule_sha256": sha256(native.LIB),
        "mule_decoder_sha256": sha256(ROOT / "build" / "mule-dec"),
        "mule_params_json_sha256": sha256(PARAMS),
        "campaign_config_sha256": sha256(CONFIG),
        "campaign_runner_sha256": sha256(Path(__file__).resolve()),
        "manifest_sha256": sha256(CORPUS / "MANIFEST.json"),
        "build_manifest_sha256": sha256(CORPUS / "BUILD-MANIFEST.json"),
        "opus_version": opus["opusenc_version"],
        "opusdec_version": opus["opusdec_version"],
        "opus_evidence": opus,
        "reference_codecs": ["MULE", "Opus"],
        **runtime,
        "frozen_before_test": frozen,
        "notes": "Preflight uses dev only; train is untouched. Test is opened only when this file "
                 "has frozen_before_test=true. Apple AAC is not run. Internal SNR/NMR are objective "
                 "regression metrics, not listening results; NMR is not a validated quality score.",
    }
    if frozen:
        env["frozen_at"] = datetime.now(timezone.utc).isoformat()
        env["preflight_sha256"] = sha256(PREFLIGHT)
        env["preflight_provenance_sha256"] = sha256(provenance_path(PREFLIGHT))
    return env


def dev_provenance(manifest):
    """Stable dev evidence, deliberately without the later frozen-environment hash."""
    provenance = build_environment(manifest, frozen=False)
    provenance.pop("created_at")
    provenance.pop("frozen_before_test")
    return provenance


def campaign_provenance(manifest):
    """A frozen environment itself is pinned for test rows."""
    provenance = dev_provenance(manifest)
    if ENVIRONMENT.exists() and load_json(ENVIRONMENT).get("frozen_before_test"):
        provenance["frozen_environment_sha256"] = sha256(ENVIRONMENT)
    return provenance


def verify_preflight_provenance(manifest):
    if load_json(provenance_path(PREFLIGHT)) != dev_provenance(manifest):
        raise RuntimeError("Dev preflight provenance changed; rerun dev with the final assets before freezing")


def verify_frozen_environment():
    env = load_json(ENVIRONMENT)
    if not env["frozen_before_test"]:
        raise RuntimeError("Refusing to open test: environment.json is not frozen")
    configure_tools()
    require_mule_current()
    expected = {
        "Makefile_sha256": ROOT / "Makefile",
        "mule_params_json_sha256": PARAMS,
        "campaign_config_sha256": CONFIG,
        "campaign_runner_sha256": Path(__file__).resolve(),
        "manifest_sha256": CORPUS / "MANIFEST.json",
        "build_manifest_sha256": CORPUS / "BUILD-MANIFEST.json",
        "preflight_sha256": PREFLIGHT,
        "preflight_provenance_sha256": provenance_path(PREFLIGHT),
        "libmule_sha256": ROOT / "build" / "libmule.so",
        "mule_decoder_sha256": ROOT / "build" / "mule-dec",
    }
    for key, path in expected.items():
        if env.get(key) != sha256(path):
            raise RuntimeError(f"Frozen asset changed: {key}")
    if env["mule_commit"] != command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"]):
        raise RuntimeError("HEAD changed after the freeze")
    status = source_status()
    if status:
        raise RuntimeError("MULE/evaluation sources changed after the freeze:\n" + status)
    if env["opus_evidence"] != opus_evidence():
        raise RuntimeError("Opus executables, libraries or versions changed after the freeze")
    runtime = runtime_evidence()
    for key, current in runtime.items():
        if env.get(key) != current:
            raise RuntimeError(f"Frozen metric runtime changed: {key}")
    manifest = load_json(CORPUS / "MANIFEST.json")
    verify_preflight_provenance(manifest)
    if RAW.exists():
        if load_json(provenance_path(RAW)) != campaign_provenance(manifest):
            raise RuntimeError("raw.csv provenance does not match the frozen campaign")
    return env


def job(args):
    cfg, item, path = args
    configure_tools()
    import metrics
    import refcodecs
    start = time.time()
    row = {key: "" for key in FIELDS}
    row.update(config=cfg, item=item)
    try:
        with tempfile.TemporaryDirectory() as work:
            decoded, _encoded, kbps = refcodecs.run(cfg, str(path), work)
            row["kbps"] = kbps               # retain the rate even if a metric later fails
            result = metrics.evaluate(str(path), decoded)
        row.update(result)
        row["status"] = "ok"
    except Exception as exc:  # keep failed item/configuration pairs in the raw evidence
        row["status"] = "error"
        row["error"] = f"{type(exc).__name__}: {exc}"
    row["seconds"] = round(time.time() - start, 3)
    return row


def read_rows(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != FIELDS:
            raise RuntimeError(f"Unexpected columns in {path}: {reader.fieldnames}")
        return list(reader)


def write_rows(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def run_jobs(manifest, items, output, workers):
    provenance = campaign_provenance(manifest)
    sidecar = provenance_path(output)
    new = not output.exists()
    if new:
        if sidecar.exists():
            raise RuntimeError(f"Orphaned provenance sidecar: {sidecar}")
        write_json(sidecar, provenance)
        rows = []
    else:
        if not sidecar.exists():
            raise RuntimeError(f"Missing provenance for {output}; refusing to reuse stale measurements")
        if load_json(sidecar) != provenance:
            raise RuntimeError(f"Provenance changed for {output}; move it to history before rerunning")
        rows = read_rows(output)
    if any(row["status"] not in ("ok", "error", "superseded") for row in rows):
        raise RuntimeError(f"Unknown row status in {output}")
    retries = [row for row in rows if row["status"] == "error"]
    if retries:
        for row in retries:
            row["status"] = "superseded"
            row["error"] += " | retry requested"
        write_rows(output, rows)           # preserve the failed attempt as audit evidence
    done = {(r["config"], r["item"]) for r in rows if r["status"] == "ok"}
    jobs = [(cfg, item["id"], AUDIO / f"{item['id']}.flac")
            for item in items for cfg in sum(CONFIGS.values(), [])
            if (cfg, item["id"]) not in done]
    print(f"{output.name}: {len(jobs)} jobs to do, {len(done)} successful rows, "
          f"{len(retries)} retries", flush=True)
    with open(output, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            writer.writeheader()
            f.flush()
        if jobs:
            with ProcessPoolExecutor(workers) as pool:
                futures = {pool.submit(job, j): j for j in jobs}
                for n, future in enumerate(as_completed(futures), 1):
                    row = future.result()
                    writer.writerow(row)
                    f.flush()
                    if row["status"] == "error":
                        print(f"FAILED {row['config']} {row['item']}: {row['error']}", flush=True)
                    if n % 10 == 0 or n == len(jobs):
                        print(f"progress {n}/{len(jobs)}", flush=True)
    return read_rows(output)


def require_complete(rows, items, label):
    expected = {(cfg, item["id"]) for item in items for cfg in sum(CONFIGS.values(), [])}
    active = [row for row in rows if row["status"] != "superseded"]
    keys = [(row["config"], row["item"]) for row in active]
    missing = expected - set(keys)
    unexpected = set(keys) - expected
    duplicates = len(keys) - len(set(keys))
    failures = [row for row in active if row["status"] != "ok"]
    if missing or unexpected or duplicates or failures:
        raise RuntimeError(f"{label} is incomplete: {len(missing)} missing, {len(unexpected)} unexpected, "
                           f"{duplicates} duplicate, {len(failures)} failed rows; no inference allowed")


def numeric_results(rows):
    out = {}
    for row in rows:
        if row["status"] != "ok":
            continue
        values = {}
        for key in ["kbps", *METRICS]:
            try:
                value = float(row.get(key, ""))
            except (ValueError, TypeError):
                continue
            if not math.isfinite(value):
                raise RuntimeError(f"Non-finite measurement: {row['config']}/{row['item']}/{key}")
            values[key] = value
        values_by_item = out.setdefault(row["config"], {})
        if row["item"] in values_by_item:
            raise RuntimeError(f"Duplicate active measurement: {row['config']}/{row['item']}")
        values_by_item[row["item"]] = values
    return out


def bracket(points, rate):
    """Return (lower configuration, upper configuration, weight), or None."""
    points = sorted(points)
    for (r0, c0), (r1, c1) in zip(points, points[1:]):
        if r0 <= rate <= r1:
            if r1 == r0:
                return c0, c1, 0.0
            return c0, c1, (rate - r0) / (r1 - r0)
    return None


def matched(res, configs, rate, items):
    points = []
    for cfg in configs:
        if all(cfg in res and item in res[cfg] and "kbps" in res[cfg][item] for item in items):
            points.append((float(np.mean([res[cfg][item]["kbps"] for item in items])), cfg))
    how = bracket(points, rate)
    if how is None:
        return None, None
    c0, c1, weight = how
    values = {}
    for item in items:
        a, b = res[c0][item], res[c1][item]
        values[item] = {key: (1 - weight) * a[key] + weight * b[key]
                        for key in a.keys() & b.keys()}
    return values, (c0, c1, weight)


def preflight_check(rows, dev_items):
    require_complete(rows, dev_items, "Preflight")
    res = numeric_results(rows)
    ids = [item["id"] for item in dev_items]
    missing = []
    for family, configs in CONFIGS.items():
        for rate in RATES:
            _values, how = matched(res, configs, rate, ids)
            if how is None:
                missing.append(f"{family}@{rate:g}")
    if missing:
        raise RuntimeError("Dev rates do not bracket targets: " + ", ".join(missing) +
                           "; adjust on dev only, then refreeze before test")
    print("Preflight passed: all dev rate targets are bracketed; test can be frozen.", flush=True)


def require_report_coverage(res, items, label):
    missing = []
    for family, configs in CONFIGS.items():
        for rate in RATES:
            _values, how = matched(res, configs, rate, items)
            if how is None:
                missing.append(f"{family}@{rate:g}")
    if missing:
        raise RuntimeError(f"{label} lacks rate brackets: {', '.join(missing)}; no inference allowed")


def holm(pvalues):
    order = np.argsort(pvalues)
    adjusted = np.empty(len(pvalues))
    running = 0.0
    for rank, index in enumerate(order):
        running = max(running, min(1.0, (len(pvalues) - rank) * pvalues[index]))
        adjusted[index] = running
    return adjusted


def bootstrap_ci(diff, clusters, rng):
    """Resample artist clusters, not individual items (they may be repeated in future corpora)."""
    diff = np.asarray(diff)
    groups = {}
    for index, cluster in enumerate(clusters):
        groups.setdefault(cluster, []).append(index)
    keys = sorted(groups)
    sums = np.array([diff[groups[key]].sum() for key in keys])
    counts = np.array([len(groups[key]) for key in keys])
    indices = rng.integers(0, len(keys), size=(BOOT, len(keys)))
    means = sums[indices].sum(axis=1) / counts[indices].sum(axis=1)
    return np.percentile(means, [2.5, 97.5])


def make_report(manifest):
    from scipy.stats import wilcoxon
    by_split = {"dev": read_rows(PREFLIGHT), "test": read_rows(RAW)}
    for split, rows in by_split.items():
        require_complete(rows, [item for item in manifest["items"] if item["split"] == split],
                         f"Split {split}")
    all_configs = sum(CONFIGS.values(), [])
    matched_rows = []
    lines = [
        f"# Campagne objective du pilote public MULE {manifest['version']}", "",
        "Mesures MULE/Opus à débit réel interpolé (96, 128 et 160 kb/s), sur les extraits dev "
        "de préflight et test verrouillé. Dans chaque split, le poids commun aux deux réglages "
        "encadrants est choisi pour que le débit moyen atteigne exactement la cible. Le split train "
        "n'a pas été encodé. Ce ne sont pas des "
        "résultats d'écoute ABX. Le NMR interne est une métrique de régression non validée ; "
        "PEAQ, ViSQOL et Zimtohrli n'étaient pas installés.", "",
        "Les intervalles sont des bootstrap à 10 000 répliques sur les artistes (un extrait par "
        "artiste ici), avec graine 2026. Les comparaisons sont exploratoires : trois extraits dev "
        "et six extraits test ne permettent aucune conclusion perceptuelle générale.", "",
    ]
    for split, rows in by_split.items():
        items = [item for item in manifest["items"] if item["split"] == split]
        ids = [item["id"] for item in items]
        artists = {item["id"]: item["artist"] for item in items}
        res = numeric_results(rows)
        failures = [r for r in rows if r["status"] == "error"]
        complete = [item for item in ids if all(cfg in res and item in res[cfg] for cfg in all_configs)]
        require_report_coverage(res, complete, f"Split {split}")
        lines += [f"## Split `{split}`", "",
                  f"{len(rows)} lignes brutes, {len(complete)}/{len(ids)} extraits complets, "
                  f"{len(failures)} échecs.", ""]
        if failures:
            lines += [f"Échecs : {', '.join(r['config'] + '/' + r['item'] for r in failures)}.", ""]
        present = [key for key in METRICS
                   if any(key in values for cfg in res.values() for values in cfg.values())]
        lines += ["### Moyennes à débit interpolé", "",
                  "| kb/s | Codec | Réglages (poids haut) | " +
                  " | ".join(METRICS[key][0] for key in present) + " |",
                  "|---|---|---|" + "---|" * len(present)]
        comparisons = []
        for rate in RATES:
            per_family = {}
            for family, configs in CONFIGS.items():
                values, how = matched(res, configs, rate, complete)
                if values is None:
                    lines.append(f"| {rate:g} | {family} | non encadré | " +
                                 " | ".join("-" for _ in present) + " |")
                    continue
                per_family[family] = values
                c0, c1, weight = how
                cells = []
                for key in present:
                    vals = [values[item][key] for item in complete if key in values[item]]
                    cells.append(f"{np.mean(vals):.5g}" if vals else "-")
                lines.append(f"| {rate:g} | {family} | {c0} / {c1} ({weight:.4f}) | " +
                             " | ".join(cells) + " |")
                for item in complete:
                    matched_rows.append({
                        "split": split, "rate_kbps": rate, "codec": family, "item": item,
                        "artist": artists[item], "kbps": values[item].get("kbps", ""),
                        "config_low": c0, "config_high": c1, "weight": weight,
                        **{key: values[item].get(key, "") for key in METRICS},
                    })
            if len(per_family) == 2:
                a, b = per_family["mule"], per_family["opus"]
                for key in present:
                    direction = METRICS[key][1]
                    common = [item for item in complete if key in a[item] and key in b[item]]
                    if len(common) != len(complete):
                        raise RuntimeError(f"Metric {key} is missing on some {split} items; no inference allowed")
                    # Positive always means MULE is better.
                    diff = np.array([direction * (a[item][key] - b[item][key]) for item in common])
                    comparisons.append({"rate": rate, "metric": key, "items": common, "diff": diff,
                                        "clusters": [artists[item] for item in common]})
        if comparisons:
            rng = np.random.default_rng(SEED)
            for comp in comparisons:
                comp["ci"] = bootstrap_ci(comp["diff"], comp["clusters"], rng)
                comp["p"] = (float(wilcoxon(comp["diff"]).pvalue)
                             if np.any(comp["diff"] != 0) else 1.0)
            for comp, adjusted in zip(comparisons, holm(np.array([c["p"] for c in comparisons]))):
                comp["p_holm"] = adjusted
            lines += ["", "### MULE moins Opus, orienté positivement quand MULE est meilleur", "",
                      "| kb/s | Métrique | n | Différence moyenne [IC 95 %] | p Holm | MULE meilleur |",
                      "|---|---|---|---|---|---|"]
            for comp in comparisons:
                diff, (lo, hi) = comp["diff"], comp["ci"]
                lines.append(f"| {comp['rate']:g} | {METRICS[comp['metric']][0]} | {len(diff)} | "
                             f"{diff.mean():+.5g} [{lo:+.5g}, {hi:+.5g}] | "
                             f"{comp['p_holm']:.3g} | {100 * np.mean(diff > 0):.1f} % |")
        lines.append("")
    write_text = "\n".join(lines) + "\n"
    REPORT.write_text(write_text, encoding="utf-8")
    fields = ["split", "rate_kbps", "codec", "item", "artist", "kbps", "config_low",
              "config_high", "weight", *METRICS]
    with open(MATCHED, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(matched_rows)
    print(f"Wrote {REPORT} and {MATCHED}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "test", "report", "all"))
    parser.add_argument("-j", "--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    RESULTS.mkdir(exist_ok=True)
    manifest, _built = verify_corpus()
    configure_tools()
    dev = [item for item in manifest["items"] if item["split"] == "dev"]
    test = [item for item in manifest["items"] if item["split"] == "test"]

    if args.command == "report":
        verify_frozen_environment()
        if not RAW.exists():
            raise RuntimeError("raw.csv is missing; the test campaign has not run")
        make_report(manifest)
        return

    if args.command == "test":
        verify_frozen_environment()
        run_jobs(manifest, test, RAW, args.jobs)
        verify_frozen_environment()
        make_report(manifest)
        return

    if args.command == "preflight":
        if ENVIRONMENT.exists() and load_json(ENVIRONMENT)["frozen_before_test"]:
            raise RuntimeError("The test split is already frozen; refusing to reopen preflight")
        build_mule()
        write_frozen_assets(manifest)
        write_json(ENVIRONMENT, build_environment(manifest, frozen=False))
        rows = run_jobs(manifest, dev, PREFLIGHT, args.jobs)
        preflight_check(rows, dev)
        verify_preflight_provenance(manifest)
        return

    # all: resume an already frozen campaign, or complete dev preflight before freezing test.
    if ENVIRONMENT.exists() and load_json(ENVIRONMENT)["frozen_before_test"]:
        verify_frozen_environment()
    else:
        if RAW.exists():
            raise RuntimeError("raw.csv exists without a valid frozen environment; refusing to overwrite")
        build_mule()
        write_frozen_assets(manifest)
        write_json(ENVIRONMENT, build_environment(manifest, frozen=False))
        rows = run_jobs(manifest, dev, PREFLIGHT, args.jobs)
        preflight_check(rows, dev)
        verify_preflight_provenance(manifest)
        write_json(ENVIRONMENT, build_environment(manifest, frozen=True))
        verify_frozen_environment()
    run_jobs(manifest, test, RAW, args.jobs)
    verify_frozen_environment()
    make_report(manifest)


if __name__ == "__main__":
    main()
