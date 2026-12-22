"""cffi binding to core/ (build/libmule.so, rebuilt by `make` when the C sources are newer)."""
import fcntl
import functools
import operator
import os
import subprocess
import threading

import numpy as np
from cffi import FFI

from mule import params as format_params

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BUILD = os.environ.get("MULE_BUILD", "build")      # a separate build dir for experiments
LIB = os.path.join(ROOT, BUILD, "libmule.so")

ffi = FFI()


def _params_cdef():
    """mule_enc_params as core/mule_enc.h declares it (one definition: a field forgotten here
    would shift the others silently)"""
    import re
    with open(os.path.join(ROOT, "core", "mule_enc.h"), encoding="utf-8") as f:
        header = f.read()
    match = re.search(r"typedef struct \{.*?\} mule_enc_params;", header, re.S)
    if match is None:
        raise RuntimeError("mule_enc_params declaration not found in core/mule_enc.h")
    return match.group(0)


ffi.cdef("""
double mule_stream_cost(int nsyms, int nctx, const int32_t *ctx, const int32_t *sym, int64_t len,
                        const int64_t *resets, int64_t nresets);
double mule_stream_cost_each(int nsyms, int nctx, const int32_t *ctx, const int32_t *sym,
                             int64_t len, const int64_t *resets, int64_t nresets,
                             const uint16_t *init, double *each);
double mule_stream_cost_init(int nsyms, int nctx, const int32_t *ctx, const int32_t *sym,
                             int64_t len, const int64_t *resets, int64_t nresets,
                             const uint16_t *init);
typedef struct mule_models mule_models;
mule_models *mule_models_alloc(void);
void mule_models_free(mule_models *ms);
void mule_models_copy(mule_models *dst, const mule_models *src);
void mule_models_reset(mule_models *ms);
int mule_rans_encode(mule_models *ms, const int32_t *model, const uint32_t *val, int64_t n,
                     uint8_t *out, int cap);
typedef struct mule_dec mule_dec;
mule_dec *mule_dec_new(const uint8_t *head, int len);
void mule_dec_free(mule_dec *d);
int mule_dec_packet(mule_dec *d, const uint8_t *p, int len, int16_t *pcm, int max_samples);
void mule_dec_seek(mule_dec *d);
void mule_dec_set_fft(int (*fft)(int32_t *re, int32_t *im, int bits));
void mule_dec_set_fft_mem(int32_t *re, int32_t *im);
int mule_dec_pre_skip(const mule_dec *d);
size_t mule_dec_size(void);
%MULE_ENC_PARAMS%
void mule_enc_defaults(mule_enc_params *p);
int mule_encode(const double *pcm, int64_t L, const mule_enc_params *p,
                const char *const *tags, int ntags, uint8_t **out, size_t *out_len,
                size_t *audio_bytes);
void mule_free(void *p);
int mule_encode_trace(const double *pcm, int64_t L, const mule_enc_params *p, int32_t **model,
                      uint32_t **val, int64_t *n, int64_t **frame_start, int *frames,
                      int32_t **trace, int64_t *ntrace);
int mule_encode_ops(const double *pcm, int64_t L, const mule_enc_params *p, int32_t **model,
                    uint32_t **val, int64_t *n, int64_t **frame_start, int *frames);
int mule_encode_q(const double *pcm, int64_t L, const mule_enc_params *p, const double *qoffset,
                  const char *const *tags, int ntags, uint8_t **out, size_t *out_len,
                  size_t *audio_bytes);
int mule_encode_analyze(const double *pcm, int64_t L, const mule_enc_params *p,
                        const double *qoffset, int32_t **model, uint32_t **val, int64_t *n,
                        int64_t **frame_start, int *frames, double **frame_bits,
                        int32_t **trace, int64_t *ntrace);
int mule_encode_qc(const double *pcm, int64_t L, const mule_enc_params *p,
                   const double *qoffset, const uint8_t *stereo_mode,
                   const char *const *tags, int ntags, uint8_t **out, size_t *out_len,
                   size_t *audio_bytes);
int mule_encode_analyze_c(const double *pcm, int64_t L, const mule_enc_params *p,
                          const double *qoffset, const uint8_t *stereo_mode,
                          int32_t **model, uint32_t **val, int64_t *n,
                          int64_t **frame_start, int *frames, double **frame_bits,
                          int32_t **trace, int64_t *ntrace);
""".replace("%MULE_ENC_PARAMS%", _params_cdef()))


def _load():
    os.makedirs(os.path.dirname(LIB), exist_ok=True)
    # One build at a time: workers import this together (a race once left a truncated library).
    # Always ask Make: its complete dependency graph includes generated CDFs, unlike an mtime
    # pre-check duplicated in Python.
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(LIB + ".lock", flags, 0o600)
    with os.fdopen(fd, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        # Also rebuild mule-dec: refcodecs decodes through that executable, and a library-only
        # build could otherwise pair new Python/C code with a stale decoder binary.
        subprocess.run(["make", "-s", "-C", ROOT, f"BUILD={BUILD}", "all"], check=True)
        return ffi.dlopen(LIB)


lib = _load()

# The C encoder has process-global work and tracing state. Serialize its public Python entry
# points; direct C callers must likewise serialize encoder calls (documented in mule_enc.h).
_ENCODE_LOCK = threading.RLock()


def _serialized_encode(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        with _ENCODE_LOCK:
            return fn(*args, **kwargs)
    return wrapped


def _integer_array(value, dtype, name):
    """An integer array converted without float truncation or unsigned/signed wraparound."""
    array = np.asarray(value)
    info = np.iinfo(dtype)
    type_name = np.dtype(dtype).name
    if not array.size:                    # an empty tuple/list has NumPy's default float dtype
        return np.array([], dtype=dtype).reshape(array.shape)
    if array.dtype.kind in "iu":
        if array.size and (int(array.min()) < info.min or int(array.max()) > info.max):
            raise ValueError(f"{name} contains an integer outside {type_name}")
        out = array.astype(dtype, copy=False)
        return out if out.flags.c_contiguous else np.ascontiguousarray(out)
    if array.dtype.kind in "bO":
        converted = []
        for item in array.flat:
            try:
                integer = operator.index(item)
            except TypeError as e:
                raise ValueError(f"{name} must contain only integers") from e
            if not info.min <= integer <= info.max:
                raise ValueError(f"{name} contains an integer outside {type_name}")
            converted.append(integer)
        return np.array(converted, dtype=dtype).reshape(array.shape)
    raise ValueError(f"{name} must contain only integers")


def _cost_inputs(nsyms, nctx, ctx, sym, resets, init):
    """Validated, contiguous arguments shared by the two native cost entry points."""
    try:
        nsyms, nctx = operator.index(nsyms), operator.index(nctx)
    except TypeError as e:
        raise ValueError("nsyms and nctx must be integers") from e
    if not 1 <= nsyms <= 16 or nctx <= 0:
        raise ValueError("nsyms must be in [1, 16] and nctx must be positive")
    ctx = _integer_array(ctx, np.int32, "ctx")
    sym = _integer_array(sym, np.int32, "sym")
    if ctx.ndim != 1 or ctx.shape != sym.shape:
        raise ValueError("ctx and sym must be one-dimensional arrays of the same shape")
    if len(sym) and (ctx.min() < 0 or ctx.max() >= nctx or
                     sym.min() < 0 or sym.max() >= nsyms):
        raise ValueError("ctx or sym value outside its declared alphabet")
    res = _integer_array(resets, np.int64, "resets")
    if res.ndim != 1:
        raise ValueError("resets must be one-dimensional")
    res = np.sort(res)
    if len(res) and (res[0] < 0 or res[-1] > len(sym)):
        raise ValueError("reset positions must be between 0 and len(sym)")
    if init is not None:
        init = _integer_array(init, np.uint16, "init")
        if init.shape != (nctx, nsyms + 1):
            raise ValueError(f"init must have shape {(nctx, nsyms + 1)}")
        if np.any(init > 32768) or np.any(np.diff(init.astype(np.int64), axis=1) < 0):
            raise ValueError("init must contain monotone 15-bit CDFs")
    return nsyms, nctx, ctx, sym, res, init


def stream_cost(nsyms, nctx, ctx, sym, resets=(), init=None):
    """Bits to code sym[i] with adaptive model ctx[i] (all models reset at the given positions,
    to uniform or to the trained CDFs init[nctx, nsyms + 1])."""
    nsyms, nctx, ctx, sym, res, init = _cost_inputs(nsyms, nctx, ctx, sym, resets, init)
    if not len(sym):
        return 0.0
    bits = lib.mule_stream_cost_init(nsyms, nctx, ffi.from_buffer("int32_t[]", ctx),
                                     ffi.from_buffer("int32_t[]", sym), len(sym),
                                     ffi.from_buffer("int64_t[]", res), len(res),
                                     ffi.from_buffer("uint16_t[]", init) if init is not None
                                     else ffi.NULL)
    if bits < 0:
        raise RuntimeError("mule_stream_cost_init failed")
    return bits


def stream_cost_each(nsyms, nctx, ctx, sym, resets=(), init=None):
    """stream_cost, as each symbol's bits (float64 array)."""
    nsyms, nctx, ctx, sym, res, init = _cost_inputs(nsyms, nctx, ctx, sym, resets, init)
    out = np.zeros(len(sym))
    if not len(sym):
        return out
    bits = lib.mule_stream_cost_each(nsyms, nctx, ffi.from_buffer("int32_t[]", ctx),
                                     ffi.from_buffer("int32_t[]", sym), len(sym),
                                     ffi.from_buffer("int64_t[]", res), len(res),
                                     ffi.from_buffer("uint16_t[]", init) if init is not None else ffi.NULL,
                                     ffi.from_buffer("double[]", out))
    if bits < 0:
        raise RuntimeError("mule_stream_cost_each failed")
    return out


def counts_to_cdf(counts, prior=0.5):
    """Trained initial CDFs (15 bits) from symbol counts [nctx, nsyms]: add-`prior` smoothing,
    unseen contexts uniform."""
    counts = np.asarray(counts, float) + prior
    p = counts / counts.sum(axis=1, keepdims=True)
    cdf = np.zeros((counts.shape[0], counts.shape[1] + 1))
    cdf[:, 1:] = np.cumsum(p, axis=1)
    cdf = np.round(cdf * 32768).astype(np.int64)
    cdf[:, -1] = 32768
    return np.maximum.accumulate(cdf, axis=1).astype(np.uint16)


def bits_table(cdf):
    """Cost in bits of each symbol under CDFs [nctx, nsyms + 1], as core/model.c codes them
    (MULE_MIN_FREQ floor): [nctx, nsyms]."""
    cdf = np.asarray(cdf, np.int64)
    n = cdf.shape[1] - 1
    span = 32768 - n * 4
    start = (cdf * span >> 15) + np.arange(n + 1) * 4
    start[:, -1] = 32768
    return 15 - np.log2(np.diff(start, axis=1))


_MODEL_NSYMS = np.asarray([nsyms for _name, nsyms, nctx in format_params.STREAMS
                           for _ in range(nctx)], dtype=np.uint32)


class Models:
    """Adaptive models state of the rANS encoder (core/rans.c), persistent across packets."""

    def __init__(self):
        p = lib.mule_models_alloc()
        if p == ffi.NULL:
            raise MemoryError("mule_models_alloc failed")
        self.p = ffi.gc(p, lib.mule_models_free)

    def reset(self):
        """Back to the initial models (the trained tables), as at a key packet."""
        lib.mule_models_reset(self.p)

    def copy(self):
        """An independent copy of these models (their adaptation state included)."""
        o = Models()
        lib.mule_models_copy(o.p, self.p)
        return o

    def encode(self, model, val, cap=8192):
        """rANS payload of one packet's operations (models adapted), or None if > cap bytes.

        Invalid operations raise ValueError before entering C; the C API independently rejects
        them as well. The model alphabet is the default 16-symbol coefficient alphabet.
        """
        model = _integer_array(model, np.int32, "model")
        val = _integer_array(val, np.uint32, "val")
        if model.ndim != 1 or val.shape != model.shape:
            raise ValueError("model and val must be one-dimensional arrays of the same shape")
        try:
            cap = operator.index(cap)
        except TypeError as e:
            raise ValueError("cap must be an integer") from e
        if not 4 <= cap <= 2 ** 31 - 1:
            raise ValueError("cap must be in [4, 2^31-1]")
        modeled = model >= 0
        if np.any(model[modeled] >= len(_MODEL_NSYMS)):
            raise ValueError("model index outside MULE_NMODELS")
        if np.any(modeled):
            limits = _MODEL_NSYMS[model[modeled]]
            if np.any(val[modeled] >= limits):
                raise ValueError("symbol outside its model's alphabet")
        raw = ~modeled
        bits = -model[raw].astype(np.int64)
        if np.any(bits < 1) or np.any(bits > 15):
            raise ValueError("raw operations must encode between 1 and 15 bits")
        if np.any(raw) and np.any(val[raw] >= np.left_shift(np.uint32(1), bits.astype(np.uint32))):
            raise ValueError("raw value does not fit its declared bit width")
        out = ffi.new("uint8_t[]", cap)
        n = lib.mule_rans_encode(self.p, ffi.from_buffer("int32_t[]", model),
                                 ffi.from_buffer("uint32_t[]", val), len(model), out, cap)
        return None if n < 0 else bytes(ffi.buffer(out, n))


class Decoder:
    """core/dec.c, the reference decoder (integers only, int16 output: the player's samples)."""

    def __init__(self, head):
        self.p = lib.mule_dec_new(head, len(head))
        if self.p == ffi.NULL:
            raise ValueError("invalid MULEHead")
        self.p = ffi.gc(self.p, lib.mule_dec_free)
        self.pre_skip = lib.mule_dec_pre_skip(self.p)

    def packet(self, data):
        """Decoded samples (n, 2) int16 of one audio packet (n = 0 while skipping to a key)."""
        out = np.zeros((8 * 1024, 2), np.int16)
        n = lib.mule_dec_packet(self.p, data, len(data), ffi.from_buffer("int16_t[]", out), 8 * 1024)
        if n < 0:
            raise ValueError(f"packet decoding failed ({n})")
        return out[:n]

    def seek(self):
        """After a jump: packets dropped until a key packet, then its first frame."""
        lib.mule_dec_seek(self.p)


def c_params(params):
    """params.Params -> mule_enc_params (core/mule_enc.h)."""
    p = ffi.new("mule_enc_params *")
    lib.mule_enc_defaults(p)
    p.q_db = params.q_db
    p.keyframe = params.keyframe
    p.groups = {"adaptive": 0, "8": 8, "1": 1}[params.groups]
    p.group_db = params.group_db
    p.stereo = {"auto": 0, "lr": 1, "ms": 2}[params.stereo]
    p.ath_db = params.ath_db
    p.tonal_all = int(params.tonal == "all")
    p.low_db = params.low_db
    p.mid_db = params.mid_db
    p.mid_hi = params.mid_hi
    p.ton_scale = params.ton_scale
    p.tcap_db = params.tcap_db if params.tcap_db is not None else 0.0
    p.alloc_auto = int(params.alloc_mode == "auto")
    p.alloc_hyst = params.alloc_hyst
    p.fft_tonal = int(params.fft_tonal)
    p.fft_noise_db = params.fft_noise_db
    p.rd_lambda = params.rd_lambda
    p.tcq_lam = params.tcq_lam
    p.tcq_rd = params.tcq_rd
    p.tcq_rdl = params.tcq_rdl
    p.fine_p = params.fine_p
    p.fine_w = params.fine_w
    p.fine_nb = params.fine_nb
    p.pre_db = params.pre_db
    p.nf_bias = params.nf_bias
    p.tg = params.tg
    p.tg_db = params.tg_db
    p.tg_ton = params.tg_ton
    p.tg_a = params.tg_a
    p.tg_band = params.tg_band
    p.nf_top = params.nf_top
    p.eg = params.eg
    p.eg_band = params.eg_band
    p.eg_db = params.eg_db
    p.eg_a = params.eg_a
    p.tr_hf = params.tr_hf
    p.tr_hf_fc = params.tr_hf_fc
    p.tr_hf_db = params.tr_hf_db
    p.tr_decay_db = params.tr_decay_db
    p.tr_hf_ton = params.tr_hf_ton
    p.nf_off_db = params.nf_off_db
    p.spread_mode = params.spread_mode
    p.sp_dz = params.sp_dz
    p.dyn_a = params.dyn_a
    p.tr_db = params.tr_db
    p.group_mode = params.group_mode
    p.short_db = params.short_db
    p.tcq_states = params.tcq_states
    p.tcq_chain = params.tcq_chain
    p.coef_a8 = params.coef_a8
    p.tcq_rd_states = params.tcq_rd_states
    p.ath_rel_db = params.ath_rel_db
    p.ath_ref_db = params.ath_ref_db
    p.ath_rel_rel = params.ath_rel_rel
    p.bf_rel_db = params.bf_rel_db
    p.bf_snr_db = params.bf_snr_db
    p.rc_k = params.rc_k
    p.rc_tau = params.rc_tau
    p.rc_max = params.rc_max
    p.rc_r0 = params.rc_r0
    p.rc_slope = params.rc_slope
    p.opa_mode = params.opa_mode
    p.opa_kbps = params.opa_kbps
    p.opa_eta = params.opa_eta
    p.opa_k = params.opa_k
    p.opa_alpha = params.opa_alpha
    p.hf_db = params.hf_db
    p.hf_band = params.hf_band
    p.zh_db = params.zh_db
    p.zh_keep_db = params.zh_keep_db
    p.tr_pitch = params.tr_pitch
    p.opa_ton_k = params.opa_ton_k
    p.tns_k = params.tns_k
    p.alloc_trellis = params.alloc_trellis
    p.erd = params.erd
    p.band_db = list(params.band_db) + [0.0] * (len(p.band_db) - len(params.band_db))
    return p


def _offset_mode(x, qoffset, stereo_mode):
    """Return (q, mode, use_stereo_api), preserving the legacy one-offset call path."""
    frames = (len(x) + 1023) // 1024 + 1
    if qoffset is None and stereo_mode is None:
        return None, None, False
    if qoffset is None:
        q = np.zeros((frames, 2), dtype=np.float64)
    else:
        q = np.ascontiguousarray(qoffset, dtype=np.float64)
        if q.shape not in ((frames,), (frames, 2)):
            raise ValueError(f"qoffset must have shape ({frames},) or ({frames}, 2)")
        if not np.all(np.isfinite(q)):
            raise ValueError("qoffset must contain only finite offsets")
        if q.shape == (frames,) and stereo_mode is None:
            return q, None, False
        if q.shape == (frames,):
            q = np.repeat(q[:, None], 2, axis=1)
    mode = None
    if stereo_mode is not None:
        raw = np.ascontiguousarray(stereo_mode)
        if (raw.shape != (frames,) or not np.all(np.isfinite(raw)) or
                not np.all(raw == np.floor(raw))):
            raise ValueError(f"stereo_mode must contain {frames} integer modes")
        if np.any(raw < 0) or np.any(raw > 2):
            raise ValueError("stereo_mode values must be 0 (auto), 1 (L/R) or 2 (M/S)")
        mode = np.ascontiguousarray(raw, dtype=np.uint8)
    return q, mode, True


def _stereo_input(x):
    x = np.ascontiguousarray(x, np.float64)
    if x.ndim != 2 or x.shape[1] != 2:
        raise ValueError("audio input must have shape (samples, 2)")
    return x


@_serialized_encode
def c_encode(x, params, tags=None, *, qoffset=None, stereo_mode=None):
    """C encoder: x (L, 2) float -> (Ogg file bytes, audio packet bytes).

    qoffset is an optional experimental array of additive q_db offsets, with shape (T,) for
    the legacy shared path or (T, 2) for independent coded channels. stereo_mode optionally
    contains T values 0 (auto), 1 (L/R) or 2 (M/S). The default calls original mule_encode.
    """
    x = _stereo_input(x)
    p = c_params(params)
    pairs = tags.items() if isinstance(tags, dict) else (tags or [])   # a dict, or (key, value)s
    items = [ffi.new("char[]", f"{k.upper()}={v}".encode()) for k, v in pairs]
    tarr = ffi.new("char *[]", items) if items else ffi.NULL
    out = ffi.new("uint8_t **")
    n = ffi.new("size_t *")
    ab = ffi.new("size_t *")
    q, mode, stereo = _offset_mode(x, qoffset, stereo_mode)
    if not stereo and q is None:
        rc = lib.mule_encode(ffi.from_buffer("double[]", x), len(x), p, tarr, len(items), out, n, ab)
    elif not stereo:
        rc = lib.mule_encode_q(ffi.from_buffer("double[]", x), len(x), p,
                               ffi.from_buffer("double[]", q), tarr, len(items), out, n, ab)
    else:
        rc = lib.mule_encode_qc(ffi.from_buffer("double[]", x), len(x), p,
                                ffi.from_buffer("double[]", q),
                                ffi.from_buffer("uint8_t[]", mode) if mode is not None else ffi.NULL,
                                tarr, len(items), out, n, ab)
    if rc:
        raise RuntimeError(f"mule_encode failed ({rc})")
    data = bytes(ffi.buffer(out[0], n[0]))
    lib.mule_free(out[0])
    return data, ab[0]


@_serialized_encode
def c_ops(x, params):
    """C encoder's coding operations: (model, val, frame_start) numpy arrays."""
    x = _stereo_input(x)
    p = c_params(params)
    m, v, fs = ffi.new("int32_t **"), ffi.new("uint32_t **"), ffi.new("int64_t **")
    n, T = ffi.new("int64_t *"), ffi.new("int *")
    if lib.mule_encode_ops(ffi.from_buffer("double[]", x), len(x), p, m, v, n, fs, T):
        raise RuntimeError("mule_encode_ops failed")
    out = (np.frombuffer(ffi.buffer(m[0], 4 * n[0]), np.int32).copy(),
           np.frombuffer(ffi.buffer(v[0], 4 * n[0]), np.uint32).copy(),
           np.frombuffer(ffi.buffer(fs[0], 8 * (T[0] + 1)), np.int64).copy())
    for q in (m[0], v[0], fs[0]):
        lib.mule_free(q)
    return out


TRACE_FIELDS = {
    "coef": ["kind", "op", "frame", "ch", "type", "band", "line", "ac", "tail1", "tail2", "inter", "e",
             "yprev", "mag", "ctx", "pm", "level", "x256", "lam1e4", "tstate"],
    "energy": ["kind", "op", "frame", "ch", "type", "band", "q", "pred", "r", "ctx", "alpha", "group",
               "key", "qprev", "ms", "_1", "_2", "_3", "_4", "_5"],
    "band": ["kind", "op", "frame", "ch", "type", "band", "a", "ms", "group", "mask_mdb", "pow_mdb", "q",
             "k0", "k1", "flat_cdb", "peak_mdb", "_3", "_4", "_5", "_6"],
    "worst": ["kind", "op", "frame", "ch", "type", "band", "a", "ms", "group", "nmr_mdb",
              "nmr_target_mdb", "n", "_3", "_4", "_5", "_6", "_7", "_8", "_9", "_10"],
}


@_serialized_encode
def c_trace(x, params):
    """C encoder's coding operations and its measurement trace (mule_encode_trace, mule_enc.h):
    (model, val, frame_start, trace) with trace an (n, 20) int32 array, fields TRACE_FIELDS."""
    x = _stereo_input(x)
    p = c_params(params)
    m, v, fs = ffi.new("int32_t **"), ffi.new("uint32_t **"), ffi.new("int64_t **")
    tr, n, nt, T = ffi.new("int32_t **"), ffi.new("int64_t *"), ffi.new("int64_t *"), ffi.new("int *")
    if lib.mule_encode_trace(ffi.from_buffer("double[]", x), len(x), p, m, v, n, fs, T, tr, nt):
        raise RuntimeError("mule_encode_trace failed")
    out = (np.frombuffer(ffi.buffer(m[0], 4 * n[0]), np.int32).copy(),
           np.frombuffer(ffi.buffer(v[0], 4 * n[0]), np.uint32).copy(),
           np.frombuffer(ffi.buffer(fs[0], 8 * (T[0] + 1)), np.int64).copy(),
           np.frombuffer(ffi.buffer(tr[0], 80 * nt[0]), np.int32).reshape(-1, 20).copy())
    for q in (m[0], v[0], fs[0], tr[0]):
        lib.mule_free(q)
    return out


@_serialized_encode
def c_analyze(x, params, qoffset=None, stereo_mode=None):
    """Experimental analysis: (model, val, frame_start, frame_bits, trace).

    frame_bits contains ideal model cost per frame. qoffset and stereo_mode follow c_encode;
    with both None, the unmodified legacy analysis entry point is used.
    """
    if params.rd_lambda <= 0:
        raise ValueError("two-pass analysis requires rd_lambda > 0")
    x = _stereo_input(x)
    q, mode, stereo = _offset_mode(x, qoffset, stereo_mode)
    p = c_params(params)
    m, v, fs, fb, tr = (ffi.new("int32_t **"), ffi.new("uint32_t **"), ffi.new("int64_t **"),
                        ffi.new("double **"), ffi.new("int32_t **"))
    n, nt, T = ffi.new("int64_t *"), ffi.new("int64_t *"), ffi.new("int *")
    qptr = ffi.from_buffer("double[]", q) if q is not None else ffi.NULL
    if stereo:
        rc = lib.mule_encode_analyze_c(
            ffi.from_buffer("double[]", x), len(x), p, qptr,
            ffi.from_buffer("uint8_t[]", mode) if mode is not None else ffi.NULL,
            m, v, n, fs, T, fb, tr, nt)
    else:
        rc = lib.mule_encode_analyze(ffi.from_buffer("double[]", x), len(x), p, qptr,
                                     m, v, n, fs, T, fb, tr, nt)
    if rc:
        raise RuntimeError(f"mule_encode_analyze failed ({rc})")
    try:
        return (np.frombuffer(ffi.buffer(m[0], 4 * n[0]), np.int32).copy(),
                np.frombuffer(ffi.buffer(v[0], 4 * n[0]), np.uint32).copy(),
                np.frombuffer(ffi.buffer(fs[0], 8 * (T[0] + 1)), np.int64).copy(),
                np.frombuffer(ffi.buffer(fb[0], 8 * T[0]), np.float64).copy(),
                np.frombuffer(ffi.buffer(tr[0], 80 * nt[0]), np.int32).reshape(-1, 20).copy())
    finally:
        for pointer in (m[0], v[0], fs[0], fb[0], tr[0]):
            lib.mule_free(pointer)
