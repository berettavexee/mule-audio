"""Regressions for production/main codecs, file tools and evaluation pipelines."""
import csv
import json
import os
from types import SimpleNamespace
import subprocess
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "py"), os.path.join(ROOT, "tools"), os.path.join(ROOT, "eval")]
from mule import native, oggfile, params as E  # noqa: E402
import campaign  # noqa: E402
import campaign_report  # noqa: E402
import metrics  # noqa: E402
import refcodecs  # noqa: E402

PY = sys.executable
DEC = os.path.join(os.path.dirname(native.LIB), "mule-dec")
GAIN = os.path.join(ROOT, "tools", "mule_gain.py")


def encoded(seconds=0.25):
    t = np.arange(int(44100 * seconds)) / 44100
    x = np.repeat((0.4 * np.sin(2 * np.pi * 997 * t))[:, None], 2, axis=1)
    return native.c_encode(x, E.Params(q_db=-9))[0]


def repair_crc(data, page):
    out = bytearray(data)
    h = memoryview(out)[page["pos"]:page["end"]]
    h[22:26] = b"\0\0\0\0"
    h[22:26] = oggfile.crc(bytes(h)).to_bytes(4, "little")
    return bytes(out)


def run_cli(args):
    return subprocess.run(args, capture_output=True, text=True)


def test_decoder_cli_accepts_valid_stream_and_rejects_crc_damage(tmp_path):
    data = encoded()
    src = tmp_path / "in.mule"
    out = tmp_path / "out.wav"
    src.write_bytes(data)
    result = run_cli([DEC, str(src), str(out)])
    assert result.returncode == 0, result.stderr
    assert out.read_bytes()[:4] == b"RIFF" and out.stat().st_size > 44

    damaged = bytearray(data)
    damaged[-1] ^= 1
    src.write_bytes(damaged)
    out.unlink()
    result = run_cli([DEC, str(src), str(out)])
    assert result.returncode != 0 and "CRC" in result.stderr
    assert not out.exists()


def test_decoder_cli_accepts_large_comment_continuation_pages(tmp_path):
    data, _ = native.c_encode(np.zeros((2048, 2)), E.Params(q_db=-9),
                              [("COMMENT", "x" * 200_000)])
    pages = oggfile.pages(data, strict=True)
    assert any(page["flags"] & 1 and page["granule"] == -1 for page in pages)
    src = tmp_path / "large-comment.mule"
    src.write_bytes(data)
    result = run_cli([DEC, str(src), str(tmp_path / "large-comment.wav")])
    assert result.returncode == 0, result.stderr


def test_decoder_cli_rejects_a_stream_with_its_eos_page_removed(tmp_path):
    rng = np.random.default_rng(19)
    x = 0.2 * rng.standard_normal((44100 * 2, 2))
    data, _ = native.c_encode(x, E.Params(q_db=-9))
    pages = oggfile.pages(data, strict=True)
    assert len(pages) > 3 and pages[-1]["flags"] & 4
    src = tmp_path / "missing-eos.mule"
    src.write_bytes(data[:pages[-1]["pos"]])
    result = run_cli([DEC, str(src), str(tmp_path / "missing-eos.wav")])
    assert result.returncode != 0 and "EOS" in result.stderr


def test_strict_ogg_rejects_sequence_and_continuation_damage_even_with_valid_crc(tmp_path):
    data = encoded()
    pages = oggfile.pages(data, strict=True)
    for field, value, message in (("sequence", 19, "sequence"), ("continuation", 5, "continuation")):
        damaged = bytearray(data)
        page = pages[1]
        if field == "sequence":
            damaged[page["pos"] + 18:page["pos"] + 22] = value.to_bytes(4, "little")
        else:
            damaged[page["pos"] + value] ^= 1
        page = dict(page, end=page["end"])
        damaged = repair_crc(damaged, page)
        with pytest.raises(ValueError, match=message):
            oggfile.parse(damaged, strict=True)
        src = tmp_path / f"{field}.mule"
        src.write_bytes(damaged)
        result = run_cli([DEC, str(src), str(tmp_path / f"{field}.wav")])
        assert result.returncode != 0 and message in result.stderr


def test_malformed_comment_trailer_is_rejected_without_rewriting(tmp_path):
    data = encoded()
    packets = oggfile.packets(data, strict=True)
    malformed = oggfile.replace_comments(data, packets[1][0] + b"trailing", strict=True)
    malformed_packets = oggfile.packets(malformed, strict=True)
    with pytest.raises(ValueError, match="trailing bytes"):
        oggfile.parse_comments(malformed_packets[1][0], strict=True)

    src = tmp_path / "bad-tags.mule"
    src.write_bytes(malformed)
    result = run_cli([DEC, str(src), str(tmp_path / "bad-tags.wav")])
    assert result.returncode != 0 and "MULETags" in result.stderr
    result = run_cli([PY, GAIN, str(src)])
    assert result.returncode != 0 and src.read_bytes() == malformed


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="requires /dev/full")
def test_decoder_cli_reports_output_write_and_close_errors(tmp_path):
    src = tmp_path / "in.mule"
    src.write_bytes(encoded())
    result = run_cli([DEC, str(src), "/dev/full"])
    assert result.returncode != 0 and "writing /dev/full" in result.stderr


def test_decoder_rejects_packet_above_format_limit():
    data = encoded()
    head = oggfile.packets(data)[0][0]
    decoder = native.Decoder(head)
    with pytest.raises(ValueError, match="packet decoding failed"):
        decoder.packet(bytes(8193))
    with pytest.raises(ValueError, match="packet decoding failed"):
        native.Decoder(head).packet(bytes(5))       # rANS renormalization with no word left


@pytest.mark.parametrize("value", [1e200, np.finfo(np.float64).max, -np.finfo(np.float64).max])
def test_extreme_finite_input_cannot_be_silently_encoded_as_silence(value):
    x = np.full((2048, 2), value)
    with pytest.raises(RuntimeError, match=r"mule_encode failed \(-3\)"):
        native.c_encode(x, E.Params(q_db=-30))


def test_nflev_exact_rounding_boundary_never_emits_symbol_eight(tmp_path):
    exe = tmp_path / "nflev-boundary"
    sources = ["model.c", "models.c", "rans.c", "dec.c", "enc_dsp.c", "enc_psy.c",
               "enc_tcq.c", "enc_ogg.c"]
    command = ["gcc", "-O2", "-std=c99", "-Wall", "-Wextra", "-Icore",
               "-o", str(exe), "tests/nflev_boundary.c",
               *[os.path.join("core", source) for source in sources], "-lm"]
    subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True)
    result = run_cli([str(exe)])
    assert result.returncode == 0, result.stderr


def adts_frame(payload=b"\0", *, protection_absent=True, declared_length=None):
    hlen = 7 if protection_absent else 9
    flen = hlen + len(payload) if declared_length is None else declared_length
    header = bytearray(hlen)
    header[0] = 0xFF
    header[1] = 0xF0 | int(protection_absent)
    header[2] = 0x50
    header[3] = (flen >> 11) & 3
    header[4] = (flen >> 3) & 0xFF
    header[5] = ((flen & 7) << 5) | 0x1F
    return bytes(header) + payload


def test_adts_parser_accepts_payload_and_rejects_empty_or_truncated_frames(tmp_path):
    path = tmp_path / "frame.aac"
    path.write_bytes(adts_frame(b"abc"))
    assert refcodecs.adts_frames(path) == [(1, b"abc")]
    path.write_bytes(adts_frame(b"z", protection_absent=False))
    assert refcodecs.adts_frames(path) == [(1, b"z")]

    for data, message in ((b"", "empty"), (b"\xff\xf1", "truncated ADTS header"),
                          (adts_frame(b"", declared_length=7), "invalid ADTS frame length"),
                          (adts_frame(b"x", declared_length=20), "truncated ADTS frame")):
        path.write_bytes(data)
        with pytest.raises(ValueError, match=message):
            refcodecs.adts_frames(path)


def test_alignment_and_frames_handle_inputs_shorter_than_the_lag_or_fft():
    rng = np.random.default_rng(4)
    x = rng.standard_normal((32, 2))
    ref, deg, lag = metrics.align(x, x.copy())
    assert lag == 0 and np.array_equal(ref, x) and np.array_equal(deg, x)
    assert metrics._frames(x[:, 0]).shape == (1, metrics.N_FFT)
    assert metrics._frames(np.array([])).shape == (0, metrics.N_FFT)
    with pytest.raises(ValueError, match="non-empty"):
        metrics.align(np.empty((0, 2)), np.empty((0, 2)))


def test_external_metric_failures_are_not_silent(monkeypatch):
    calls = 0

    def fail(*args, **kwargs):
        nonlocal calls
        calls += 1
        return SimpleNamespace(returncode=2, stdout="", stderr="boom")

    monkeypatch.setattr(metrics.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="boom"):
        metrics._run_retry(["tool"])
    assert calls == 1

    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(metrics.subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="timed out after 3"):
        metrics._run_retry(["tool"], tries=3)
    with pytest.raises(ValueError, match="score missing"):
        metrics._score(r"MOS-LQO:\s*([-\d.]+)", "MOS-LQO: nan", "ViSQOL")
    with pytest.raises(ValueError, match="non-finite"):
        metrics._score(r"MOS-LQO:\s*([-\d.]+)", "MOS-LQO: " + "9" * 400, "ViSQOL")


def result_row(config="mule", item="c000"):
    row = {key: "" for key in campaign.FIELDS}
    row.update(config=config, item=item, kbps="128", delay="0", snr_db="20", nmr_db="1",
               nmr_max_db="2", adf="0", seconds="1")
    return row


def write_results(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=campaign.FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def test_campaign_resume_rejects_malformed_rows_and_accepts_empty_or_header_only_files(
        tmp_path, monkeypatch):
    path = tmp_path / "results.csv"
    monkeypatch.setattr(campaign, "RESULTS", str(path))
    path.write_bytes(b"")
    assert campaign.completed_rows() == (True, set())
    write_results(path, [])
    assert campaign.completed_rows() == (False, set())
    write_results(path, [result_row()])
    assert campaign.completed_rows() == (False, {("mule", "c000")})
    write_results(path, [result_row(), result_row()])
    with pytest.raises(RuntimeError, match="duplicate"):
        campaign.completed_rows()
    path.write_text(",".join(campaign.FIELDS) + "\nmule,c000,128\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="truncated results.csv row"):
        campaign.completed_rows()
    path.write_text("wrong,header\n1,2\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="invalid results.csv header"):
        campaign.completed_rows()


def test_campaign_resume_of_zero_byte_results_writes_the_header(tmp_path, monkeypatch):
    results = tmp_path / "results.csv"
    results.write_bytes(b"")
    provenance = tmp_path / "provenance.json"
    provenance.write_text(json.dumps({"fingerprint": "test"}), encoding="utf-8")
    monkeypatch.setattr(campaign, "RESULTS", str(results))
    monkeypatch.setattr(campaign, "PROVENANCE", str(provenance))
    monkeypatch.setattr(campaign, "FAILURES", str(tmp_path / "failures.json"))
    monkeypatch.setattr(campaign, "verify_provenance", lambda: None)
    monkeypatch.setattr(campaign, "items", lambda: [])
    monkeypatch.setattr(campaign, "all_configs", lambda families: [])

    class Executor:
        def __init__(self, jobs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(campaign, "ProcessPoolExecutor", Executor)
    campaign._run_locked(SimpleNamespace(j=1, families=None))
    with open(results, newline="", encoding="utf-8") as f:
        assert csv.reader(f).__next__() == campaign.FIELDS


def test_campaign_exclusions_require_hash_identity_and_equal_rates_do_not_divide_by_zero():
    meta = {"tracks": [{"item": "c224", "excerpt_sha256": "abc"}],
            "exclusions": {"c224": {"excerpt_sha256": "abc"}}}
    assert campaign_report.validated_exclusions(meta, {"c224": "artefact"}) == {"c224": "artefact"}
    meta["exclusions"]["c224"]["excerpt_sha256"] = "different"
    with pytest.raises(ValueError, match="not bound"):
        campaign_report.validated_exclusions(meta, {"c224": "artefact"})

    res = {c: {"i": {"kbps": 128.0, "snr_db": v}} for c, v in (("a", 10.0), ("b", 20.0))}
    values, how = campaign_report.matched(res, ["a", "b"], 128.0, ["i"])
    assert how[2] == 0.0 and values["i"]["snr_db"] == 10.0


def test_comment_rewrite_rejects_audio_starting_on_the_comment_page(tmp_path):
    data = encoded()
    pages, packets = oggfile.parse(data, strict=True)
    head = packets[0][0]
    tags = oggfile.build_comments("v", [("COMMENT", "x" * 300)])
    audio = packets[2][0]
    assert len(audio) > 255
    serial = pages[0]["serial"]

    def ending_lace(payload):
        return [255] * (len(payload) // 255) + [len(payload) % 255]

    # Page 1 ends MULETags and starts an audio packet continued on page 2. Every CRC,
    # sequence number and continuation flag is valid; only the rewrite layout is unsafe.
    crafted = b"".join([
        oggfile._page(2, 0, serial, 0, [len(head)], head),
        oggfile._page(0, 0, serial, 1, ending_lace(tags) + [255], tags + audio[:255]),
        oggfile._page(5, 12345, serial, 2, ending_lace(audio[255:]), audio[255:]),
    ])
    _pg, pk = oggfile.parse(crafted, strict=True)
    assert [p for p, _page_index in pk] == [head, tags, audio]
    with pytest.raises(ValueError, match="share a page"):
        oggfile.replace_comments(crafted, tags, strict=True)
    src = tmp_path / "shared.mule"
    src.write_bytes(crafted)
    result = run_cli([PY, GAIN, "-q", str(src)])
    assert result.returncode != 0 and src.read_bytes() == crafted


def test_alignment_uses_each_channel_and_rejects_zero_correlation():
    rng = np.random.default_rng(23)
    left = rng.standard_normal(4096)
    ref = np.stack([left, -left], axis=1)
    delay = 137
    deg = np.zeros_like(ref)
    deg[delay:] = ref[:-delay]
    aligned_ref, aligned_deg, lag = metrics.align(ref, deg, max_lag=256)
    assert lag == delay
    assert np.array_equal(aligned_ref, ref[:-delay])
    assert np.array_equal(aligned_deg, deg[delay:])
    with pytest.raises(ValueError, match="zero or non-finite correlation"):
        metrics.align(np.zeros((128, 2)), np.zeros((128, 2)))


def test_prepare_replicates_a_mono_reference_to_every_degraded_channel(tmp_path):
    import soundfile as sf
    rng = np.random.default_rng(24)
    ref = rng.standard_normal((4096, 1)) * 0.1
    deg = np.repeat(ref, 2, axis=1)
    deg[:, 1] += rng.standard_normal(4096) * 0.01
    path = tmp_path / "deg.wav"
    sf.write(path, deg, 44100)
    prepared_ref, prepared_deg, _lag = metrics.prepare(ref, 44100, path)
    assert prepared_ref.shape[1] == prepared_deg.shape[1] == 2
    assert np.array_equal(prepared_ref[:, 0], prepared_ref[:, 1])


def test_native_integer_conversion_rejects_wraparound_and_float_truncation():
    with pytest.raises(ValueError, match="outside int32"):
        native.stream_cost(1, 1, np.array([2 ** 32], dtype=np.uint64), np.array([0], dtype=np.int32))
    with pytest.raises(ValueError, match="outside int32"):
        native.stream_cost(1, 1, np.array([0], dtype=np.int32), np.array([2 ** 32], dtype=np.uint64))
    with pytest.raises(ValueError, match="only integers"):
        native.stream_cost(1, 1, np.array([0], dtype=np.int32), np.array([0], dtype=np.int32),
                           resets=[0.9])
    with pytest.raises(ValueError, match="outside uint16"):
        native.stream_cost(1, 1, np.array([0], dtype=np.int32), np.array([0], dtype=np.int32),
                           init=np.array([[0, 65536]], dtype=np.uint64))
    models = native.Models()
    with pytest.raises(ValueError, match="outside int32"):
        models.encode(np.array([2 ** 32], dtype=np.uint64), np.array([0], dtype=np.uint32))
    with pytest.raises(ValueError, match="outside uint32"):
        models.encode(np.array([0], dtype=np.int32), np.array([-1], dtype=np.int64))


def test_ffprobe_packet_sizes_rejects_missing_or_non_numeric_rows():
    assert refcodecs._ffprobe_packet_sizes("100\n200,0\n") == [100, 200]
    for text in ("", "100\nN/A\n200\n"):
        with pytest.raises(ValueError, match="packet size|no AAC packet"):
            refcodecs._ffprobe_packet_sizes(text)


def test_campaign_fingerprint_hashes_actual_excerpts_and_runtime(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    wav = src / "c000.wav"
    wav.write_bytes(b"first")
    tracks = tmp_path / "tracks.json"
    tracks.write_text(json.dumps({"tracks": [{"item": "c000", "excerpt_sha256": "declared"}]}),
                      encoding="utf-8")
    monkeypatch.setattr(campaign, "SRC", str(src))
    monkeypatch.setattr(campaign, "TRACKS", str(tracks))
    monkeypatch.setattr(campaign, "runtime_evidence", lambda: {"tool": "a"})
    first = campaign.campaign_fingerprint()
    wav.write_bytes(b"second")
    second = campaign.campaign_fingerprint()
    assert first != second
    monkeypatch.setattr(campaign, "runtime_evidence", lambda: {"tool": "b"})
    assert campaign.campaign_fingerprint() != second


def test_campaign_json_temp_does_not_follow_a_predictable_symlink(tmp_path):
    destination = tmp_path / "tracks.json"
    victim = tmp_path / "victim"
    victim.write_bytes(b"do not overwrite")
    (tmp_path / "tracks.json.tmp").symlink_to(victim)
    campaign.write_json_atomic(str(destination), {"ok": True})
    assert victim.read_bytes() == b"do not overwrite"
    assert json.loads(destination.read_text(encoding="utf-8")) == {"ok": True}


def test_campaign_success_reconciles_an_old_unsaved_failure(tmp_path, monkeypatch):
    results = tmp_path / "results.csv"
    write_results(results, [result_row()])
    failures = tmp_path / "failures.json"
    failures.write_text(json.dumps([{"config": "mule", "item": "c000", "error": "old"}]),
                        encoding="utf-8")
    provenance = tmp_path / "provenance.json"
    provenance.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(campaign, "RESULTS", str(results))
    monkeypatch.setattr(campaign, "FAILURES", str(failures))
    monkeypatch.setattr(campaign, "PROVENANCE", str(provenance))
    monkeypatch.setattr(campaign, "verify_provenance", lambda: None)
    monkeypatch.setattr(campaign, "items", lambda: [])
    monkeypatch.setattr(campaign, "all_configs", lambda families: [])

    class Executor:
        def __init__(self, jobs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(campaign, "ProcessPoolExecutor", Executor)
    campaign._run_locked(SimpleNamespace(j=1, families=None))
    assert not failures.exists()


def test_campaign_report_rejects_a_family_outside_the_rate_bracket(tmp_path):
    results = tmp_path / "results.csv"
    with open(results, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["config", "item", "kbps"])
        writer.writeheader()
        writer.writerows([{"config": "low", "item": "c000", "kbps": 80},
                          {"config": "high", "item": "c000", "kbps": 90}])
    tracks = tmp_path / "tracks.json"
    tracks.write_text(json.dumps({"excerpt_s": 30, "seed": 1,
                                  "tracks": [{"item": "c000", "artist": "a"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="does not bracket"):
        campaign_report.main(str(results), str(tracks), {"mule": ["low", "high"]}, (96,))


def test_native_build_lock_refuses_a_symlink(tmp_path, monkeypatch):
    victim = tmp_path / "victim"
    victim.write_bytes(b"do not overwrite")
    library = tmp_path / "libmule.so"
    (tmp_path / "libmule.so.lock").symlink_to(victim)
    monkeypatch.setattr(native, "LIB", str(library))
    monkeypatch.setattr(native.subprocess, "run", lambda *args, **kwargs: pytest.fail("make must not run"))
    with pytest.raises(OSError):
        native._load()
    assert victim.read_bytes() == b"do not overwrite"


def test_external_metric_explicit_missing_tool_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("VISQOL", str(tmp_path / "missing-visqol"))
    monkeypatch.setenv("PEAQ", "")
    with pytest.raises(FileNotFoundError, match="VISQOL"):
        metrics.external(np.zeros((16, 2)), np.zeros((16, 2)), 44100)
