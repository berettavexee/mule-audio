"""Encoder-only stereo quality/mode optimization with exact full-path measurements.

The search changes only encoder decisions already representable in MULE v5: per-coded-channel
q_db offsets and per-frame auto/L-R/M-S modes. Every proposal is analyzed as a complete signal,
so adaptive models and inter-frame state are measured. Multi-frame windows amortize transition
boundaries. This is an excerpt-local research prototype, not a listening-transparency proof.
"""
from dataclasses import dataclass, replace
import hashlib
import math

import numpy as np

from . import native, pathsearch, twopass


@dataclass(frozen=True)
class StereoConfig:
    target_kbps: float | None = None
    opa_kbps: float | None = None
    range_db: float = 2.0
    step_db: float = 1.0
    margin_db: float = 0.0
    mean_weight: float = 0.1
    worst_weight: float = 1.0
    transition_weight: float = 0.05
    mode_transition_weight: float = 0.05
    channel_weight: float = 0.5       # weight of coded channel 0 in the combined exposure cost
    rate_tolerance: float = 0.02
    rounds: int = 2
    max_evaluations: int = 48         # all new full-signal analyses, including initial candidates
    probe_windows: int = 2
    window: int = 4


def _validate(x, params, config):
    if x.ndim != 2 or x.shape[1] != 2:
        raise ValueError("stereo optimization input must be stereo (L, 2)")
    if params.rd_lambda <= 0:
        raise ValueError("stereo analysis requires rd_lambda > 0")
    steps = config.range_db / config.step_db
    if (config.range_db <= 0 or config.step_db <= 0 or
            abs(steps - round(steps)) > 1e-9 or not 1 <= round(steps) <= 8):
        raise ValueError("range_db/step_db must be an integer from 1 to 8")
    for name in ("mean_weight", "transition_weight", "mode_transition_weight"):
        value = getattr(config, name)
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid {name}")
    if not math.isfinite(config.worst_weight) or config.worst_weight <= 0:
        raise ValueError("invalid worst_weight")
    if not math.isfinite(config.margin_db):
        raise ValueError("margin_db must be finite")
    if not math.isfinite(config.channel_weight) or not 0 <= config.channel_weight <= 1:
        raise ValueError("channel_weight must be in [0, 1]")
    if not 0 <= config.rate_tolerance < 1:
        raise ValueError("rate_tolerance must be in [0, 1)")
    if not isinstance(config.rounds, (int, np.integer)) or not 0 <= config.rounds <= 10:
        raise ValueError("rounds must be an integer in [0, 10]")
    if (not isinstance(config.max_evaluations, (int, np.integer)) or
            not 1 <= config.max_evaluations <= 96):
        raise ValueError("max_evaluations must be an integer in [1, 96]")
    if (not isinstance(config.probe_windows, (int, np.integer)) or
            not 1 <= config.probe_windows <= 8):
        raise ValueError("probe_windows must be an integer in [1, 8]")
    if not isinstance(config.window, (int, np.integer)) or not 1 <= config.window <= 16:
        raise ValueError("window must be an integer in [1, 16]")
    target = config.target_kbps
    if target is None:
        target = params.rc_r0 * 2 ** (-params.q_db / params.rc_slope)
    if not math.isfinite(target) or target <= 0:
        raise ValueError("target_kbps must be positive and finite")
    if config.opa_kbps is not None and (not math.isfinite(config.opa_kbps) or config.opa_kbps <= 0):
        raise ValueError("opa_kbps must be positive and finite")
    return float(target), int(round(steps))


def _digest(mode, q):
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(mode, dtype=np.uint8).tobytes())
    h.update(np.ascontiguousarray(q, dtype=np.float64).tobytes())
    return h.hexdigest()


def _combined(config, values0, values1):
    return config.channel_weight * values0 + (1 - config.channel_weight) * values1


def _result(mode, q, frame_bits, costs, worst, mean, config):
    mode = np.asarray(mode, dtype=np.uint8)
    q = np.asarray(q, dtype=np.float64)
    dq = np.diff(q, axis=0)
    transition = (config.transition_weight * float(np.sum(dq * dq)) +
                  config.mode_transition_weight * int(np.count_nonzero(np.diff(mode))))
    combined = _combined(config, costs[:, 0], costs[:, 1])
    combined_worst = _combined(config, worst[:, 0], worst[:, 1])
    combined_mean = _combined(config, mean[:, 0], mean[:, 1])
    return {
        "mode": mode.copy(), "q": q.copy(), "digest": _digest(mode, q),
        "frame_bits": np.array(frame_bits, copy=True),
        "frame_costs": np.array(costs, copy=True),
        "frame_worst": np.array(worst, copy=True),
        "frame_mean": np.array(mean, copy=True),
        "combined_costs": combined,
        "bits": float(np.sum(frame_bits)),
        "cost": float(np.sum(combined) + transition),
        "transition_cost": float(transition),
        "worst": float(np.max(combined_worst)),
        "mean": float(np.mean(combined_mean)),
        "channel_worst": [float(np.max(worst[:, 0])), float(np.max(worst[:, 1]))],
        "channel_mean": [float(np.mean(mean[:, 0])), float(np.mean(mean[:, 1]))],
    }


def _summary(result, duration):
    return {
        "digest": result["digest"], "bits": result["bits"],
        "kbps": result["bits"] / duration / 1000,
        "cost": result["cost"], "transition_cost": result["transition_cost"],
        "worst_exposure_db": result["worst"], "mean_exposure_db": result["mean"],
        "channel_worst_exposure_db": result["channel_worst"],
        "channel_mean_exposure_db": result["channel_mean"],
    }


def _initial_candidates(offsets, step, frames):
    zero = np.zeros((frames, 2))
    for mode in (0, 1, 2):
        yield np.full(frames, mode, dtype=np.uint8), zero.copy(), "initial_mode"
    for value in offsets:
        if value == 0:
            continue
        q = np.full((frames, 2), value)
        yield np.zeros(frames, dtype=np.uint8), q, "initial_shared_q"
    for first, second in ((-step, 0), (step, 0), (0, -step), (0, step),
                          (-step, step), (step, -step)):
        q = np.empty((frames, 2))
        q[:, 0], q[:, 1] = first, second
        yield np.zeros(frames, dtype=np.uint8), q, "initial_independent_q"


def optimize(x, params, tags=None, config=None):
    """Return (Ogg bytes, audio bytes, report) for the best measured stereo path."""
    config = config or StereoConfig()
    x = np.ascontiguousarray(x, dtype=np.float64)
    target, steps = _validate(x, params, config)
    opa_target = config.opa_kbps if config.opa_kbps is not None else target
    work = replace(params, rc_k=0.0,
                   opa_kbps=opa_target if params.opa_mode else params.opa_kbps)
    frames = (len(x) + 1023) // 1024 + 1
    if not len(x):
        q = np.zeros((1, 2))
        mode = np.zeros(1, dtype=np.uint8)
        data, audio_bytes = native.c_encode(x, work, tags, qoffset=q, stereo_mode=mode)
        return data, audio_bytes, {
            "schema_version": 1, "algorithm": "stereo-window-exact-v1", "status": "empty",
            "target_kbps": target, "actual_kbps": 0.0, "actual_audio_bytes": int(audio_bytes),
            "selected_mode": mode.tolist(), "selected_qoffset_db": q.tolist(), "warnings": [],
        }

    duration = len(x) / 44100
    target_bits = target * 1000 * len(x) / 44100
    offsets = np.arange(-steps, steps + 1, dtype=np.float64) * config.step_db

    def analyze(mode, q):
        _m, _v, _s, frame_bits, trace = native.c_analyze(
            x, work, qoffset=q, stereo_mode=mode)
        costs, worst, mean = [], [], []
        for channel in (0, 1):
            selected = trace[trace[:, 3] == channel]
            cost, channel_worst, channel_mean = twopass.frame_exposure(selected, frames, config)
            costs.append(cost)
            worst.append(channel_worst)
            mean.append(channel_mean)
        return frame_bits, np.stack(costs, axis=1), np.stack(worst, axis=1), np.stack(mean, axis=1)

    cache = {}
    history = []
    analysis_calls = 0
    cache_hits = 0
    incumbent = None
    initial_incumbent = None

    def key(result):
        return pathsearch._key(result, target_bits, config.rate_tolerance)

    def evaluate(mode, q, origin, round_index, move=None, start=None, promote=True):
        nonlocal analysis_calls, cache_hits, incumbent, initial_incumbent
        mode = np.ascontiguousarray(mode, dtype=np.uint8)
        q = np.ascontiguousarray(q, dtype=np.float64)
        digest = _digest(mode, q)
        cached = digest in cache
        if cached:
            cache_hits += 1
            result = cache[digest]
        elif analysis_calls >= config.max_evaluations:
            return None
        else:
            frame_bits, costs, worst, mean = analyze(mode, q)
            result = _result(mode, q, frame_bits, costs, worst, mean, config)
            result["origin"] = origin
            cache[digest] = result
            analysis_calls += 1
        entry = _summary(result, duration)
        entry.update({
            "event": "evaluation", "origin": origin, "round": round_index,
            "move": move, "window_start": start,
            "cache_hit": cached, "accepted": False, "selected_proposal": False,
        })
        history.append(entry)
        result["history_index"] = len(history) - 1
        if incumbent is None:
            incumbent = result
            initial_incumbent = {field: result[field] for field in ("digest", "origin", "bits", "cost")}
        elif promote and key(result) < key(incumbent):
            entry["promoted_from"] = incumbent["digest"]
            entry["promoted_from_origin"] = incumbent["origin"]
            incumbent = result
            entry["accepted"] = True
        entry["incumbent_after"] = incumbent["digest"]
        entry["incumbent_origin_after"] = incumbent["origin"]
        return result

    for mode, q, origin in _initial_candidates(offsets, config.step_db, frames):
        if evaluate(mode, q, origin, 0) is None:
            break

    converged = None if config.rounds == 0 else False
    stop_reason = "initial_only" if config.rounds == 0 else "iteration_cap"
    rounds_started = 0
    iterations_completed = 0
    window = min(config.window, max(1, frames - 1))
    for round_index in range(1, config.rounds + 1):
        rounds_started = round_index
        round_complete = True
        best_proposal = None
        starts = list(range(0, max(0, frames - window)))
        starts.sort(key=lambda start: (-float(np.sum(incumbent["combined_costs"][start:start + window])), start))
        for start in starts[:config.probe_windows]:
            moves = [("mode", 0), ("mode", 1), ("mode", 2),
                     ("q", 0, -config.step_db), ("q", 0, config.step_db),
                     ("q", 1, -config.step_db), ("q", 1, config.step_db),
                     ("q", 2, -config.step_db), ("q", 2, config.step_db),
                     ("pair", -config.step_db, config.step_db),
                     ("pair", config.step_db, -config.step_db)]
            for move in moves:
                mode = incumbent["mode"].copy()
                q = incumbent["q"].copy()
                if move[0] == "mode":
                    mode[start:start + window] = move[1]
                elif move[0] == "q":
                    channels = (0, 1) if move[1] == 2 else (move[1],)
                    delta = move[2]
                    for channel in channels:
                        q[start:start + window, channel] = np.clip(
                            q[start:start + window, channel] + delta,
                            -config.range_db, config.range_db)
                else:
                    q[start:start + window, 0] = np.clip(
                        q[start:start + window, 0] + move[1], -config.range_db, config.range_db)
                    q[start:start + window, 1] = np.clip(
                        q[start:start + window, 1] + move[2], -config.range_db, config.range_db)
                if np.array_equal(mode, incumbent["mode"]) and np.array_equal(q, incumbent["q"]):
                    continue
                result = evaluate(mode, q, "window", round_index,
                                  move=move, start=start, promote=False)
                if result is None:
                    round_complete = False
                    stop_reason = "evaluation_cap"
                    break
                if best_proposal is None or key(result) < key(best_proposal):
                    best_proposal = result
            if not round_complete:
                break

        if best_proposal is not None and key(best_proposal) < key(incumbent):
            previous = incumbent
            incumbent = best_proposal
            if "history_index" in incumbent:
                history[incumbent["history_index"]]["selected_proposal"] = True
            promotion = _summary(incumbent, duration)
            promotion.update({
                "event": "round_promotion", "origin": "round_promotion", "round": round_index,
                "move": None, "window_start": None, "cache_hit": None,
                "accepted": True, "selected_proposal": False,
                "promoted_from": previous["digest"], "promoted_from_origin": previous["origin"],
                "incumbent_after": incumbent["digest"], "incumbent_origin_after": incumbent["origin"],
            })
            history.append(promotion)
            if not round_complete:
                stop_reason = "evaluation_cap"
                break
            iterations_completed = round_index
            continue
        if round_complete:
            iterations_completed = round_index
            converged = True
            stop_reason = "no_improvement_in_probed_neighborhood"
        else:
            stop_reason = "evaluation_cap"
        break

    if converged is False and analysis_calls >= config.max_evaluations:
        stop_reason = "evaluation_cap"
    mode, q = incumbent["mode"], incumbent["q"]
    data, audio_bytes = native.c_encode(x, work, tags, qoffset=q, stereo_mode=mode)
    actual_kbps = audio_bytes * 8 / duration / 1000
    target_met = abs(incumbent["bits"] / target_bits - 1) <= config.rate_tolerance
    warnings = []
    if not target_met:
        warnings.append("Measured ideal-bit rate is outside rate_tolerance.")
    if converged is False:
        warnings.append(f"Stereo search stopped at {stop_reason}; best measured path retained.")
    if abs(actual_kbps / target - 1) > config.rate_tolerance:
        warnings.append("Actual payload rate is outside rate_tolerance; ideal-bit calibration differs.")
    report = {
        "schema_version": 1,
        "algorithm": "stereo-window-exact-v1",
        "status": "ok",
        "target_kbps": target,
        "target_ideal_bits": float(target_bits),
        "actual_kbps": float(actual_kbps),
        "actual_audio_bytes": int(audio_bytes),
        "predicted_kbps": incumbent["bits"] / duration / 1000,
        "predicted_bits": incumbent["bits"],
        "predicted_bits_scope": "full_path_analysis",
        "rate_error_percent": float(100 * (actual_kbps / target - 1)),
        "rate_target_met": bool(target_met),
        "measured_path_cost": incumbent["cost"],
        "measured_transition_cost": incumbent["transition_cost"],
        "measured_worst_exposure_db": incumbent["worst"],
        "measured_mean_exposure_db": incumbent["mean"],
        "measured_channel_worst_exposure_db": incumbent["channel_worst"],
        "measured_channel_mean_exposure_db": incumbent["channel_mean"],
        "frames": frames,
        "selected_mode": mode.tolist(),
        "selected_qoffset_db": q.tolist(),
        "selected_mode_counts": {str(value): int(np.count_nonzero(mode == value)) for value in (0, 1, 2)},
        "analysis_calls": analysis_calls,
        "cache_hits": cache_hits,
        "unique_measured_paths": len(cache),
        "rounds_started": rounds_started,
        "iterations_completed": iterations_completed,
        "converged": converged,
        "stop_reason": stop_reason,
        "initial_incumbent": initial_incumbent,
        "history": history,
        "config": {
            "opa_kbps": config.opa_kbps, "range_db": config.range_db, "step_db": config.step_db,
            "margin_db": config.margin_db, "mean_weight": config.mean_weight,
            "worst_weight": config.worst_weight, "transition_weight": config.transition_weight,
            "mode_transition_weight": config.mode_transition_weight,
            "channel_weight": config.channel_weight, "rate_tolerance": config.rate_tolerance,
            "rounds": config.rounds, "max_evaluations": config.max_evaluations,
            "probe_windows": config.probe_windows, "window": config.window,
        },
        "limitations": [
            "Modes are per frame; per-band M/S flags are not independently optimized.",
            "Offsets apply to coded channels: L/R in L/R bands, M/S in M/S bands.",
            "Only budgeted window moves are searched; this is not a global optimum.",
            "Exposure is an encoder-side proxy, not ABX or a validated stereo-image metric.",
            "Ideal-model bits do not exactly predict final packet bytes or peak packet rate.",
            "Analysis is excerpt-local and sequential because the C trace has global state.",
        ],
        "warnings": warnings,
    }
    return data, audio_bytes, report
