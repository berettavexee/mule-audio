"""Experimental offline two-pass encoder: neutral legacy path, DP and stream compatibility."""
import hashlib
import json
import os
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from mule import native, oggfile, params as E, twopass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def signal(seconds=0.25):
    rng = np.random.default_rng(123)
    n = int(44100 * seconds)
    t = np.arange(n) / 44100
    sweep = np.sin(2 * np.pi * (200 * t + 2000 * t * t))
    x = np.stack((0.2 * sweep + 0.05 * rng.standard_normal(n),
                  0.2 * np.sin(2 * np.pi * 440 * t) + 0.05 * rng.standard_normal(n)), axis=1)
    if n > 2000:
        x[1000:1100] += 0.3
    return np.clip(x, -0.95, 0.95)


def decode(data):
    packets = [p for p, _ in oggfile.packets(data)]
    decoder = native.Decoder(packets[0])
    return np.concatenate([decoder.packet(p) for p in packets[2:]]), packets


def test_zero_offset_preserves_ogg_ops_and_legacy_trace():
    x = signal(0.1)
    frames = (len(x) + 1023) // 1024 + 1
    for params in (E.Params(q_db=-9), E.for_bitrate(128)):
        expected, expected_bytes = native.c_encode(x, params)
        actual, actual_bytes = native.c_encode(x, params, qoffset=np.zeros(frames))
        assert actual == expected and actual_bytes == expected_bytes
        ops = native.c_ops(x, params)
        model, val, starts, bits, trace = native.c_analyze(x, params, np.zeros(frames))
        assert np.array_equal(model, ops[0])
        assert np.array_equal(val, ops[1])
        assert np.array_equal(starts, ops[2])
        assert bits.shape == (frames,) and np.all(np.isfinite(bits)) and np.all(bits >= 0)
        legacy_trace = native.c_trace(x, params)[3]
        assert np.array_equal(trace[trace[:, 0] != 3], legacy_trace)
        assert np.any(trace[:, 0] == 3)


def test_default_path_matches_parent_commit_goldens():
    path = os.path.join(ROOT, "tests", "vectors", "two-pass-parent.json")
    golden = json.load(open(path, encoding="utf-8"))
    assert golden["parent_commit"] == "6c1d70dd36dbf63f6942f5eefecb35e50ff3faca"

    def digest(value):
        return hashlib.sha256(np.ascontiguousarray(value).tobytes()).hexdigest()

    for name, expected in golden["cases"].items():
        x = signal(expected["seconds"])
        params = E.for_bitrate(128) if "bitrate" in name else E.Params(q_db=-9)
        data, audio_bytes = native.c_encode(x, params)
        model, val, starts, trace = native.c_trace(x, params)
        assert hashlib.sha256(data).hexdigest() == expected["ogg_sha256"], name
        assert audio_bytes == expected["audio_bytes"], name
        assert digest(model) == expected["model_sha256"], name
        assert digest(val) == expected["val_sha256"], name
        assert digest(starts) == expected["frame_start_sha256"], name
        assert digest(trace) == expected["legacy_trace_sha256"], name
        assert len(trace) == expected["trace_records"], name
        packets = [p for p, _ in oggfile.packets(data)]
        assert sum(bool(p[0] & 1) for p in packets[2:]) == expected["keyframes"], name
        short_frames = len(set(trace[(trace[:, 0] == 2) & (trace[:, 4] == 1), 2].tolist()))
        assert short_frames == expected["short_frames"] > 0, name
        if expected["seconds"] > 1:
            assert expected["keyframes"] >= 2

        offsets = np.zeros(expected["frames"])
        qdata, qbytes = native.c_encode(x, params, qoffset=offsets)
        assert qdata == data and qbytes == audio_bytes, name
        analyzed = native.c_analyze(x, params, offsets)
        assert digest(analyzed[0]) == expected["model_sha256"], name
        assert digest(analyzed[1]) == expected["val_sha256"], name
        assert digest(analyzed[2]) == expected["frame_start_sha256"], name
        assert digest(analyzed[4][analyzed[4][:, 0] != 3]) == expected["legacy_trace_sha256"], name


def test_pre_pathsearch_default_golden():
    path = os.path.join(ROOT, "tests", "vectors", "two-pass-default.json")
    golden = json.load(open(path, encoding="utf-8"))
    assert golden["target_association"] == "target * 1000 * len(x) / 44100"
    for name, expected in golden["cases"].items():
        x = np.array(expected["samples"]) if name == "tiny" else signal(0.1)
        config = twopass.TwoPassConfig(target_kbps=128, range_db=1, step_db=1,
                                       lambda_iterations=4, path_iterations=0)
        data, audio_bytes, report = twopass.encode(x, E.for_bitrate(128), config=config)
        assert hashlib.sha256(data).hexdigest() == expected["ogg_sha256"], name
        assert audio_bytes == expected["audio_bytes"], name
        assert report["selected_offsets_db"] == expected["selected_offsets_db"], name
        assert report["target_ideal_bits"] == expected["target_ideal_bits"], name
        assert report["target_ideal_bits"] == 128 * 1000 * len(x) / 44100, name
        assert report["predicted_bits"] == expected["predicted_bits"], name
        assert report["reanalysis"]["bits"] == expected["reanalysis_bits"], name
        assert report["actual_kbps"] == expected["actual_kbps"], name
        assert report["dp_cost"] == expected["dp_cost"], name
        assert report["rate_weight"] == expected["rate_weight"], name
        assert report["rate_weight_start"] == expected["rate_weight_start"], name
        assert report["predicted_bits_scope"] == "candidate_table"
        assert report["path_analysis_calls"] == 0 and report["path_history"] == []


def test_kind3_uses_signed_decoder_reconstruction():
    x = signal(0.5)
    for params in (E.Params(q_db=-9), E.for_bitrate(128)):
        trace = native.c_analyze(x, params)[4]
        bands = {(int(r[2]), int(r[3]), int(r[4]), int(r[5]), int(r[8])): r
                 for r in trace if r[0] == 2}
        signed_diffs, legacy_diffs, opposite = [], [], 0
        for i, record in enumerate(trace):
            if record[0] != 3:
                continue
            j = i - 1
            coefficients = []
            while j >= 0 and trace[j, 0] == 0:
                coefficients.append(trace[j])
                j -= 1
            key = (int(record[2]), int(record[3]), int(record[4]), int(record[5]), int(record[8]))
            band = bands[key]
            q, allocation, n = int(band[11]), int(record[6]), int(record[11])
            mask = 10 ** (int(band[9]) / 1000)
            unit = 2 ** ((q - allocation + 5) / 4)
            # Kind 0 stores round(256*x) and the signed TCQ level. Reconstruct the band's
            # error independently, including the decoder's sign, from those traced values.
            xt = np.array([c[17] / 256 for c in coefficients])
            k = np.array([c[16] for c in coefficients], dtype=float)
            signed = 1000 * np.log10(unit ** 2 * np.sum((xt - k) ** 2) / (mask * n) + 1e-30)
            legacy = 1000 * np.log10(unit ** 2 * np.sum((np.abs(xt) - np.abs(k)) ** 2) /
                                     (mask * n) + 1e-30)
            signed_diffs.append(abs(signed - record[9]))
            legacy_diffs.append(abs(legacy - record[9]))
            opposite += int(np.any(xt * k < 0))
        assert opposite > 0
        # Trace x/mask values are rounded, hence the 1 dB tolerance. The old magnitude-only
        # calculation differs by several dB on opposite-sign bands and fails this check.
        assert max(signed_diffs) < 100
        assert max(legacy_diffs) > 200


def test_analysis_and_offset_validation():
    x = signal(0.05)
    with pytest.raises(ValueError, match="rd_lambda"):
        native.c_analyze(x, E.Params(rd_lambda=0))
    with pytest.raises(ValueError, match="qoffset"):
        native.c_encode(x, E.Params(), qoffset=np.zeros(1))
    frames = (len(x) + 1023) // 1024 + 1
    for bad in (np.full(frames, np.nan), np.full(frames, np.inf)):
        with pytest.raises(ValueError, match="finite"):
            native.c_encode(x, E.Params(), qoffset=bad)
        with pytest.raises(ValueError, match="finite"):
            native.c_analyze(x, E.Params(), bad)


def test_frame_exposure_uses_error_mask_and_softplus_db():
    trace = np.zeros((3, 20), dtype=np.int32)
    trace[0, :11] = [2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1000]  # zero-bit: +10 dB over mask
    trace[1, :10] = [3, 0, 0, 0, 0, 0, 1, 0, 0, 500]     # coded TCQ error: +5 dB
    trace[2, :10] = [3, 0, 1, 0, 0, 0, 1, 0, 0, -100]    # next frame: -1 dB
    config = twopass.TwoPassConfig(mean_weight=1, worst_weight=1, margin_db=0)
    cost, worst, mean = twopass.frame_exposure(trace, 2, config)
    assert np.allclose(cost, [107.50428835373958, 0.41139457238498756])
    assert np.allclose(worst, [10, -1])
    assert np.allclose(mean, [7.5, -1])


def test_frame_exposure_remains_monotone_below_margin():
    trace = np.zeros((2, 20), dtype=np.int32)
    trace[0, :11] = [2, 0, 0, 0, 0, 0, 0, 0, 0, 0, -300]
    trace[1, :11] = [2, 0, 1, 0, 0, 0, 0, 0, 0, 0, -200]
    config = twopass.TwoPassConfig(mean_weight=0, worst_weight=1, margin_db=0)
    cost, worst, _mean = twopass.frame_exposure(trace, 2, config)
    assert np.allclose(worst, [-3, -2])
    assert cost[0] < cost[1]


def test_dp_targets_rate_with_different_frame_costs():
    config = twopass.TwoPassConfig(transition_weight=0, lambda_iterations=12)
    path, info = twopass.optimize_offsets(
        np.array([0.0, 1.0]), np.array([[120.0, 120.0], [80.0, 80.0]]),
        np.array([[0.0, 0.0], [4.0, 10.0]]), 200.0, config)
    assert info["predicted_bits"] == 200
    assert set(path) == {0, 1}


def test_dp_refinement_visits_intermediate_rate_when_costs_tie():
    config = twopass.TwoPassConfig(transition_weight=0.05, lambda_iterations=8)
    offsets = np.array([-2.0, -1.0, 0.0, 1.0, 2.0])
    rates = np.array([138.0, 130.0, 122.0, 114.0, 106.0])
    bits = np.repeat(rates[:, None], 2, axis=1) * 1000
    costs = np.zeros_like(bits)
    path, info = twopass.optimize_offsets(offsets, bits, costs, 126.0 * 2000, config)
    assert info["predicted_bits"] == 126.0 * 2000
    assert set(path) == {1, 2}
    assert info["rate_refinements"] > 0
    assert info["rate_refinements_selected"] > 0
    assert info["rate_weight"] is None and info["rate_weight_start"] is None
    assert info["rate_target_met"] and info["cost"] == 0.05


def test_dp_unrefined_manual_baseline_has_no_lambda():
    config = twopass.TwoPassConfig(transition_weight=0, rate_tolerance=0.05, lambda_iterations=4)
    path, info = twopass.optimize_offsets(
        np.array([-1.0, 0.0, 1.0]), np.array([[90.0], [100.0], [110.0]]),
        np.array([[0.0], [5.0], [0.0]]), 100.0, config)
    assert np.array_equal(path, [1])
    assert info["predicted_bits"] == 100 and info["rate_refinements_selected"] == 0
    assert info["rate_weight"] is None and info["rate_weight_start"] is None


def test_dp_prefers_lower_cost_inside_rate_tolerance():
    config = twopass.TwoPassConfig(transition_weight=0, rate_tolerance=0.05, lambda_iterations=4)
    path, info = twopass.optimize_offsets(
        np.array([-1.0, 0.0, 1.0]), np.array([[98.0], [100.0], [102.0]]),
        np.array([[1.0], [5.0], [2.0]]), 100.0, config)
    assert np.array_equal(path, [0])
    assert info["predicted_bits"] == 98.0


def test_dp_transition_penalty_suppresses_alternation():
    offsets = np.array([-1.0, 1.0])
    bits = np.full((2, 3), 100.0)
    costs = np.array([[0.0, 10.0, 0.0], [10.0, 0.0, 10.0]])
    free = twopass.TwoPassConfig(transition_weight=0, lambda_iterations=2)
    path, _ = twopass.optimize_offsets(offsets, bits, costs, 300.0, free)
    assert np.array_equal(path, [0, 1, 0])
    smooth = twopass.TwoPassConfig(transition_weight=10, lambda_iterations=2)
    path, _ = twopass.optimize_offsets(offsets, bits, costs, 300.0, smooth)
    assert len(set(path)) == 1


def test_two_pass_encode_is_deterministic_and_decodable():
    x = signal()
    config = twopass.TwoPassConfig(target_kbps=128, range_db=1, step_db=1, lambda_iterations=4)
    params = E.for_bitrate(128)
    first, first_bytes, report = twopass.encode(x, params, config=config)
    second, second_bytes, second_report = twopass.encode(x, params, config=config)
    assert first == second and first_bytes == second_bytes
    assert report["selected_offsets_db"] == second_report["selected_offsets_db"]
    assert report["status"] == "ok" and report["frames"] == (len(x) + 1023) // 1024 + 1
    assert len(report["selected_offsets_db"]) == report["frames"]
    assert report["actual_audio_bytes"] == first_bytes > 0
    assert np.isfinite(report["actual_kbps"]) and report["actual_kbps"] > 0
    decoded, packets = decode(first)
    assert len(decoded) and packets[0] == oggfile.packets(native.c_encode(x, params)[0])[0][0]


def test_two_pass_empty_and_one_sample():
    config = twopass.TwoPassConfig(range_db=1, step_db=1, lambda_iterations=2)
    data, audio_bytes, report = twopass.encode(np.zeros((0, 2)), E.Params(), config=config)
    assert report["status"] == "empty" and data.startswith(b"OggS")
    assert report["actual_audio_bytes"] == audio_bytes and report["predicted_kbps"] == 0
    data, _bytes, report = twopass.encode(np.zeros((1, 2)), E.Params(), config=config)
    assert report["status"] == "ok" and report["frames"] == 2
    assert any("padding frame" in warning for warning in report["warnings"])
    assert len(decode(data)[0])
    data, _bytes, report = twopass.encode(np.zeros((1024, 2)), E.Params(), config=config)
    assert report["frames"] == 2
    assert any("padding frame" in warning and "may make" in warning
               for warning in report["warnings"])


def test_two_pass_cli_and_report(tmp_path):
    src = tmp_path / "in.wav"
    out = tmp_path / "out.mule"
    report_path = tmp_path / "report.json"
    sf.write(src, signal(0.1), 44100)
    command = [PY, os.path.join(ROOT, "tools", "mule_enc.py"), "--bitrate", "128",
               "--no-replaygain", "--two-pass-worst-case", "--two-pass-range-db", "1",
               "--two-pass-step-db", "1", "--two-pass-path-iterations", "1",
               "--two-pass-path-max-evaluations", "2", "--two-pass-path-probe-frames", "1",
               "--two-pass-report", str(report_path), str(src), str(out)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    report = json.loads(report_path.read_text())
    assert report["status"] == "ok" and report["target_kbps"] == 128
    assert report["algorithm"] == "two-pass-worst-case-v2"
    assert report["path_analysis_calls"] <= 2 and report["path_history"]
    assert report["config"]["path_probe_frames"] == 1
    assert len(decode(out.read_bytes())[0])
    refused = subprocess.run([PY, os.path.join(ROOT, "tools", "mule_enc.py"),
                              "--two-pass-report", str(report_path), str(src), str(out)],
                             capture_output=True, text=True)
    assert refused.returncode != 0 and "requires --two-pass-worst-case" in refused.stderr

    empty_src = tmp_path / "empty.wav"
    empty_out = tmp_path / "empty.mule"
    empty_report = tmp_path / "empty.json"
    sf.write(empty_src, np.zeros((0, 2)), 44100)
    empty = subprocess.run([PY, os.path.join(ROOT, "tools", "mule_enc.py"), "--bitrate", "128",
                            "--no-replaygain", "--two-pass-worst-case", "--two-pass-range-db", "1",
                            "--two-pass-step-db", "1", "--two-pass-report", str(empty_report),
                            str(empty_src), str(empty_out)], capture_output=True, text=True)
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty_report.read_text())["status"] == "empty"
    assert np.all(decode(empty_out.read_bytes())[0] == 0)


def test_two_pass_rejects_non_finite_weights_and_non_integral_iterations():
    x = signal(0.05)
    with pytest.raises(ValueError, match="finite"):
        twopass.encode(x, E.Params(), config=twopass.TwoPassConfig(transition_weight=np.nan))
    with pytest.raises(ValueError, match="integer"):
        twopass.encode(x, E.Params(), config=twopass.TwoPassConfig(lambda_iterations=1.5))
    with pytest.raises(ValueError, match="transition weight"):
        twopass.optimize_offsets(np.array([0.0]), np.array([[1.0]]), np.array([[0.0]]), 1.0,
                                 twopass.TwoPassConfig(transition_weight=np.nan))
    with pytest.raises(ValueError, match="finite"):
        twopass.optimize_offsets(np.array([np.nan]), np.array([[1.0]]), np.array([[0.0]]), 1.0,
                                 twopass.TwoPassConfig())
