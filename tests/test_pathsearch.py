import numpy as np
import pytest

from mule import native, params as E, pathsearch, twopass


def config(**changes):
    values = dict(target_kbps=128, range_db=1, step_db=1, transition_weight=0.0,
                  rate_tolerance=0.02, lambda_iterations=2, reanalyze=False,
                  path_iterations=1, path_max_evaluations=3, path_probe_frames=1)
    values.update(changes)
    return twopass.TwoPassConfig(**values)


def tables():
    offsets = np.array([0.0, 1.0])
    bits = np.array([[100.0, 100.0, 100.0], [90.0, 90.0, 90.0]])
    costs = np.array([[5.0, 5.0, 5.0], [10.0, 10.0, 10.0]])
    return offsets, bits, costs, costs.copy(), costs.copy()


def dp_info():
    return {"predicted_bits": 300.0, "cost": 15.0, "solutions_evaluated": 1,
            "rate_refinements": 0, "rate_refinement_exhausted": False}


def zero_dp(offsets, bits, costs, target_bits, config):
    return np.zeros(bits.shape[1], dtype=np.int32), dp_info()


def assert_history_replay(result):
    current = result["initial_incumbent"]["digest"]
    for entry in result["history"]:
        if entry["accepted"]:
            assert entry["promoted_from"] == current
            current = entry["incumbent_after"]
        else:
            assert entry["incumbent_after"] == current
    assert current == result["incumbent"]["digest"]


def test_exact_proposals_capture_suffix_and_keep_best_measured_path():
    offsets, bits, costs, worst, mean = tables()
    measurements = {
        (1, 0, 0): (np.array([90.0, 110.0, 100.0]), np.array([1.0, 1.0, 1.0])),
        (0, 1, 0): (np.array([100.0, 90.0, 110.0]), np.array([20.0, 20.0, 20.0])),
    }
    calls = []

    def analyze(selected):
        key = tuple(selected.astype(int))
        calls.append(key)
        frame_bits, frame_costs = measurements[key]
        return frame_bits, frame_costs, frame_costs.copy(), frame_costs.copy()

    result = pathsearch.search(offsets, bits, costs, worst, mean, 300.0, 1.0,
                               config(path_max_evaluations=2, path_probe_frames=2),
                               analyze, zero_dp)
    assert result["path"].tolist() == [1, 0, 0]
    assert result["incumbent"]["frame_bits"].tolist() == [90.0, 110.0, 100.0]
    assert result["incumbent"]["bits"] == 300 and result["incumbent"]["cost"] == 3
    assert result["analysis_calls"] == 2 and result["stop_reason"] == "evaluation_cap"
    assert result["rounds_started"] == 1 and result["iterations_completed"] == 1
    assert not result["converged"]
    assert calls == [(1, 0, 0), (0, 1, 0)]
    proposals = [entry for entry in result["history"] if entry["origin"] == "single_frame"]
    assert [entry["frame"] for entry in proposals] == [0, 1]  # final padding frame is not probed
    assert [entry["selected_proposal"] for entry in proposals] == [True, False]
    assert [entry["accepted"] for entry in proposals] == [False, False]
    assert result["history"][-1]["event"] == "round_promotion"
    assert result["history"][-1]["accepted"]
    assert_history_replay(result)


def test_no_measured_improvement_converges_to_incumbent():
    offsets, bits, costs, worst, mean = tables()

    def analyze(selected):
        assert selected.tolist() == [1, 0, 0]
        frame_bits = np.array([90.0, 110.0, 100.0])
        frame_costs = np.array([20.0, 20.0, 20.0])
        return frame_bits, frame_costs, frame_costs.copy(), frame_costs.copy()

    result = pathsearch.search(offsets, bits, costs, worst, mean, 300.0, 1.0,
                               config(), analyze, zero_dp)
    assert result["path"].tolist() == [0, 0, 0]
    assert result["incumbent"]["cost"] == 15
    assert result["converged"]
    assert result["stop_reason"] == "no_improvement_in_probed_neighborhood"
    assert not any(entry["accepted"] for entry in result["history"])
    assert_history_replay(result)


def test_measured_key_ordering():
    feasible = {"bits": 100.0, "cost": 50.0}
    nonfeasible = {"bits": 122.0, "cost": 0.0}
    assert pathsearch._key(feasible, 100.0, 0.02) < pathsearch._key(nonfeasible, 100.0, 0.02)
    assert (pathsearch._key({"bits": 101.0, "cost": 1.0}, 100.0, 0.02) <
            pathsearch._key({"bits": 100.0, "cost": 2.0}, 100.0, 0.02))
    assert (pathsearch._key({"bits": 122.0, "cost": 99.0}, 100.0, 0.02) <
            pathsearch._key({"bits": 130.0, "cost": 0.0}, 100.0, 0.02))


def test_suffix_rate_error_rejects_otherwise_attractive_proposal():
    offsets, bits, costs, worst, mean = tables()
    bits[1] = [98.0, 99.0, 99.0]  # table prediction for [1,0,0]: 298 bits, inside tolerance

    def analyze(selected):
        assert selected.tolist() == [1, 0, 0]
        frame_bits = np.array([98.0, 110.0, 100.0])  # actual suffix makes 308 bits, outside
        frame_costs = np.array([1.0, 1.0, 1.0])
        return frame_bits, frame_costs, frame_costs.copy(), frame_costs.copy()

    result = pathsearch.search(offsets, bits, costs, worst, mean, 300.0, 1.0,
                               config(), analyze, zero_dp)
    assert result["path"].tolist() == [0, 0, 0]
    assert result["converged"] and result["incumbent"]["bits"] == 300


def test_dp_promotion_initial_incumbent_and_free_cache_at_cap():
    offsets, bits, costs, worst, mean = tables()

    def nonconstant_dp(offsets, bits, costs, target_bits, config):
        return np.array([1, 0, 0], dtype=np.int32), dp_info()

    def analyze(selected):
        assert selected.tolist() == [1, 0, 0]
        frame_bits = np.array([90.0, 110.0, 100.0])
        frame_costs = np.array([1.0, 1.0, 1.0])
        return frame_bits, frame_costs, frame_costs.copy(), frame_costs.copy()

    result = pathsearch.search(offsets, bits, costs, worst, mean, 300.0, 1.0,
                               config(path_max_evaluations=1), analyze, nonconstant_dp)
    assert result["path"].tolist() == [1, 0, 0]
    assert result["analysis_calls"] == 1 and result["cache_hits"] >= 2
    assert result["initial_incumbent"]["origin"] == "constant"
    assert result["initial_incumbent"]["digest"] != result["incumbent"]["digest"]
    starts = [entry for entry in result["history"] if entry["origin"] == "dp_start"]
    assert starts[0]["accepted"] and not starts[1]["accepted"]
    assert starts[1]["cache_hit"]
    assert starts[0]["incumbent_after"] == result["incumbent"]["digest"]
    assert result["converged"]  # free cached probes still complete the round at the cap
    assert_history_replay(result)


def test_partial_round_is_started_not_completed_and_keeps_best():
    offsets, bits, costs, worst, mean = tables()

    def analyze(selected):
        assert selected.tolist() == [1, 0, 0]
        frame_bits = np.array([90.0, 110.0, 100.0])
        frame_costs = np.array([1.0, 1.0, 1.0])
        return frame_bits, frame_costs, frame_costs.copy(), frame_costs.copy()

    result = pathsearch.search(offsets, bits, costs, worst, mean, 300.0, 1.0,
                               config(path_max_evaluations=1, path_probe_frames=2),
                               analyze, zero_dp)
    assert result["path"].tolist() == [1, 0, 0]
    assert result["rounds_started"] == 1 and result["iterations_completed"] == 0
    assert result["stop_reason"] == "evaluation_cap" and not result["converged"]
    assert_history_replay(result)


def test_invalid_full_path_measurement_is_rejected():
    offsets, bits, costs, worst, mean = tables()

    def nonconstant_dp(offsets, bits, costs, target_bits, config):
        return np.array([1, 0, 0], dtype=np.int32), dp_info()

    def invalid_analysis(selected):
        return (np.array([np.nan, 100.0, 100.0]), np.zeros(3),
                np.zeros(3), np.zeros(3))

    with pytest.raises(ValueError, match="invalid path analysis bits"):
        pathsearch.search(offsets, bits, costs, worst, mean, 300.0, 1.0,
                          config(path_max_evaluations=1), invalid_analysis, nonconstant_dp)


def test_path_configuration_validation():
    x = np.zeros((1, 2))
    with pytest.raises(ValueError, match="path_iterations"):
        twopass._validate(x, E.Params(), config(path_iterations=1.0))
    with pytest.raises(ValueError, match="path_max_evaluations"):
        twopass._validate(x, E.Params(), config(path_max_evaluations=0))
    with pytest.raises(ValueError, match="path_probe_frames"):
        twopass._validate(x, E.Params(), config(path_probe_frames=0))


def test_zero_iterations_never_calls_path_search(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("path search must be disabled at zero iterations")

    monkeypatch.setattr(twopass.pathsearch, "search", refused)
    calls = 0
    real_analyze = native.c_analyze

    def counting_analyze(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_analyze(*args, **kwargs)

    monkeypatch.setattr(native, "c_analyze", counting_analyze)
    rng = np.random.default_rng(4)
    x = rng.standard_normal((128, 2)) * 0.1
    _data, _bytes, report = twopass.encode(x, E.for_bitrate(128), config=config(path_iterations=0))
    assert calls == len(report["candidate_offsets_db"])  # reanalyze=False: no final analysis
    assert report["algorithm"] == "two-pass-worst-case-v1"
    assert report["path_history"] == [] and report["path_converged"] is None


def test_iterative_encode_is_deterministic_and_within_analysis_budget(monkeypatch):
    calls = 0
    real_analyze = native.c_analyze

    def counting_analyze(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_analyze(*args, **kwargs)

    monkeypatch.setattr(native, "c_analyze", counting_analyze)
    rng = np.random.default_rng(5)
    t = np.arange(256) / 44100
    x = np.stack((0.2 * np.sin(2 * np.pi * 440 * t) + 0.02 * rng.standard_normal(256),
                  0.2 * np.sin(2 * np.pi * 880 * t) + 0.02 * rng.standard_normal(256)), axis=1)
    policy = config(path_iterations=1, path_max_evaluations=4, path_probe_frames=2)
    first, first_bytes, report = twopass.encode(x, E.for_bitrate(128), config=policy)
    assert calls == len(report["candidate_offsets_db"]) + report["path_analysis_calls"]
    assert report["path_analysis_calls"] <= 4
    assert report["algorithm"] == "two-pass-worst-case-v2"
    assert report["predicted_bits_scope"] == "full_path_analysis"
    assert report["reanalysis"]["bits"] == report["predicted_bits"]
    assert report["path_history"] and report["path_unique_measured_paths"] >= 3
    assert len(report["selected_offsets_db"]) == report["frames"]

    second, second_bytes, second_report = twopass.encode(x, E.for_bitrate(128), config=policy)
    assert first == second and first_bytes == second_bytes
    assert report["selected_offsets_db"] == second_report["selected_offsets_db"]
    assert report["path_history"] == second_report["path_history"]
