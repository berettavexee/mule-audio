"""Exact full-path local search for the experimental two-pass encoder.

Whole-signal analysis of every proposal captures adaptive models, prediction, hysteresis and
other inter-frame state that path-independent candidate tables miss. The search is deliberately
budgeted for excerpts: constant paths come from the initial grid, a few DP starts are measured,
then single-frame proposals around the best measured incumbent are evaluated exactly.
"""
from dataclasses import replace
import hashlib

import numpy as np


def _digest(selected):
    return hashlib.sha256(np.ascontiguousarray(selected, dtype=np.float64).tobytes()).hexdigest()


def _key(result, target_bits, tolerance):
    """Feasible measured paths win by cost, then rate error; others by rate error, then cost."""
    error = abs(result["bits"] / target_bits - 1)
    if error <= tolerance:
        return (0, result["cost"], error)
    return (1, error, result["cost"])


def _result(offsets, path, frame_bits, frame_costs, frame_worst, frame_mean, config):
    path = np.asarray(path, dtype=np.int32)
    selected = offsets[path]
    transition = config.transition_weight * (offsets[:, None] - offsets[None, :]) ** 2
    transition_cost = (transition[path[:-1], path[1:]].sum() if len(path) > 1 else 0.0)
    return {
        "path": path.copy(),
        "selected": selected.copy(),
        "digest": _digest(selected),
        "frame_bits": np.array(frame_bits, dtype=np.float64, copy=True),
        "frame_costs": np.array(frame_costs, dtype=np.float64, copy=True),
        "frame_worst": np.array(frame_worst, dtype=np.float64, copy=True),
        "frame_mean": np.array(frame_mean, dtype=np.float64, copy=True),
        "bits": float(np.sum(frame_bits)),
        "cost": float(np.sum(frame_costs) + transition_cost),
        "worst": float(np.max(frame_worst)),
        "mean": float(np.mean(frame_mean)),
    }


def _summary(result, duration):
    return {
        "offsets_sha256": result["digest"],
        "bits": result["bits"],
        "kbps": result["bits"] / duration / 1000,
        "cost": result["cost"],
        "worst_exposure_db": result["worst"],
        "mean_exposure_db": result["mean"],
    }


def search(offsets, bits, costs, worst, mean, target_bits, duration, config,
           analyze_path, optimize):
    """Return the best exactly measured path within the configured evaluation budget.

    ``analyze_path(selected_offsets)`` returns per-frame bits/costs/worst/mean from a complete
    causal analysis. ``optimize`` is twopass.optimize_offsets, injected to keep this module
    independently testable. Only new whole-signal analyses count against path_max_evaluations;
    constant paths already measured by the initial candidate grid and cache hits are free.
    """
    frames = bits.shape[1]
    transition = config.transition_weight * (offsets[:, None] - offsets[None, :]) ** 2
    cache = {}
    history = []
    analysis_calls = 0
    cache_hits = 0
    dp_solutions = 0
    rate_refinements = 0
    refinement_exhausted = False

    def key(result):
        return _key(result, target_bits, config.rate_tolerance)

    # The initial global-offset analyses are already exact full-path measurements.
    for candidate in range(len(offsets)):
        path = np.full(frames, candidate, dtype=np.int32)
        result = _result(offsets, path, bits[candidate], costs[candidate],
                         worst[candidate], mean[candidate], config)
        result["origin"] = "constant"
        cache[result["digest"]] = result
    incumbent = min(cache.values(), key=key)
    initial_incumbent = {field: incumbent[field] for field in ("digest", "origin", "bits", "cost")}

    def evaluate(path, origin, round_index, frame=None, previous=None, predicted=None,
                 promote=False):
        nonlocal analysis_calls, cache_hits, incumbent
        selected = offsets[path]
        digest = _digest(selected)
        cached = digest in cache
        if cached:
            cache_hits += 1
            result = cache[digest]
        elif analysis_calls >= config.path_max_evaluations:
            return None
        else:
            actual = analyze_path(selected)
            if len(actual) != 4:
                raise ValueError("path analysis must return bits, costs, worst and mean")
            actual_bits, actual_costs, actual_worst, actual_mean = (
                np.asarray(value, dtype=np.float64) for value in actual)
            for name, value in (("bits", actual_bits), ("costs", actual_costs),
                                ("worst", actual_worst), ("mean", actual_mean)):
                if value.shape != (frames,) or not np.all(np.isfinite(value)):
                    raise ValueError(f"invalid path analysis {name}")
            if np.any(actual_bits < 0) or np.any(actual_costs < 0):
                raise ValueError("path analysis bits and costs must be nonnegative")
            result = _result(offsets, path, actual_bits, actual_costs,
                             actual_worst, actual_mean, config)
            result["origin"] = origin
            cache[digest] = result
            analysis_calls += 1
        entry = _summary(result, duration)
        entry.update({
            "event": "evaluation",
            "origin": origin,
            "round": round_index,
            "frame": None if frame is None else int(frame),
            "from_offset_db": (float(previous["selected"][frame])
                               if previous is not None and frame is not None else None),
            "to_offset_db": (float(selected[frame]) if frame is not None else None),
            "predicted_bits": None if predicted is None else float(predicted["predicted_bits"]),
            "predicted_cost": None if predicted is None else float(predicted["cost"]),
            "cache_hit": cached,
            "accepted": False,
            "selected_proposal": False,
        })
        history.append(entry)
        result["history_index"] = len(history) - 1
        if promote and key(result) < key(incumbent):
            entry["promoted_from"] = incumbent["digest"]
            entry["promoted_from_origin"] = incumbent["origin"]
            incumbent = result
            entry["accepted"] = True
        entry["incumbent_after"] = incumbent["digest"]
        entry["incumbent_origin_after"] = incumbent["origin"]
        return result

    # Multi-start DP: exact evaluation, rather than table predictions, chooses the incumbent.
    transition_values = []
    for value in (config.transition_weight, 0.0, max(0.2, 4 * config.transition_weight)):
        if value not in transition_values:
            transition_values.append(value)
    for value in transition_values:
        start_config = replace(config, transition_weight=value)
        path, info = optimize(offsets, bits, costs, target_bits, start_config)
        dp_solutions += info["solutions_evaluated"]
        rate_refinements += info["rate_refinements"]
        refinement_exhausted = refinement_exhausted or info["rate_refinement_exhausted"]
        evaluate(path, "dp_start", 0, predicted=info, promote=True)

    converged = False
    stop_reason = "evaluation_cap" if analysis_calls >= config.path_max_evaluations else "iteration_cap"
    iterations_completed = 0
    rounds_started = 0
    for round_index in range(1, config.path_iterations + 1):
        rounds_started = round_index
        round_complete = True
        best_proposal = None
        # The final padding frame has no following source frame; do not spend local probes on it.
        eligible = np.arange(max(0, frames - 1))
        order = sorted(eligible, key=lambda t: (-incumbent["frame_costs"][t], int(t)))
        for frame in order[:config.path_probe_frames]:
            frame = int(frame)
            current = int(incumbent["path"][frame])
            delta = costs[:, frame] - costs[current, frame]
            if frame:
                previous = int(incumbent["path"][frame - 1])
                delta = delta + transition[previous, :] - transition[previous, current]
            if frame + 1 < frames:
                following = int(incumbent["path"][frame + 1])
                delta = delta + transition[:, following] - transition[current, following]
            for candidate in np.argsort(delta, kind="stable"):
                candidate = int(candidate)
                if candidate == current:
                    continue
                proposal = incumbent["path"].copy()
                proposal[frame] = candidate
                result = evaluate(proposal, "single_frame", round_index,
                                  frame=frame, previous=incumbent)
                if result is None:
                    round_complete = False
                    stop_reason = "evaluation_cap"
                    break
                if best_proposal is None or key(result) < key(best_proposal):
                    best_proposal = result
            if not round_complete:
                break

        if best_proposal is not None and key(best_proposal) < key(incumbent):
            previous_incumbent = incumbent
            incumbent = best_proposal
            if "history_index" in incumbent:
                history[incumbent["history_index"]]["selected_proposal"] = True
            promotion = _summary(incumbent, duration)
            promotion.update({
                "event": "round_promotion",
                "origin": "round_promotion",
                "round": round_index,
                "frame": None,
                "from_offset_db": None,
                "to_offset_db": None,
                "predicted_bits": None,
                "predicted_cost": None,
                "cache_hit": None,
                "accepted": True,
                "selected_proposal": False,
                "incumbent_after": incumbent["digest"],
                "incumbent_origin_after": incumbent["origin"],
                "promoted_from": previous_incumbent["digest"],
                "promoted_from_origin": previous_incumbent["origin"],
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

    if not converged and analysis_calls >= config.path_max_evaluations:
        stop_reason = "evaluation_cap"
    return {
        "path": incumbent["path"].copy(),
        "incumbent": incumbent,
        "history": history,
        "analysis_calls": analysis_calls,
        "cache_hits": cache_hits,
        "unique_measured_paths": len(cache),
        "initial_incumbent": initial_incumbent,
        "iterations_completed": iterations_completed,
        "rounds_started": rounds_started,
        "converged": converged,
        "stop_reason": stop_reason,
        "dp_solutions_evaluated": dp_solutions,
        "rate_refinements": rate_refinements,
        "rate_refinement_exhausted": refinement_exhausted,
    }
