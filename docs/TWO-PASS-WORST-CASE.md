# Experimental two-pass worst-case policy

## Status and scope

This branch contains an **encoder-only research prototype** for offline, per-frame quality
offset selection. It is aimed at reducing threshold-excess outliers rather than merely
ranking MULE against another codec. It is not a validated transparency model and it is not a
replacement for ABX listening tests.

The ordinary encoder remains the default. With no offsets, the original `mule_encode` entry
point is still called; tests compare the Ogg bytes, coding operations and legacy trace,
including with the causal rate leveler enabled. The MULE v5 bitstream and decoder are
unchanged. `TwoPassConfig` is separate from the frozen `Params` structure, so the C ABI and
existing parameter JSON files are not extended.

SQAM results produced by this work are local R&D material only. Nothing in this prototype
grants redistribution rights for SQAM audio or decoded derivatives.

## Encoder interfaces

`core/mule_enc.h` adds two experimental APIs:

- `mule_encode_q(..., qoffset, ...)`: encode an ordinary MULE stream with one additive `q_db`
  offset per frame. For `L` stereo frames, the required length is
  `T = (L + 1023) / 1024 + 1`, including the final padding frame.
- `mule_encode_analyze(..., qoffset, ..., frame_bits, trace, ...)`: return the coding
  operations, ideal model bits per frame and measurement trace. It requires `rd_lambda > 0`.

Passing `NULL` offsets to the analysis API analyzes the unmodified settings. Python exposes
these as `native.c_encode(..., qoffset=...)` and `native.c_analyze(...)`; omitting `qoffset`
preserves the old call path.

Analysis adds trace records of kind 3 after each coded band. They contain the actual emitted
TCQ error divided by `mask * n`, in `1000*log10` units, plus the corresponding target-masked
ratio and the band length. NFLEV analysis cost is accumulated separately in
`ops_t.analysis_bits`; it does not move the legacy causal leveler or alter its trace.

The C measurement trace has global state. Analysis calls must remain sequential.

## Offset optimization

`py/mule/twopass.py` implements the offline policy:

1. Disable the causal leveler for the experimental policy and keep the Opus allocation target
   fixed. Analyze a symmetric grid of global quality offsets around the base `q_db`.
2. For every candidate and frame, record ideal bits and an encoder-side exposure proxy:
   - coded bands use kind-3 actual TCQ error/(mask*n);
   - zero-bit bands approximate the noise-filled reconstruction with original power/mask
     from kind-2 records.
3. Convert exposure to dB above the absolute mask. With margin `m`, define the stable 1 dB
   softplus `s = log(1 + exp(exposure_db - m))`. It approximates the positive excess above the
   margin but remains strictly monotone below it, avoiding zero-cost ties between all
   below-threshold candidates. A frame costs
   `mean_weight * mean(s) + worst_weight * max(s)^2`. Adjacent offset changes add
   `transition_weight * (q[t] - q[t-1])^2`.
4. Use a dynamic program over frames and candidate offsets. A geometric bisection of the
   Lagrangian rate weight approaches the target bits. Greedy single-frame moves with exact
   cost deltas handle equal-cost paths that the Lagrangian solves jump over.
5. Always retain the nearest-to-zero offset path as a baseline. Among refined paths inside
   `rate_tolerance`, select the lowest exposure/transition cost; if none is inside the
   tolerance, select the closest predicted rate.
6. Encode the selected offsets through `mule_encode_q`, then independently reanalyze that
   path. The JSON report contains candidates, selected offsets, predicted and actual payload
   rates, reanalysis, and the zero-offset analysis. Selection tie-breaks use unweighted path
   cost. `rate_weight_start` records the Lagrangian starting point; `rate_weight` is null when
   greedy refinement changed the path. Estimated selected exposures are named as estimates,
   and rate/refinement warnings are explicit.

Despite the name, this is not literally two encodes: it performs several candidate analyses,
the final encode and usually a selected-path reanalysis.

### Exact iterative path search (opt-in)

`path_iterations > 0` activates `py/mule/pathsearch.py` instead of returning the table-DP path
directly:

1. Every constant-offset path from the initial grid is already an exact full-path measurement
   and becomes an initial incumbent candidate.
2. Up to three DP starts with different transition penalties are reanalyzed as complete paths.
3. In each round, the highest-cost source frames of the measured incumbent are probed; the final
   padding frame is excluded. Single-frame alternatives are ordered by their estimated cost.
4. Every new proposal is analyzed as a **complete signal**, so adaptive models, prediction and
   other suffix effects are measured rather than assumed independent. Paths are cached by their
   offset bytes.
5. A proposal is accepted only on a strict improvement of the measured key: paths within the
   ideal-bit rate tolerance compare exposure/transition cost then rate error; other paths compare
   rate error then cost. The best proposal of the round is retained, never merely the last one.

`path_max_evaluations` bounds new whole-signal analyses beyond the initial grid (default 24);
`path_probe_frames` bounds frames probed per round (default 4). Cache hits and initial constant
paths do not consume that budget, including after the cap is reached. `path_unique_measured_paths`
includes those initial constants. `no_improvement_in_probed_neighborhood` means convergence only
within the probed moves, not a global optimum. Exhausting the round/evaluation budget retains the
best actually measured path and emits a warning. `path_rounds_started` and
`path_iterations_completed` distinguish partial rounds. History keeps evaluation-time incumbents
and appends distinct `round_promotion` events with `promoted_from`/`incumbent_after`, so it can be
replayed chronologically. The cache stores per-frame arrays, so its memory is O(unique measured
paths × frames).

## Command line

```sh
.venv/bin/python tools/mule_enc.py \
  --bitrate 160 --no-replaygain \
  --two-pass-worst-case \
  --two-pass-range-db 2 --two-pass-step-db 1 \
  --two-pass-margin-db 0 --two-pass-transition-weight 0.05 \
  --two-pass-path-iterations 2 --two-pass-path-max-evaluations 24 \
  --two-pass-path-probe-frames 4 \
  --two-pass-report /tmp/mule-two-pass.json \
  input.wav output.mule
```

`--two-pass-report` requires `--two-pass-worst-case`. Without the opt-in flag, none of these
options changes the encoding path. Path iteration default is zero, which preserves the original
table-DP behavior and performs no path-search analyses.

## Local evaluation harness

`eval/twopass_eval.py` compares three variants on the same excerpt:

- `production`: the current `mule-prPN_<rate>` settings;
- `fixed`: the same settings with `rc_k=0` and fixed Opus allocation;
- `two_pass`: the offline policy, targeting the measured fixed payload rate with otherwise
  identical settings.

It writes to a **new** directory and refuses to overwrite an existing campaign. Example:

```sh
.venv/bin/python -u eval/twopass_eval.py \
  --output data/twopass-worst-case-example \
  --items sqam24 sqam59 --rates 160 --jobs 2 \
  --range-db 2 --step-db 1 --lambda-iterations 12 \
  --path-iterations 2 --path-max-evaluations 24 --path-probe-frames 4
```

The CSV reports actual audio-packet kb/s, SNR/NMR, ADF, PEAQ ODG basic/advanced, ViSQOL and
Zimtohrli. `rate_matched` is true only within 2% actual-payload-rate tolerance. Mismatched rows
are descriptive and must not be used for controlled rate-quality conclusions. Optional CSV fields
`path_iterations_completed`, `path_rounds_started`, `path_converged`, `path_analysis_calls` and
`path_stop_reason` expose the exact search budget and outcome. These are external metrics, not
listening results.

## Verification

The dedicated tests cover zero-offset binary/operation/trace identity, offset validation,
exposure units and below-margin monotonicity, independent signed-TCQ reconstruction, rate
targeting, equal-cost refinement, selection inside rate tolerance, transition suppression,
deterministic decoding, empty/one-sample input and the CLI. `tests/test_pathsearch.py` additionally
covers measured suffix effects, best-incumbent retention, budget exhaustion, no-improvement
convergence, invalid measurements, configuration validation, deterministic iterative encoding and
exact analysis-call budgets. `tests/vectors/two-pass-default.json` freezes default-zero Ogg,
offsets and report values, including the original floating-point target association on a
3-sample input. `tests/vectors/two-pass-parent.json`
contains Ogg/operation/legacy-trace SHA-256 golden values generated from parent commit `6c1d70d`;
the cases include multiple keyframes, short frames and a short input. The full test suite and
encoder edge fuzzer are run before reporting results.

## Smoke-05 result

The corrected signed-TCQ/softplus screen completed all six rows without errors. On both excerpts,
the policy selected only zero offsets and was therefore bit-identical to the fixed single-pass
encoder:

| Excerpt | Fixed kb/s | Two-pass kb/s | Actual rate matched | Result |
|---|---:|---:|---|---|
| sqam24 | 89.137 | 89.137 | yes | identical; all offsets zero |
| sqam59 | 122.643 | 122.643 | yes | identical; all offsets zero |

Production was not rate-matched (124.620 kb/s on sqam24 and 132.664 kb/s on sqam59), so its
metric differences are not controlled comparisons. The two-pass reports had no rate warnings.
A post-review provenance/warning change was followed by a current-code recheck: both Ogg streams
remained byte-identical to fixed, with null manual-baseline lambda fields. **This is a negative
result, not evidence of improvement or transparency.** A broader campaign is not justified until
the policy demonstrates a non-zero, measured benefit on debugging excerpts.

## Exact path-search smoke-01 result

`data/twopass-path-exact-smoke-01` completed all six rows without errors. Each excerpt used 17 new
whole-signal analyses: one uncached DP start plus 16 single-frame proposals; two other DP starts
were cache hits. Including the five initial constant paths, 22 unique measured paths were cached.
No proposal was promoted, no warning was emitted, and both histories replay chronologically.

| Excerpt | Fixed / iterative kb/s | Actual rate matched | Rounds started / completed | Stop reason | Final offsets |
|---|---:|---|---|---|---|
| sqam24 | 89.137 / 89.137 | yes | 1 / 1 | no improvement in probed neighborhood | all zero |
| sqam59 | 122.643 / 122.643 | yes | 1 / 1 | no improvement in probed neighborhood | all zero |

The best isolated alternatives slightly improved exposure but lost after transition cost:

| Excerpt | Frame / offset | Exposure delta | Isolated transition cost | Total cost delta |
|---|---|---:|---:|---:|
| sqam24 | 737 / +1 dB | −0.000143 | 0.1 | +0.099857 |
| sqam59 | 808 / −1 dB | −0.000185 | 0.1 | +0.099815 |

Thus the exact state-aware search strengthens the default negative result **only for the probed
single-frame neighborhood**. Four frames per excerpt and two excerpts are not global evidence.
In particular, isolated interior moves pay two transition boundaries; short multi-frame window
moves are the next useful experiment because they can amortize that cost and measure different
suffix interactions. Ideal-bit rate matching still does not calibrate final payload bytes.

## Limitations and interpretation

- Exposure is a proxy, not a psychoacoustic validation or an ABX result. The softplus cost is
  monotone below the margin, but the weighted sum can still trade worst exposure against mean
  exposure, transitions or rate; it is not a strict minimax optimization.
- Zero-bit noise filling and coded-zero noise are approximations. A constant zero-bit term can
  dominate the reported worst value and hide changes in coded bands.
- Initial candidate tables are path-independent. The default selected-path reanalysis can differ
  from their sum. Iterative search measures complete proposals, but only budgeted single-frame
  neighbors of the incumbent; it is not an exhaustive causal optimization.
- Ideal model bits do not exactly predict final packet bytes, container overhead, actual
  average rate or peak packet rate. Targeting measured fixed payload kb/s with ideal candidate
  bits leaves a calibration error.
- Greedy refinement has quadratic worst-case complexity in the frame count (and also depends
  on the candidate count). Exact path search additionally costs one full analysis per uncached
  proposal and caches per-frame arrays. Both are intended for excerpts, not whole-track production.
- Analysis is excerpt-local and sequential; it does not imply whole-track lookahead.
- External metric differences on one or two excerpts do not establish general improvement or
  listening transparency. A broader, frozen evaluation and original-vs-decoded ABX tests are
  required for those claims.
