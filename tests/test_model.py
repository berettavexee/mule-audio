"""The adaptive models (core/model.c) through mule_stream_cost: close to the entropy, contexts
kept apart, resets relearned."""
import numpy as np
import pytest

from mule import native


def entropy_bits(p, n):
    """n symbols' entropy (bits) under the distribution p."""
    p = np.asarray(p, float)
    return -n * np.sum(p * np.log2(p))


def test_adaptive_cost_close_to_entropy():
    """On a stationary source the adaptive model costs less than 2 % over the entropy"""
    rng = np.random.default_rng(0)
    p = np.array([0.6, 0.2, 0.1, 0.05, 0.03, 0.02])
    n = 200000
    sym = rng.choice(len(p), n, p=p)
    bits = native.stream_cost(16, 1, np.zeros(n, int), sym)
    h = entropy_bits(p, n)
    assert h < bits < h * 1.02          # adaptation + 16-symbol alphabet + min frequency: < 2 %


def test_contexts_are_separate_and_reset_costs():
    """Each context learns its own symbol; resetting the models makes them relearn"""
    rng = np.random.default_rng(1)
    n = 50000
    ctx = rng.integers(0, 2, n)
    sym = np.where(ctx == 0, 0, 5)      # deterministic per context: nearly free
    bits = native.stream_cost(16, 2, ctx, sym)
    assert bits < 0.02 * n
    with_resets = native.stream_cost(16, 2, ctx, sym, resets=range(1000, n, 1000))
    assert with_resets > bits * 2       # relearning after each reset costs


def test_cost_rejects_invalid_buffers_and_alphabets():
    with pytest.raises(ValueError, match="same shape"):
        native.stream_cost_each(16, 1, np.zeros(1, np.int32), np.zeros(32, np.int32))
    with pytest.raises(ValueError, match="nsyms"):
        native.stream_cost(17, 1, np.zeros(1, np.int32), np.zeros(1, np.int32))
    with pytest.raises(ValueError, match="alphabet"):
        native.stream_cost(16, 1, np.ones(1, np.int32), np.zeros(1, np.int32))
    with pytest.raises(ValueError, match="alphabet"):
        native.stream_cost(16, 1, np.zeros(1, np.int32), np.full(1, 16, np.int32))


@pytest.mark.parametrize("model,val", [
    ([native.format_params.NMODELS], [0]),       # model index beyond the model array
    ([-16], [0]),                               # raw width outside 1..15
    ([-1], [2]),                                # raw value wider than its declared width
    ([0], [2]),                                 # btype has only two symbols
    ([0, -1], [0]),                             # model/val shape mismatch
])
def test_rans_rejects_invalid_operations(model, val):
    models = native.Models()
    with pytest.raises(ValueError):
        models.encode(np.asarray(model, np.int32), np.asarray(val, np.uint32), cap=64)


def test_rans_valid_operations_and_capacity_are_preserved():
    models = native.Models()
    payload = models.encode(np.array([0, -1], np.int32), np.array([1, 1], np.uint32), cap=64)
    assert payload is not None and len(payload) >= 4
    with pytest.raises(ValueError, match="cap"):
        models.encode(np.array([0], np.int32), np.array([0], np.uint32), cap=3)
