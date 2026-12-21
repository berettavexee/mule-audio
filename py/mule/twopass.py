"""Experimental offline two-pass, worst-case-oriented MULE encoder.

The first pass analyzes a small grid of global quality offsets. A dynamic program then chooses
one offset per frame, trading estimated bits against masking-threshold excesses and offset
changes. The second pass emits an ordinary MULE v5 stream through mule_encode_q().

Optional path_iterations activate exact whole-signal local search around the best measured path,
capturing inter-frame state instead of relying only on the independent candidate tables.

This is a research prototype. Its exposure proxy is not a listening test or a validated
psychoacoustic model, and candidate ideal-model bits do not exactly predict final packet bytes.
Calls are sequential because the C measurement trace has global state.
"""
from dataclasses import dataclass, replace
import math

import numpy as np

from . import native, pathsearch


@dataclass(frozen=True)
class TwoPassConfig:
    """Parameters of the offline offset policy (separate from the frozen encoder Params)."""

    target_kbps: float | None = None   # None: R(q_db) from the params' rate curve
    opa_kbps: float | None = None      # Opus allocation rate; None: same as target_kbps
    range_db: float = 4.0             # symmetric candidate range around q_db
    step_db: float = 1.0              # candidate spacing; range/step must be an integer <= 8
    margin_db: float = 0.0            # softplus margin relative to the absolute masking threshold
    mean_weight: float = 0.1          # weight of each frame's mean softplus exposure
    worst_weight: float = 1.0         # weight of its squared worst softplus exposure
    transition_weight: float = 0.05   # squared q-offset change between adjacent frames
    rate_tolerance: float = 0.02      # preferred predicted-rate tolerance around the target
    lambda_iterations: int = 24       # bisection steps after bracketing the rate weight
    reanalyze: bool = True            # measure the selected path's own bits and exposure
    path_iterations: int = 0          # exact full-path local-search rounds; 0: legacy table DP
    path_max_evaluations: int = 24    # new whole-signal analyses beyond the initial grid
    path_probe_frames: int = 4        # highest-cost source frames probed per local-search round


def _validate(x, params, config):
    if x.ndim != 2 or x.shape[1] != 2:
        raise ValueError("two-pass input must be stereo (L, 2)")
    try:
        finite = all(math.isfinite(value) for value in (
            config.range_db, config.step_db, config.margin_db, config.mean_weight,
            config.worst_weight, config.transition_weight, config.rate_tolerance))
    except TypeError as e:
        raise ValueError("two-pass numeric settings must be real numbers") from e
    if not finite:
        raise ValueError("two-pass numeric settings must be finite")
    if params.rd_lambda <= 0:
        raise ValueError("two-pass analysis requires rd_lambda > 0")
    if config.range_db <= 0 or config.step_db <= 0:
        raise ValueError("range_db and step_db must be positive")
    steps = config.range_db / config.step_db
    if abs(steps - round(steps)) > 1e-9 or not 1 <= round(steps) <= 8:
        raise ValueError("range_db/step_db must be an integer from 1 to 8")
    if config.mean_weight < 0 or config.worst_weight <= 0 or config.transition_weight < 0:
        raise ValueError("invalid exposure or transition weight")
    if not math.isfinite(config.margin_db):
        raise ValueError("margin_db must be finite")
    if not 0 <= config.rate_tolerance < 1:
        raise ValueError("rate_tolerance must be in [0, 1)")
    if (not isinstance(config.lambda_iterations, (int, np.integer)) or
            not 1 <= config.lambda_iterations <= 100):
        raise ValueError("lambda_iterations must be an integer in [1, 100]")
    if (not isinstance(config.path_iterations, (int, np.integer)) or
            not 0 <= config.path_iterations <= 20):
        raise ValueError("path_iterations must be an integer in [0, 20]")
    if (not isinstance(config.path_max_evaluations, (int, np.integer)) or
            not 0 <= config.path_max_evaluations <= 96 or
            (config.path_iterations and config.path_max_evaluations < 1)):
        raise ValueError("path_max_evaluations must be an integer in [0, 96], nonzero when iterating")
    if (not isinstance(config.path_probe_frames, (int, np.integer)) or
            not 1 <= config.path_probe_frames <= 64):
        raise ValueError("path_probe_frames must be an integer in [1, 64]")
    target = config.target_kbps
    if target is None:
        target = params.rc_r0 * 2 ** (-params.q_db / params.rc_slope)
    if not math.isfinite(target) or target <= 0:
        raise ValueError("target_kbps must be positive and finite")
    if config.opa_kbps is not None and (not math.isfinite(config.opa_kbps) or config.opa_kbps <= 0):
        raise ValueError("opa_kbps must be positive and finite")
    return float(target), int(round(steps))


def frame_exposure(trace, frames, config):
    """Return per-frame cost, worst and mean exposure proxy from an analysis trace.

    Kind 3 records contain actual emitted TCQ error/(mask*n), in 100*dB units. For zero-bit
    bands, kind 2's original power/mask ratio approximates the noise-filled reconstruction.
    Both are converted to dB above the absolute mask. A 1 dB softplus of exposure-margin_db
    penalizes threshold excess smoothly while remaining monotone below the margin, so candidates
    do not all tie at zero cost merely because their worst band is below the mask.
    """
    trace = np.asarray(trace)
    if trace.ndim != 2 or trace.shape[1] != 20:
        raise ValueError("invalid analysis trace")
    band = trace[(trace[:, 0] == 2) & (trace[:, 6] == 0)]
    coded = trace[trace[:, 0] == 3]
    if len(band):
        frame0 = band[:, 2].astype(np.int64)
        db0 = (band[:, 10] - band[:, 9]) / 100.0
    else:
        frame0 = np.empty(0, np.int64)
        db0 = np.empty(0)
    if len(coded):
        frame1 = coded[:, 2].astype(np.int64)
        db1 = coded[:, 9] / 100.0
    else:
        frame1 = np.empty(0, np.int64)
        db1 = np.empty(0)
    frame = np.concatenate((frame0, frame1))
    db = np.concatenate((db0, db1))
    if len(frame) and (frame.min() < 0 or frame.max() >= frames):
        raise ValueError("analysis trace frame index out of range")
    # Stable softplus: approximately max(0, x) above the margin, but strictly monotone below it.
    severity = np.logaddexp(0.0, db - config.margin_db)
    cost = np.zeros(frames)
    worst = np.full(frames, -np.inf)
    mean = np.full(frames, -np.inf)
    for t in range(frames):
        selected = frame == t
        if not np.any(selected):
            worst[t] = mean[t] = -120.0
            continue
        worst[t] = float(np.max(db[selected]))
        mean[t] = float(np.mean(db[selected]))
        cost[t] = (config.mean_weight * float(np.mean(severity[selected])) +
                   config.worst_weight * float(np.max(severity[selected])) ** 2)
    return cost, worst, mean


def _solve_dp(offsets, bits, costs, target_bits, transition_weight, rate_weight):
    """One Lagrangian DP solve; returns path, total cost and predicted bits."""
    candidates, frames = bits.shape
    transition = transition_weight * (offsets[:, None] - offsets[None, :]) ** 2
    dp = costs[:, 0] + rate_weight * bits[:, 0]
    back = np.zeros((frames, candidates), dtype=np.int32)
    for t in range(1, frames):
        total = dp[:, None] + transition + (costs[:, t] + rate_weight * bits[:, t])[None, :]
        back[t] = np.argmin(total, axis=0)
        dp = np.min(total, axis=0)
    last = int(np.argmin(dp))
    path = np.empty(frames, dtype=np.int32)
    path[-1] = last
    for t in range(frames - 1, 0, -1):
        path[t - 1] = back[t, path[t]]
    predicted = float(bits[path, np.arange(frames)].sum())
    return path, float(dp[last]), predicted


def _path_cost(path, bits, costs, transition):
    frames = len(path)
    return float(costs[path, np.arange(frames)].sum() +
                 (transition[path[:-1], path[1:]].sum() if frames > 1 else 0.0))


def _refine_rate(path, offsets, bits, costs, target_bits, config):
    """Greedily approach the target with single-frame changes and exact cost deltas.

    Lagrangian DP can jump between equal-cost paths without visiting an intermediate rate.
    These local moves handle that case, preferring free moves that land closest to the target,
    then moves with the smallest added cost per bit gained or saved.
    """
    path = path.copy()
    frames = len(path)
    transition = config.transition_weight * (offsets[:, None] - offsets[None, :]) ** 2
    predicted = float(bits[path, np.arange(frames)].sum())
    cost = _path_cost(path, bits, costs, transition)
    refinements = 0
    for _ in range(frames * len(offsets)):
        error = abs(predicted / target_bits - 1)
        if error <= config.rate_tolerance:
            break
        best = None
        for t in range(frames):
            old = int(path[t])
            for candidate in range(len(offsets)):
                if candidate == old:
                    continue
                delta_bits = float(bits[candidate, t] - bits[old, t])
                if delta_bits == 0:
                    continue
                new_predicted = predicted + delta_bits
                new_error = abs(new_predicted / target_bits - 1)
                if new_error >= error - 1e-12:
                    continue
                delta_cost = float(costs[candidate, t] - costs[old, t])
                if t:
                    delta_cost += float(transition[path[t - 1], candidate] -
                                        transition[path[t - 1], old])
                if t + 1 < frames:
                    delta_cost += float(transition[candidate, path[t + 1]] -
                                        transition[old, path[t + 1]])
                if delta_cost <= 1e-12:
                    key = (0, new_error, delta_cost, abs(delta_bits), t, candidate)
                else:
                    key = (1, delta_cost / abs(delta_bits), new_error, t, candidate)
                if best is None or key < best[0]:
                    best = (key, t, candidate, delta_bits, delta_cost, new_predicted)
        if best is None:
            break
        _key, t, candidate, delta_bits, delta_cost, predicted = best
        path[t] = candidate
        cost += delta_cost
        refinements += 1
    return path, cost, predicted, refinements


def optimize_offsets(offsets, bits, costs, target_bits, config):
    """Choose a candidate index per frame, bracketing λ to approach target_bits.

    A geometric λ bisection is followed by greedy single-frame refinement for equal-cost
    paths. The nearest-to-zero offset path is always retained as a baseline. Among refined
    paths inside the rate tolerance, the lowest exposure/transition cost wins; otherwise the
    closest predicted rate wins. This pure function is independently testable with synthetic
    rate/distortion tables. Greedy refinement is quadratic in the frame count in the worst
    case, so the current policy is intended for excerpts, not whole-track production.
    """
    offsets = np.asarray(offsets, dtype=np.float64)
    bits = np.asarray(bits, dtype=np.float64)
    costs = np.asarray(costs, dtype=np.float64)
    if (offsets.ndim != 1 or bits.ndim != 2 or costs.shape != bits.shape or
            bits.shape[0] != len(offsets) or bits.shape[1] < 1):
        raise ValueError("inconsistent or empty candidate tables")
    if (not np.all(np.isfinite(offsets)) or not np.all(np.isfinite(bits)) or
            not np.all(np.isfinite(costs)) or np.any(bits < 0)):
        raise ValueError("candidate tables must be finite and bits nonnegative")
    if not math.isfinite(target_bits) or target_bits <= 0:
        raise ValueError("target_bits must be positive and finite")
    if (not math.isfinite(config.transition_weight) or config.transition_weight < 0 or
            not math.isfinite(config.rate_tolerance) or not 0 <= config.rate_tolerance < 1):
        raise ValueError("invalid transition weight or rate tolerance")
    if (not isinstance(config.lambda_iterations, (int, np.integer)) or
            not 1 <= config.lambda_iterations <= 100):
        raise ValueError("lambda_iterations must be an integer in [1, 100]")

    transition = config.transition_weight * (offsets[:, None] - offsets[None, :]) ** 2
    solutions = []

    def solve(rate_weight):
        path, _lagrangian_cost, predicted = _solve_dp(
            offsets, bits, costs, target_bits, config.transition_weight, rate_weight)
        # DP's returned objective includes lambda*bits and is not comparable across lambda.
        # Always retain the unweighted exposure/transition cost for selection and tie-breaks.
        cost = _path_cost(path, bits, costs, transition)
        solutions.append((rate_weight, path, cost, predicted))
        return predicted

    first = solve(0.0)
    if first <= target_bits:
        best = solutions[0]
    else:
        high = 1e-6
        predicted = solve(high)
        while predicted > target_bits and high < 2 ** 40:
            high *= 2
            predicted = solve(high)
        low = 0.0
        for _ in range(config.lambda_iterations):
            # Rate weights span orders of magnitude; geometric bisection finds narrow
            # transition regions much faster than repeatedly halving an initial lambda of 1.
            middle = high / 2 if low == 0 else math.sqrt(low * high)
            predicted = solve(middle)
            if predicted > target_bits:
                low = middle
            else:
                high = middle
        feasible = [s for s in solutions if s[3] <= target_bits * (1 + config.rate_tolerance)]
        pool = feasible or solutions
        best = min(pool, key=lambda s: (abs(math.log(max(s[3], 1e-30) / target_bits)), s[2]))
    # Refine the fixed baseline, minimum-distortion path, and best Lagrangian path. Considering
    # the baseline first gives its provenance priority on exact ties and prevents an offline
    # policy from drifting away from the ordinary encoder because ideal-model bits and final
    # packet bytes have different rate errors. A manual baseline has no DP lambda.
    zero = int(np.argmin(np.abs(offsets)))
    baseline_path = np.full(bits.shape[1], zero, dtype=np.int32)
    baseline = (None, baseline_path,
                _path_cost(baseline_path, bits, costs, transition),
                float(bits[baseline_path, np.arange(bits.shape[1])].sum()))
    refined = []
    seen = set()
    for start in (baseline, solutions[0], best):
        if start[1].tobytes() in seen:
            continue
        seen.add(start[1].tobytes())
        path, cost, predicted, count = _refine_rate(start[1], offsets, bits, costs,
                                                    target_bits, config)
        refined.append((start[0], path, cost, predicted, count))
    feasible = [s for s in refined if abs(s[3] / target_bits - 1) <= config.rate_tolerance]
    pool = feasible or refined
    key = ((lambda s: (s[2], abs(s[3] / target_bits - 1))) if feasible else
           (lambda s: (abs(s[3] / target_bits - 1), s[2])))
    rate_weight, path, cost, predicted, count = min(pool, key=key)
    target_met = abs(predicted / target_bits - 1) <= config.rate_tolerance
    return path, {
        "rate_weight": float(rate_weight) if count == 0 and rate_weight is not None else None,
        "rate_weight_start": float(rate_weight) if rate_weight is not None else None,
        "cost": float(cost),
        "predicted_bits": float(predicted),
        "rate_target_met": bool(target_met),
        "rate_refinement_exhausted": bool(not target_met and count >= bits.size),
        "solutions_evaluated": len(solutions),
        "rate_refinements": sum(s[4] for s in refined),
        "rate_refinements_selected": count,
    }



def _candidate_analysis(x, params, offsets, config):
    frames = (len(x) + 1023) // 1024 + 1
    bits = np.empty((len(offsets), frames))
    costs = np.empty_like(bits)
    worst = np.empty_like(bits)
    mean = np.empty_like(bits)
    candidates = []
    for i, offset in enumerate(offsets):
        candidate = replace(params, q_db=params.q_db + float(offset))
        _model, _val, _starts, frame_bits, trace = native.c_analyze(x, candidate)
        bits[i] = frame_bits
        costs[i], worst[i], mean[i] = frame_exposure(trace, frames, config)
        candidates.append({
            "offset_db": float(offset),
            "predicted_bits": float(frame_bits.sum()),
            "worst_exposure_db": float(np.max(worst[i])),
            "mean_exposure_db": float(np.mean(mean[i])),
        })
    return bits, costs, worst, mean, candidates


def encode(x, params, tags=None, config=None):
    """Encode x with the offline policy; return (Ogg bytes, audio bytes, report dictionary)."""
    config = config or TwoPassConfig()
    x = np.ascontiguousarray(x, np.float64)
    target, steps = _validate(x, params, config)
    algorithm = "two-pass-worst-case-v2" if config.path_iterations else "two-pass-worst-case-v1"
    # The offline policy replaces the causal leveler. Keep Opus' allocation fixed and independent
    # from the DP's rate target when opa_kbps is provided (useful for controlled comparisons).
    opa_target = config.opa_kbps if config.opa_kbps is not None else target
    work = replace(params, rc_k=0.0, opa_kbps=opa_target if params.opa_mode else params.opa_kbps)
    if not len(x):
        data, audio_bytes = native.c_encode(x, work, tags, qoffset=np.zeros(1))
        return data, audio_bytes, {
            "schema_version": 1, "algorithm": algorithm, "status": "empty",
            "target_kbps": target, "target_ideal_bits": 0.0,
            "actual_kbps": 0.0, "predicted_kbps": 0.0,
            "rate_error_percent": None, "actual_audio_bytes": int(audio_bytes),
            "frames": 1, "selected_offsets_db": [0.0], "rate_weight": None,
            "rate_weight_start": None, "path_iterations_completed": 0,
            "path_converged": None, "path_history": [], "path_analysis_calls": 0,
            "path_cache_hits": 0, "path_unique_measured_paths": 0,
            "path_rounds_started": 0, "path_initial_incumbent": None,
            "path_dp_refinement_exhausted": False, "path_stop_reason": "empty",
            "warnings": [],
        }

    offsets = np.arange(-steps, steps + 1, dtype=np.float64) * config.step_db
    bits, costs, worst, mean, candidates = _candidate_analysis(x, work, offsets, config)
    duration = len(x) / 44100
    target_bits = target * 1000 * len(x) / 44100

    def analyze_path(selected):
        _model, _val, _starts, path_bits, path_trace = native.c_analyze(x, work, selected)
        path_cost, path_worst, path_mean = frame_exposure(path_trace, len(selected), config)
        return path_bits, path_cost, path_worst, path_mean

    path_report = {
        "path_iterations_completed": 0,
        "path_converged": None,
        "path_history": [],
        "path_analysis_calls": 0,
        "path_cache_hits": 0,
        "path_unique_measured_paths": 0,
        "path_rounds_started": 0,
        "path_initial_incumbent": None,
        "path_dp_refinement_exhausted": False,
        "path_stop_reason": "not_enabled",
    }
    measured = None
    if config.path_iterations:
        searched = pathsearch.search(offsets, bits, costs, worst, mean, target_bits,
                                     duration, config, analyze_path, optimize_offsets)
        path = searched["path"]
        measured = searched["incumbent"]
        selected = offsets[path]
        target_met = abs(measured["bits"] / target_bits - 1) <= config.rate_tolerance
        dp = {
            "rate_weight": None,
            "rate_weight_start": None,
            "cost": None,
            "predicted_bits": measured["bits"],
            "rate_target_met": target_met,
            "rate_refinement_exhausted": False,
            "solutions_evaluated": searched["dp_solutions_evaluated"],
            "rate_refinements": searched["rate_refinements"],
            "rate_refinements_selected": 0,
        }
        reanalysis = {
            "bits": measured["bits"],
            "kbps": measured["bits"] / duration / 1000,
            "worst_exposure_db": measured["worst"],
            "mean_exposure_db": measured["mean"],
        }
        predicted_bits = measured["bits"]
        path_report.update({
            "path_iterations_completed": searched["iterations_completed"],
            "path_converged": searched["converged"],
            "path_history": searched["history"],
            "path_analysis_calls": searched["analysis_calls"],
            "path_cache_hits": searched["cache_hits"],
            "path_unique_measured_paths": searched["unique_measured_paths"],
            "path_rounds_started": searched["rounds_started"],
            "path_initial_incumbent": searched["initial_incumbent"],
            "path_dp_refinement_exhausted": searched["rate_refinement_exhausted"],
            "path_stop_reason": searched["stop_reason"],
        })
    else:
        path, dp = optimize_offsets(offsets, bits, costs, target_bits, config)
        selected = offsets[path]
        reanalysis = None
        if config.reanalyze:
            path_bits, _path_cost, path_worst, path_mean = analyze_path(selected)
            reanalysis = {
                "bits": float(path_bits.sum()),
                "kbps": float(path_bits.sum() / duration / 1000),
                "worst_exposure_db": float(np.max(path_worst)),
                "mean_exposure_db": float(np.mean(path_mean)),
            }
        predicted_bits = float(bits[path, np.arange(len(path))].sum())
    data, audio_bytes = native.c_encode(x, work, tags, qoffset=selected)
    actual_kbps = audio_bytes * 8 / duration / 1000
    predicted_kbps = predicted_bits / duration / 1000
    zero = int(np.argmin(np.abs(offsets)))
    limitations = [
        "The candidate grid uses several analysis encodes before the final pass.",
        "Exposure is an encoder-side proxy, not a listening result.",
        "Zero-bit noise filling and coded-zero noise are approximated.",
    ]
    if config.path_iterations:
        limitations.append(
            "Local search measures complete paths, but only budgeted single-frame neighbors; "
            "it is not a global causal optimum and actual payload rate still needs calibration.")
    else:
        limitations.append("Candidate tables are path-independent; reanalysis measures the selected path.")
    limitations.extend([
        "Ideal-model bits do not exactly predict final packet bytes or peak packet rate.",
        "Analysis is excerpt-local and sequential; whole-track lookahead is not implied.",
    ])
    report = {
        "schema_version": 1,
        "algorithm": algorithm,
        "status": "ok",
        "target_kbps": target,
        "target_ideal_bits": float(target_bits),
        "actual_kbps": float(actual_kbps),
        "predicted_kbps": float(predicted_kbps),
        "rate_error_percent": float(100 * (actual_kbps / target - 1)),
        "actual_audio_bytes": int(audio_bytes),
        "frames": len(path),
        "candidate_offsets_db": offsets.tolist(),
        "selected_offsets_db": selected.tolist(),
        "rate_weight": dp["rate_weight"],
        "rate_weight_start": dp["rate_weight_start"],
        "dp_cost": dp["cost"],
        "dp_solutions_evaluated": dp["solutions_evaluated"],
        "rate_target_met": dp["rate_target_met"],
        "rate_refinement_exhausted": dp["rate_refinement_exhausted"],
        "rate_refinements": dp["rate_refinements"],
        "rate_refinements_selected": dp["rate_refinements_selected"],
        "predicted_bits": predicted_bits,
        "predicted_bits_scope": "full_path_analysis" if measured is not None else "candidate_table",
        "dp_diagnostics_scope": "dp_starts_only" if measured is not None else "selected_path",
        "measured_path_cost": None if measured is None else measured["cost"],
        "reanalysis": reanalysis,
        "estimated_selected_worst_exposure_db": float(np.max(worst[path, np.arange(len(path))])),
        "estimated_selected_mean_exposure_db": float(np.mean(mean[path, np.arange(len(path))])),
        "measured_selected_worst_exposure_db": None if measured is None else measured["worst"],
        "measured_selected_mean_exposure_db": None if measured is None else measured["mean"],
        **path_report,
        "zero_offset_analysis": candidates[zero],
        "candidates": candidates,
        "config": {
            "opa_kbps": config.opa_kbps,
            "range_db": config.range_db,
            "step_db": config.step_db,
            "margin_db": config.margin_db,
            "mean_weight": config.mean_weight,
            "worst_weight": config.worst_weight,
            "transition_weight": config.transition_weight,
            "rate_tolerance": config.rate_tolerance,
            "lambda_iterations": config.lambda_iterations,
            "reanalyze": config.reanalyze,
            "path_iterations": config.path_iterations,
            "path_max_evaluations": config.path_max_evaluations,
            "path_probe_frames": config.path_probe_frames,
        },
        "limitations": limitations,
    }
    warnings = []
    if not dp["rate_target_met"]:
        warnings.append("Predicted ideal-bit rate is outside rate_tolerance; refinement stalled or was exhausted.")
    if dp["rate_refinement_exhausted"]:
        warnings.append("Greedy refinement reached its iteration cap before meeting the predicted-rate target.")
    if config.path_iterations and not report["path_converged"]:
        warnings.append(
            f"Path search stopped at {report['path_stop_reason']}; the best actually evaluated path was retained.")
    if abs(actual_kbps / target - 1) > config.rate_tolerance:
        warnings.append("Actual payload rate is outside rate_tolerance; ideal-bit and packet-rate calibration differ.")
    if len(x) <= 1024:
        warnings.append("The stream includes a padding frame; it may make a source-duration rate target infeasible for very short input.")
    report["warnings"] = warnings
    return data, audio_bytes, report
