from dataclasses import replace
import json
import os
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from mule import native, oggfile, params as E, stereo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def signal(seconds=0.1):
    rng = np.random.default_rng(123)
    n = int(44100 * seconds)
    t = np.arange(n) / 44100
    sweep = np.sin(2 * np.pi * (200 * t + 2000 * t * t))
    x = np.stack((0.2 * sweep + 0.05 * rng.standard_normal(n),
                  0.2 * np.sin(2 * np.pi * 440 * t) + 0.05 * rng.standard_normal(n)), axis=1)
    if n > 2000:
        x[1000:1100] += 0.3
    return np.clip(x, -0.95, 0.95)


def frames(x):
    return (len(x) + 1023) // 1024 + 1


def decode(data):
    packets = [p for p, _ in oggfile.packets(data)]
    decoder = native.Decoder(packets[0])
    return np.concatenate([decoder.packet(p) for p in packets[2:]])


def test_zero_channel_offsets_and_auto_mode_preserve_legacy():
    x = signal()
    t = frames(x)
    for params in (E.Params(q_db=-9), E.for_bitrate(128)):
        expected, expected_bytes = native.c_encode(x, params)
        actual, actual_bytes = native.c_encode(
            x, params, qoffset=np.zeros((t, 2)), stereo_mode=np.zeros(t, dtype=np.uint8))
        assert actual == expected and actual_bytes == expected_bytes
        legacy = native.c_analyze(x, params, np.zeros(t))
        analyzed = native.c_analyze(x, params, np.zeros((t, 2)),
                                    stereo_mode=np.zeros(t, dtype=np.uint8))
        for a, b in zip(legacy, analyzed):
            assert np.array_equal(a, b)


def test_forced_modes_match_independent_forced_params():
    x = signal()
    t = frames(x)
    params = E.Params(q_db=-9)
    for mode, name in ((1, "lr"), (2, "ms")):
        forced = replace(params, stereo=name)
        expected, expected_bytes = native.c_encode(x, forced)
        actual, actual_bytes = native.c_encode(
            x, params, qoffset=np.zeros((t, 2)), stereo_mode=np.full(t, mode, dtype=np.uint8))
        assert actual == expected and actual_bytes == expected_bytes
        legacy = native.c_analyze(x, forced, np.zeros(t))
        analyzed = native.c_analyze(x, params, np.zeros((t, 2)),
                                    stereo_mode=np.full(t, mode, dtype=np.uint8))
        for a, b in zip(legacy, analyzed):
            assert np.array_equal(a, b)


def test_independent_channel_offsets_are_deterministic_and_decodable():
    x = signal()
    t = frames(x)
    params = E.Params(q_db=-9)
    q = np.zeros((t, 2))
    q[:, 0] = -1.0
    q[:, 1] = 1.0
    mode = (np.arange(t) % 3).astype(np.uint8)
    first, first_bytes = native.c_encode(x, params, qoffset=q, stereo_mode=mode)
    second, second_bytes = native.c_encode(x, params, qoffset=q, stereo_mode=mode)
    assert first == second and first_bytes == second_bytes
    assert len(decode(first)) and np.all(np.isfinite(decode(first)))
    reversed_data, _ = native.c_encode(x, params, qoffset=q[:, ::-1], stereo_mode=mode)
    assert first != reversed_data
    _m, _v, _s, bits, _tr = native.c_analyze(x, params, q, stereo_mode=mode)
    _m2, _v2, _s2, reversed_bits, _tr2 = native.c_analyze(x, params, q[:, ::-1], stereo_mode=mode)
    assert bits.shape == (t,) and not np.allclose(bits, reversed_bits)


def test_stereo_offset_and_mode_validation():
    x = signal(0.05)
    t = frames(x)
    params = E.Params()
    for bad in (np.zeros((t - 1, 2)), np.zeros((t, 3)), np.full((t, 2), np.nan),
                np.full((t, 2), np.inf)):
        with pytest.raises(ValueError, match="qoffset"):
            native.c_encode(x, params, qoffset=bad)
        with pytest.raises(ValueError, match="qoffset"):
            native.c_analyze(x, params, bad)
    for bad in (np.zeros(t - 1, dtype=np.uint8), np.full(t, 3, dtype=np.uint8),
                np.full(t, -1), np.full(t, 0.5), np.full(t, 256),
                np.full(t, 257), np.full(t, -256)):
        with pytest.raises(ValueError, match="stereo_mode"):
            native.c_encode(x, params, stereo_mode=bad)
        with pytest.raises(ValueError, match="stereo_mode"):
            native.c_analyze(x, params, stereo_mode=bad)


def assert_history_replay(report):
    current = report["initial_incumbent"]["digest"]
    for entry in report["history"]:
        if entry["accepted"]:
            assert entry["promoted_from"] == current
            current = entry["incumbent_after"]
        else:
            assert entry["incumbent_after"] == current
    mode = np.asarray(report["selected_mode"], dtype=np.uint8)
    q = np.asarray(report["selected_qoffset_db"], dtype=np.float64)
    assert current == stereo._digest(mode, q)


def test_window_optimizer_budget_determinism_and_history():
    rng = np.random.default_rng(5)
    t = np.arange(256) / 44100
    x = np.stack((0.2 * np.sin(2 * np.pi * 440 * t) + 0.02 * rng.standard_normal(256),
                  0.2 * np.sin(2 * np.pi * 880 * t) + 0.02 * rng.standard_normal(256)), axis=1)
    config = stereo.StereoConfig(target_kbps=128, range_db=1, step_db=1,
                                 rounds=2, max_evaluations=20, probe_windows=1, window=2)
    first, first_bytes, report = stereo.optimize(x, E.for_bitrate(128), config=config)
    second, second_bytes, second_report = stereo.optimize(x, E.for_bitrate(128), config=config)
    assert first == second and first_bytes == second_bytes
    assert report["selected_mode"] == second_report["selected_mode"]
    assert report["history"] == second_report["history"]
    assert report["analysis_calls"] <= 20 and report["unique_measured_paths"] <= 20
    assert report["predicted_bits_scope"] == "full_path_analysis"
    assert len(decode(first)) and np.all(np.isfinite(decode(first)))
    assert_history_replay(report)
    mode = np.asarray(report["selected_mode"])
    q = np.asarray(report["selected_qoffset_db"])
    assert mode.shape == (report["frames"],) and np.all(mode <= 2)
    assert q.shape == (report["frames"], 2) and np.all(np.abs(q) <= 1)
    effective_window = min(config.window, report["frames"] - 1)
    for entry in report["history"]:
        if entry["origin"] == "window":
            assert entry["window_start"] + effective_window <= report["frames"] - 1


def test_initial_only_and_validation():
    x = signal(0.05)
    config = stereo.StereoConfig(target_kbps=128, range_db=1, step_db=1,
                                 rounds=0, max_evaluations=5)
    _data, _bytes, report = stereo.optimize(x, E.for_bitrate(128), config=config)
    assert report["analysis_calls"] == 5 and report["rounds_started"] == 0
    assert report["converged"] is None and report["stop_reason"] == "initial_only"
    assert_history_replay(report)
    for changes, message in (
        ({"rounds": -1}, "rounds"),
        ({"max_evaluations": 0}, "max_evaluations"),
        ({"probe_windows": 0}, "probe_windows"),
        ({"window": 0}, "window"),
        ({"channel_weight": 1.5}, "channel_weight"),
        ({"range_db": 1.5, "step_db": 1.0}, "range_db/step_db"),
    ):
        values = dict(target_kbps=128, range_db=1, step_db=1)
        values.update(changes)
        with pytest.raises(ValueError, match=message):
            stereo._validate(x, E.Params(), stereo.StereoConfig(**values))


def test_window_amortizes_transition_boundaries():
    config = stereo.StereoConfig(transition_weight=0.05, mode_transition_weight=0.05)
    frames = 5
    mode = np.zeros(frames, dtype=np.uint8)
    isolated = np.zeros((frames, 2))
    isolated[2, 0] = 1
    windowed = np.zeros((frames, 2))
    windowed[1:4, 0] = 1
    bits = np.zeros(frames)
    costs = np.zeros((frames, 2))
    worst = np.zeros((frames, 2))
    mean = np.zeros((frames, 2))
    first = stereo._result(mode, isolated, bits, costs, worst, mean, config)
    second = stereo._result(mode, windowed, bits, costs, worst, mean, config)
    assert first["transition_cost"] == second["transition_cost"] == 0.1
    assert second["transition_cost"] / 3 < first["transition_cost"]


def test_channel_weight_exposure_summary():
    mode = np.zeros(2, dtype=np.uint8)
    q = np.zeros((2, 2))
    bits = np.zeros(2)
    costs = np.zeros((2, 2))
    worst = np.array([[10.0, -10.0], [10.0, -10.0]])
    mean = worst.copy()
    for weight, expected in ((1.0, 10.0), (0.0, -10.0)):
        result = stereo._result(mode, q, bits, costs, worst, mean,
                                stereo.StereoConfig(channel_weight=weight))
        assert result["worst"] == expected and result["mean"] == expected
        assert result["channel_worst"] == [10.0, -10.0]
        assert result["channel_mean"] == [10.0, -10.0]


def test_stereo_cli_and_report(tmp_path):
    src = tmp_path / "in.wav"
    out = tmp_path / "out.mule"
    report_path = tmp_path / "stereo.json"
    sf.write(src, signal(0.05), 44100)
    command = [PY, os.path.join(ROOT, "tools", "mule_enc.py"), "--bitrate", "128",
               "--no-replaygain", "--stereo-optimize", "--stereo-range-db", "1",
               "--stereo-step-db", "1", "--stereo-rounds", "1",
               "--stereo-max-evaluations", "8", "--stereo-probe-windows", "1",
               "--stereo-window", "2", "--stereo-report", str(report_path), str(src), str(out)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    report = json.loads(report_path.read_text())
    assert report["algorithm"] == "stereo-window-exact-v1"
    assert report["analysis_calls"] <= 8 and report["history"]
    assert len(decode(out.read_bytes()))
    assert_history_replay(report)

    refused = subprocess.run([PY, os.path.join(ROOT, "tools", "mule_enc.py"),
                              "--stereo-report", str(report_path), str(src), str(out)],
                             capture_output=True, text=True)
    assert refused.returncode != 0 and "requires --stereo-optimize" in refused.stderr
    exclusive = subprocess.run([PY, os.path.join(ROOT, "tools", "mule_enc.py"),
                                "--stereo-optimize", "--two-pass-worst-case", str(src), str(out)],
                               capture_output=True, text=True)
    assert exclusive.returncode != 0 and "mutually exclusive" in exclusive.stderr
