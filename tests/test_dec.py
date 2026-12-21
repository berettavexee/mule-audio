"""The reference decoder (core/dec.c, integers only): its output on frozen test vectors (exact, so
any change of a decoded sample shows), packet handling (seek, pre-roll), its state's size, and the
external FFT hook (HIFIACC's contract)."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import os
import threading
import time

import numpy as np
import pytest

from mule import native, oggfile, params as E

HERE = os.path.dirname(os.path.abspath(__file__))
VECTORS = os.path.join(HERE, "vectors")       # format v5 (the encoder's output)
VECTORS_V4 = os.path.join(VECTORS, "v4")       # format v4, frozen: the decoder still reads it
VECTORS_V3 = os.path.join(VECTORS, "v3")       # format v3, frozen: the decoder still reads it
VECTORS_V2 = os.path.join(VECTORS, "v2")       # format v2, frozen: the decoder still reads it
FS = 44100


def signals():
    """Synthetic test signals, 3 s stereo (deterministic)."""
    rng = np.random.default_rng(7)
    n = FS * 3
    t = np.arange(n) / FS
    clicks = np.zeros((n, 2))
    clicks[::7000] = 0.9
    sweep = 0.5 * np.sin(2 * np.pi * (50 + 8000 * t / 3) * t)
    return {
        "silence": np.zeros((n, 2)),
        "noise": 0.3 * rng.standard_normal((n, 2)),
        "clicks": clicks,
        "sine_lr": np.stack([0.5 * np.sin(2 * np.pi * 440 * t), 0.4 * np.sin(2 * np.pi * 3000 * t)], 1),
        "sweep_mono": np.stack([sweep, sweep], 1),
        "clipping": np.clip(2 * rng.standard_normal((n, 2)), -1, 1),
        "short": 0.2 * rng.standard_normal((3000, 2)),
    }


def decode(data):
    """The whole stream's int16 output (pre-skip included) and its packets."""
    pk = [p for p, _ in oggfile.packets(data)]
    d = native.Decoder(pk[0])
    return np.concatenate([d.packet(p) for p in pk[2:]]), pk


def make_vectors():
    """Writes tests/vectors (run by hand only when the format changes; tests/vectors/v4, v3 and v2 stay
    as they are): each signal encoded at two qualities, and the SHA-256 of its decoded int16
    output."""
    os.makedirs(VECTORS, exist_ok=True)
    ref = {}
    for name, x in signals().items():
        for q in (-12.0, 0.0):
            data, _ = native.c_encode(x, E.Params(q_db=q))
            f = f"{name}_q{q:+g}.mule"
            open(os.path.join(VECTORS, f), "wb").write(data)
            ref[f] = hashlib.sha256(decode(data)[0].tobytes()).hexdigest()
    json.dump(ref, open(os.path.join(VECTORS, "sha256.json"), "w"), indent=1, sort_keys=True)


def _vectors():
    out = []
    for d in (VECTORS, VECTORS_V4, VECTORS_V3, VECTORS_V2):
        path = os.path.join(d, "sha256.json")
        if os.path.exists(path):
            out += [(os.path.relpath(os.path.join(d, k), VECTORS), v) for k, v in sorted(json.load(open(path)).items())]
    return out


@pytest.mark.parametrize("name,digest", _vectors())
def test_vectors_decode_exactly(name, digest):
    """The decoder's output on the frozen vectors (v5, and v4's, v3's and v2's) is unchanged, sample for
    sample"""
    y, _ = decode(open(os.path.join(VECTORS, name), "rb").read())
    assert hashlib.sha256(y.tobytes()).hexdigest() == digest


def test_seek_matches_continuous():
    """After a seek: two packets dropped, then from the key packet's second frame on, the same
    samples as continuous decoding"""
    x = signals()["sweep_mono"] + 0.05 * signals()["noise"]
    data, _ = native.c_encode(x, E.Params(q_db=-9))
    full, pk = decode(data)
    audio = pk[2:]
    nfr = [(p[0] >> 1 & 7) + 1 for p in audio]
    starts = np.cumsum([0] + nfr)
    key = [i for i, p in enumerate(audio) if p[0] & 1][1]
    d = native.Decoder(pk[0])
    d.seek()
    out = [d.packet(p) for p in audio[key - 2:]]
    assert len(out[0]) == 0 and len(out[1]) == 0
    seeked = np.concatenate(out)
    f0 = (starts[key] + 1) * 1024
    assert np.array_equal(seeked, full[f0:f0 + len(seeked)])


def test_damaged_packet_recovers_at_next_key():
    """A damaged packet drops later packets until the next key, then matches a clean seek."""
    x = signals()["sweep_mono"] + 0.05 * signals()["noise"]
    data, _ = native.c_encode(x, E.Params(q_db=-9))
    full, pk = decode(data)
    audio = pk[2:]
    nfr = [(p[0] >> 1 & 7) + 1 for p in audio]
    starts = np.cumsum([0] + nfr)
    keys = [i for i, p in enumerate(audio) if p[0] & 1]
    target = 3
    key = next(i for i in keys if i > target)
    d = native.Decoder(pk[0])
    for p in audio[:target]:
        d.packet(p)
    bad = bytearray(audio[target])
    bad[len(bad) // 2] ^= 1
    with pytest.raises(ValueError):
        d.packet(bytes(bad))
    for p in audio[target + 1:key]:
        assert d.packet(p).shape == (0, 2)
    seeked = np.concatenate([d.packet(p) for p in audio[key:]])
    f0 = (starts[key] + 1) * 1024
    assert np.array_equal(seeked, full[f0:f0 + len(seeked)])


def test_short_output_buffer_preserves_state():
    """Insufficient output room is refused before decoding, so the same packet can be retried."""
    data, _ = native.c_encode(signals()["sine_lr"], E.Params(q_db=-9))
    pk = [p for p, _ in oggfile.packets(data)]
    packet = pk[2]
    expected = native.Decoder(pk[0]).packet(packet)
    d = native.Decoder(pk[0])
    out = np.zeros((8 * 1024, 2), np.int16)
    rc = native.lib.mule_dec_packet(d.p, packet, len(packet),
                                    native.ffi.from_buffer("int16_t[]", out), 1023)
    assert rc == -1
    assert np.array_equal(d.packet(packet), expected)


def test_rejects_unknown_header():
    """An unknown version/table/trellis/flag, a wrong rate or pre-skip, or a truncated v5 header
    is refused"""
    data, _ = native.c_encode(signals()["sine_lr"], E.Params(q_db=-9))
    h = bytearray(oggfile.packets(data)[0][0])
    assert h[8] == 5 and len(h) == 22 and h[20] == 6 and h[21] == 3
    native.Decoder(bytes(h))
    for pos, val in ((8, 6), (8, 1), (10, h[10] ^ 1), (12, h[12] ^ 1), (19, h[19] ^ 1),
                     (20, 2), (20, 7), (21, 4), (21, 128)):
        bad = bytearray(h)
        bad[pos] = val
        with pytest.raises(ValueError):
            native.Decoder(bytes(bad))
    with pytest.raises(ValueError):
        native.Decoder(bytes(h[:20]))


def test_damaged_input_samples():
    """NaN and infinite input samples (a damaged source) are coded as silence: the encoder does
    not fail and the stream decodes in full"""
    x = signals()["sine_lr"].copy()
    clean, _ = native.c_encode(x, E.Params(q_db=-9))
    x[1000:1100] = np.nan
    x[50000, 0] = np.inf
    x[60000, 1] = -np.inf
    data, _ = native.c_encode(x, E.Params(q_db=-9))
    y, _ = decode(data)
    assert len(y) == len(decode(clean)[0])
    assert np.isfinite(y.astype(float)).all()


def test_unrepresentable_input_is_rejected():
    """Extreme finite samples cannot overflow the TCQ conversion or its escape table."""
    x = signals()["sine_lr"] * 1e30
    with pytest.raises(RuntimeError, match=r"mule_encode failed \(-3\)"):
        native.c_encode(x, E.Params(q_db=-30))


def test_state_size():
    """The decoder's state fits the 50 KiB the firmware's codec image gives it"""
    assert native.lib.mule_dec_size() < 50 * 1024


def test_external_fft_hook():
    """The hook's contract (as HIFIACC): bit-reversed input, natural-order unscaled forward FFT.
    An exact (double, rounded) FFT through it stays within 1 LSB of the software FFT."""
    calls = []

    @native.ffi.callback("int(int32_t *, int32_t *, int)")
    def fft(re, im, bits):
        n = 1 << bits
        r = np.frombuffer(native.ffi.buffer(re, 4 * n), np.int32)
        i = np.frombuffer(native.ffi.buffer(im, 4 * n), np.int32)
        rev = np.array([int(f"{k:0{bits}b}"[::-1], 2) for k in range(n)])
        z = np.empty(n, complex)
        z[rev] = r + 1j * i                     # undo the bit-reversed order
        f = np.fft.fft(z)
        r[:] = np.round(f.real).astype(np.int32)
        i[:] = np.round(f.imag).astype(np.int32)
        calls.append(bits)
        return 1

    x = signals()["sine_lr"] + 0.05 * signals()["noise"]
    data, _ = native.c_encode(x, E.Params(q_db=-9))
    soft, _ = decode(data)
    native.lib.mule_dec_set_fft(fft)
    try:
        hooked, _ = decode(data)
    finally:
        native.lib.mule_dec_set_fft(native.ffi.NULL)
    assert calls and set(calls) <= {6, 9}
    assert np.abs(hooked.astype(np.int64) - soft).max() <= 1


def test_external_fft_memory():
    """The IMDCT's FFT in the caller's memory (mule_dec_set_fft_mem, the device's accelerator
    memory): the same output, sample for sample, with the software FFT and with a hook working in
    place in that memory"""
    x = signals()["sine_lr"] + 0.05 * signals()["noise"]
    data, _ = native.c_encode(x, E.Params(q_db=-9))
    ref, _ = decode(data)
    re = native.ffi.new("int32_t[512]")
    im = native.ffi.new("int32_t[512]")
    seen = []

    @native.ffi.callback("int(int32_t *, int32_t *, int)")
    def where(r, i, bits):
        seen.append(r == re and i == im)
        return 0                                # then the software FFT, in that memory
    native.lib.mule_dec_set_fft_mem(re, im)
    native.lib.mule_dec_set_fft(where)
    try:
        y, _ = decode(data)
    finally:
        native.lib.mule_dec_set_fft(native.ffi.NULL)
        native.lib.mule_dec_set_fft_mem(native.ffi.NULL, native.ffi.NULL)
    assert seen and all(seen)
    assert np.array_equal(y, ref)


@pytest.mark.parametrize("method", ["c_encode", "c_ops", "c_trace", "c_analyze"])
@pytest.mark.parametrize("shape", [(16,), (16, 1), (16, 3)])
def test_native_audio_shape_is_validated(method, shape):
    with pytest.raises(ValueError, match=r"samples, 2"):
        getattr(native, method)(np.zeros(shape), E.Params())


@pytest.mark.parametrize("method", ["c_encode", "c_ops", "c_trace", "c_analyze"])
def test_native_encoder_calls_are_serialized(method, monkeypatch):
    original = native.c_params
    guard = threading.Lock()
    barrier = threading.Barrier(2)
    active = 0
    maximum = 0

    def monitored(params):
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.05)
        try:
            return original(params)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(native, "c_params", monitored)
    x = signals()["sine_lr"][:2048]

    def encode(_):
        barrier.wait()
        return getattr(native, method)(x, E.Params(q_db=-9))

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(encode, range(2)))
    assert maximum == 1


def test_public_encoder_rejects_invalid_lengths_and_parameters():
    x = signals()["sine_lr"][:2048]
    for params in (E.Params(q_db=np.nan), E.Params(nf_bias=2 ** 31 - 1),
                   E.Params(q_db=-10000, alloc_trellis=1), E.Params(fine_w=3)):
        with pytest.raises(RuntimeError, match=r"mule_encode failed \(-1\)"):
            native.c_encode(x, params)

    p = native.c_params(E.Params())
    out, out_len, audio_bytes = native.ffi.new("uint8_t **"), native.ffi.new("size_t *"), native.ffi.new("size_t *")
    samples = np.zeros((1, 2))
    ptr = native.ffi.from_buffer("double[]", samples)
    for length in (-1, 2 ** 63 - 1):
        rc = native.lib.mule_encode(ptr, length, p, native.ffi.NULL, 0, out, out_len, audio_bytes)
        assert rc == -1


def test_alloc_trellis_remains_deterministic_on_finite_input():
    x = signals()["sine_lr"][:4096]
    params = E.Params(q_db=-9, alloc_trellis=1)
    first, first_bytes = native.c_encode(x, params)
    second, second_bytes = native.c_encode(x, params)
    assert first == second and first_bytes == second_bytes
    assert len(decode(first)[0])


def test_opus_allocation_cache_depends_on_eta_not_call_order():
    x = signals()["sine_lr"][:4096]
    base = E.Params(q_db=-9, opa_mode=1, opa_kbps=128, opa_eta=0.8)
    other_eta = replace(base, opa_eta=0.4)
    native.c_encode(x, base)
    native.c_encode(x, replace(other_eta, opa_mode=2))   # force a table rebuild at eta 0.4
    first, first_bytes = native.c_encode(x, other_eta)
    native.c_encode(x, replace(base, opa_mode=2))        # force a table rebuild at eta 0.8
    second, second_bytes = native.c_encode(x, other_eta)
    assert first == second and first_bytes == second_bytes


if __name__ == "__main__":
    make_vectors()
