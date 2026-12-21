# Encoder-only stereo window optimization

## Scope and compatibility

`py/mule/stereo.py` is an experimental optimizer for decisions already representable in MULE v5.
It does not change the bitstream syntax or decoder. The ordinary `native.c_encode` / `mule_encode`
path remains the default, and the existing parent/default golden tests must remain identical.

Two decision variables are optimized:

- additive `q_db` offsets independently for the two **coded channels**;
- a per-frame stereo mode: `0 = auto`, `1 = forced L/R`, `2 = forced M/S`.

Offsets apply to coded channels, not necessarily physical left/right: channel 0 is L in an L/R
band but M in an M/S band, and channel 1 is respectively R or S. Modes are per frame; independent
per-band M/S flags are not yet optimized.

## Additive C and Python APIs

`core/mule_enc.h` adds:

- `mule_encode_qc(..., qoffset, stereo_mode, ...)`;
- `mule_encode_analyze_c(..., qoffset, stereo_mode, ...)`.

`qoffset` contains `2*T` interleaved doubles, channel 0 then channel 1 for each frame.
`stereo_mode` is optional and contains `T` bytes with values 0, 1 or 2. The previous
`mule_encode_q` and `mule_encode_analyze` APIs are unchanged.

Python `native.c_encode` and `native.c_analyze` accept:

- `qoffset` with shape `(T,)`: legacy shared-offset API;
- `qoffset` with shape `(T, 2)`: independent coded-channel offsets;
- `stereo_mode` with shape `(T,)`: per-frame mode, with zero offsets if `qoffset` is omitted.

The C target is now `frame_t.tq[2]`. Legacy calls compute one shared target with the original
floating-point expression and assign it to both entries. Every allocation, guard, RD and trace
use then selects `tq[c]`.

## Exact window search

For a target payload rate, the optimizer disables the causal leveler and fixes the Opus
allocation target, as in the two-pass prototype. It performs complete causal analyses with
`native.c_analyze` and measures ideal frame bits plus the existing exposure proxy independently
for each coded channel.

1. Initial candidates cover auto/L/R/M/S at zero offset, shared quality offsets, and independent
   channel-offset pairs. Every new analysis counts against `max_evaluations`, including these
   initial candidates.
2. The best measured path is selected by the same key as `pathsearch`: paths inside the ideal-bit
   rate tolerance compare exposure/transition cost then rate error; other paths compare rate error
   then cost.
3. Each round probes the highest-cost windows. Proposals change the mode, one channel's quality,
   both channels' quality, or the channel balance over a multi-frame window. Offsets are clipped
   to `range_db`.
4. Every new proposal is analyzed as a complete signal, capturing adaptive models, prediction and
   suffix state. Paths are cached by mode/offset bytes; cache hits do not consume the analysis
   budget, including at the cap.
5. A strict measured improvement is required. The best proposal is promoted through a distinct
   `round_promotion` history event; the best actually measured path is retained at every cap.

The final padding frame is excluded from local windows. `rounds_started` and
`iterations_completed` distinguish partial rounds. `no_improvement_in_probed_neighborhood` is not
a global optimality claim. History records evaluation-time incumbents and `promoted_from` links so
it can be replayed chronologically. Exposure summaries use `channel_weight` and also include
per-channel worst/mean values, so endpoint weights cannot hide the other channel in the JSON.

Transition cost is the sum of squared per-channel offset changes plus
`mode_transition_weight` per mode boundary. Windows amortize these boundary costs compared with
isolated single-frame moves.

## Command line

```sh
.venv/bin/python tools/mule_enc.py \
  --bitrate 128 --no-replaygain \
  --stereo-optimize \
  --stereo-range-db 2 --stereo-step-db 1 \
  --stereo-rounds 2 --stereo-max-evaluations 48 \
  --stereo-probe-windows 2 --stereo-window 4 \
  --stereo-report /tmp/stereo.json \
  input.wav output.mule
```

`--stereo-report` requires `--stereo-optimize`. Stereo optimization and
`--two-pass-worst-case` are mutually exclusive. ReplayGain and the ordinary decoder work on the
resulting stream unchanged.

## Local evaluation

`eval/stereo_eval.py` compares `fixed`, `production` and `stereo` on the same excerpt. Fixed uses
`rc_k=0` and fixed Opus allocation; stereo targets its measured payload rate. The harness writes
only to a new directory and records source/binary hashes, actual payload rates, `rate_matched` at
2%, external metrics, search budget, stop reason and mode counts. Only `rate_matched=True` rows
are controlled comparisons; mismatched rows are descriptive and cannot support rate-quality
conclusions.

```sh
.venv/bin/python -u eval/stereo_eval.py \
  --output data/stereo-window-smoke-01 \
  --items sqam24 sqam49 sqam50 sqam57 sqam59 sqam65 sqam69 sqam70 \
  --rates 128 --jobs 2 \
  --rounds 2 --max-evaluations 48 --probe-windows 2 --window 4
```

SQAM material remains local R&D only. External metrics and this proxy are not ABX results. NMR
and Zimtohrli average channels, so stereo-image evaluation also needs mid/side measurements,
ILD/ITD/correlation and headphone listening tests.

## Smoke-01 results

`data/stereo-window-smoke-01` completed 18/18 rows without errors. All six stereo rows are inside
the 2% actual-rate marker, but that is a tolerance, not exact rate equality. Deltas below are
stereo minus fixed; positive ODG/ViSQOL is better, while positive Zimt percent is worse.

| Excerpt | Rate delta | ODG delta | ViSQOL delta | Zimt delta | Selected decision |
|---|---:|---:|---:|---:|---|
| sqam24 | 0.000% | 0.000 | 0.00000 | 0.000% | unchanged, all offsets zero |
| sqam49 | +0.257% | −0.010 | −0.00140 | +0.952% | auto; channel 1 at −1 dB |
| sqam57 | +0.068% | −0.001 | +0.00025 | −0.212% | four L/R frames; evaluation cap |
| sqam59 | −0.978% | −0.005 | +0.00161 | −0.138% | all L/R; initial promotion |
| sqam65 | +0.185% | −0.008 | −0.00091 | +0.846% | auto with channel-offset windows; cap |
| sqam70 | +0.150% | +0.003 | +0.00008 | +0.071% | four L/R frames plus offset windows; cap |

Mean deltas over the six excerpts are −0.053% rate, −0.0035 ODG basic, −0.00317 advanced ODG,
−0.000062 ViSQOL, +0.253% Zimt distance and −0.081 dB SNR. Thus there is no aggregate improvement.
The proxy and external metrics also disagree on several individual items.

Additional mid/side measurements were reproduced with the exact screen parameters and verified
against `actual_audio_bytes`:

| Excerpt | Mid SNR delta | Side SNR delta | ILD delta | Correlation delta |
|---|---:|---:|---:|---:|
| sqam49 | −0.037 dB | +0.248 dB | +0.0032 dB | +0.0000026 |
| sqam59 | −0.369 dB | −0.379 dB | −0.0116 dB | −0.00133 |
| sqam65 | −0.379 dB | +0.297 dB | −0.0053 dB | +0.000636 |
| sqam70 | −0.020 dB | −0.010 dB | −0.0024 dB | −0.000097 |

`sqam59` therefore buys its 0.98% rate saving with a small measured mid/side cost; it is not a
clean efficiency win. `sqam49` and `sqam65` trade mid against side rather than improving both.
All search histories replay to the selected path, and provenance includes the optimizer and its
imported dependencies.

**Decision: rejected by the author after this screen.** The rate and quality differences are not
significant enough to justify modifying the encoder. The prototype remains opt-in and uncommitted
only for experimental traceability; it must not be integrated into production. Independent
per-band M/S flags are not justified by this screen either.

## Verification and limits

`tests/test_stereo.py` covers zero-offset and auto-mode identity, independent comparisons with
legacy forced L/R and M/S encoders, asymmetric offsets, deterministic decoding, shape/mode
validation, analysis budgets, history replay, initial-only search, transition amortization and
the CLI. The complete existing suite must remain green.

This is a budgeted local search over per-frame modes and coded-channel offsets, not a global
optimizer or a validated psychoacoustic model. Ideal-model bits do not exactly predict final
packet bytes or peak packet rate. Analysis is sequential because the C measurement trace has
global state, and the cache stores per-frame arrays for each unique measured path.
