/* MULE encoder, the reference encoder: audio (44.1 kHz stereo, double) to a complete Ogg MULE
 * file in memory. Floating point is fine here: only the decoder must be exact (core/dec.c).
 *
 * Per frame of 1024 samples: block type (transient detector), forward MDCT, psychoacoustic masks
 * per band, stereo choice per band, energies, allocations (from the masks, then a
 * rate-distortion choice with exact model costs), TCQ levels (Viterbi), all as "coding
 * operations"; then packets of up to 4 frames are rANS-coded (core/rans.c) and put in Ogg pages.
 *
 * This file: the settings, the coding operations, the measurement trace, the coding of one frame
 * and the API (core/mule_enc.h). The other modules are listed in core/enc_int.h. */
#include "enc_int.h"

static const int ALPHAS[4] = {0, 16, 26, 31};          /* energy prediction weights (spec 5.1) */

/* The production settings (core/mule_enc.h documents each). */
void mule_enc_defaults(mule_enc_params *p)
{
    memset(p, 0, sizeof *p);
    p->q_db = -7.0;             /* about 128 kb/s on a music library (tools/mule_enc.py) */
    p->keyframe = 40;
    p->groups = 0;              /* adaptive */
    p->group_db = 12.0;         /* with group_mode 1 (eval/results/N-LOG.md, 20/11/2026) */
    p->stereo = 0;              /* auto */
    p->ath_db = 0.0;
    p->tonal_all = 0;
    p->low_db = 15.0;            /* this and the six below: Zimtohrli tuning (N-LOG.md, 22/11/2026) */
    p->mid_db = 6.1;
    p->mid_hi = 17;
    p->ton_scale = 20.0;
    p->tcap_db = 15.3;
    p->alloc_auto = 1;
    p->alloc_hyst = 1;
    p->fft_tonal = 1;
    p->fft_noise_db = 3.4;
    p->rd_lambda = 2.42;
    p->tcq_lam = 0.3;
    p->tcq_rd = 1;              /* axes 1 and 3 (eval/results/E-LOG.md) */
    p->tcq_rdl = 0.48;
    p->fine_p = 8.0;
    p->fine_w = 1;
    p->fine_nb = 12;
    p->pre_db = 9.7;            /* axis 2 (eval/results/E2-LOG.md) */
    p->nf_bias = 1;             /* noise-filled bands 1.5 dB lower (N-LOG.md, Zimtohrli, 21/11/2026) */
    p->tcq_states = 64;         /* format v3 (eval/results/B-LOG.md, C-LOG.md) */
    p->tcq_chain = 1;
    p->coef_a8 = 1;
    p->tcq_rd_states = 8;       /* encoder speed x2, same quality (eval/results/B-LOG.md) */
    p->tg = 1;                  /* zero-bit tonal bands: the guard (format v4, N-LOG.md) */
    p->tg_db = 6.0;
    p->tg_a = 1;
    p->tg_band = 0;
    p->nf_top = NB;
    p->eg = 1;                  /* envelope guard (N-LOG.md, Garbage, 21/11/2026) */
    p->eg_band = 16;
    p->eg_db = 5.0;             /* 6 at first; 5 adopted with nf_bias 1 (N-LOG.md, Zimtohrli) */
    p->eg_a = 1;
    p->nf_off_db = -6.0;        /* v4: the zeros' noise 6 dB under the measured level (N-LOG.md) */
    p->spread_mode = 3;         /* Schroeder, then Terhardt beyond 2 Bark (N-LOG.md, 20/11/2026) */
    p->sp_dz = 2.0;
    p->dyn_a = 0.0;
    p->tg_ton = 5.0;
    p->tr_db = 8.5;             /* 10 before 20/11/2026 (eval/results/N-LOG.md) */
    p->group_mode = 1;          /* adaptive grouping per frequency region (N-LOG.md) */
    p->short_db = 0.0;
    p->tr_hf = 1;               /* highs transient detector, 22/11/2026 (eval/results/N-LOG.md) */
    p->tr_hf_fc = 8000.0;
    p->tr_hf_db = 6.0;          /* 8.5 before the v5 (N-LOG.md, the corrected detector) */
    p->tr_hf_ton = 10.0;        /* tonal veto (v5: Belenos) */
    p->tr_decay_db = 1.0;       /* 3 before 22/11/2026 (the voice's glottal pulses) */
    p->tr_pitch = 0.7;          /* exhale's pitch veto, 26/11/2026 (eval/results/B9-REPORT.md 11, 16) */
    p->tns_k = 1.0;             /* TNS gain as a temporal cue, 26/11/2026 (B9-REPORT.md 13, 16) */
    p->ath_rel_db = 0.0;        /* off: being measured (23/11/2026) */
    p->ath_ref_db = -14.0;
    p->ath_rel_rel = 0.5;
    p->bf_rel_db = 0.0;         /* band floor off */
    p->bf_snr_db = 0.0;
    p->rc_k = 0.0;              /* rate leveler off */
    p->rc_tau = 200.0;
    p->rc_max = 9.0;
    p->rc_r0 = 76.4;
    p->rc_slope = 9.21;
    p->opa_mode = 0;            /* Opus' band allocation off */
    p->opa_eta = 0.8;
    p->opa_k = 1.0;
    p->opa_alpha = 0.5;
    p->hf_db = 0.0;             /* high-band tilt off */
    p->hf_band = 16;
    p->zh_db = 0.0;             /* on/off hysteresis off */
    p->zh_keep_db = 0.0;
}

/* ---------------------------------------------------------------- measurement trace */

trace_t *mule_enc_trace;
int mule_enc_trace_worst;       /* experimental analysis: add actual coded-band error records */

/* See enc_int.h. */
void trace_add(const int32_t *rec)
{
    trace_t *t = mule_enc_trace;
    if (t->err)
        return;
    if (t->n == t->cap) {
        int64_t cap = t->cap ? 2 * t->cap : 1 << 16;
        int32_t *r = realloc(t->r, sizeof(int32_t) * MULE_TRACE_W * (size_t)cap);
        if (!r) {
            t->err = 1;
            return;
        }
        t->r = r;
        t->cap = cap;
    }
    memcpy(t->r + MULE_TRACE_W * t->n++, rec, sizeof(int32_t) * MULE_TRACE_W);
}

/* ---------------------------------------------------------------- coding operations */

/* See enc_int.h. */
int ops_add(ops_t *o, int32_t m, uint32_t v)
{
    if (o->err)
        return -1;
    if (o->n == o->cap) {
        int64_t c = o->cap ? 2 * o->cap : 1 << 16;
        int32_t *nm = realloc(o->m, sizeof *nm * (size_t)c);
        if (!nm) {
            o->err = 1;
            return -1;
        }
        o->m = nm;                              /* kept at once: the old block is gone */
        uint32_t *nv = realloc(o->v, sizeof *nv * (size_t)c);
        if (!nv) {
            o->err = 1;
            return -1;
        }
        o->v = nv;
        o->cap = c;
    }
    o->m[o->n] = m;
    o->v[o->n] = v;
    o->n++;
    return 0;
}

/* A residual d of the energy or allocation alphabets (spec 5.4): -7 .. 7 as symbols 0 .. 14,
 * else the escape 15, an Exp-Golomb magnitude from 8 and a sign bit. */
static void signed_ops(ops_t *o, int stream, int ctx, int d)
{
    if (d >= -7 && d <= 7) {
        put(o, stream, ctx, d + 7);
        return;
    }
    put(o, stream, ctx, 15);
    uint32_t v = (uint32_t)(abs(d) - 8);
    int k = ilog2(v + 1);
    put(o, MULE_S_EAESC, 0, k);
    if (k)
        raw(o, k, v + 1 - (1u << k));
    raw(o, 1, d < 0);
}

/* ---------------------------------------------------------------- frame coding */

/* The encoder's copy of the decoder's state, plus the pre-echo control's last masks. */
typedef struct {
    int qprev[2][NB], aprev[2][NB];
    int anom[2][NB];            /* erd: the allocations before energy_rd's shifts (hysteresis) */
    int ylong[2][F], qlong[2][NB], along[2][NB], lvalid[2];
    double premask[2][NB];      /* encoder-only: last long frame's mask (pre-echo control) */
    int have_pre;
} state_t;

/* One frame's analysis, shared by the steps of encode_frame. */
typedef struct {
    int type, key;              /* block type (0 long, 1 short), first frame of a key packet */
    int ng;                     /* groups of windows (1 in a long frame) */
    group grp[MULE_N_SUB];
    double P[2][MULE_N_SUB][NB];        /* power per coefficient, per channel, group, band */
    double FL[2][MULE_N_SUB][NB];       /* flatness (dB) */
    double MK[2][MULE_N_SUB][NB];       /* masking threshold per coefficient */
    double PM[MULE_N_SUB][NB][2];       /* the same powers in M/S */
    int ms[NB];                         /* stereo per band: 1 M/S, 0 L/R */
    double Y[2][F];                     /* the coded vectors (M/S or L/R) */
    int Q[2][MULE_N_SUB][NB];           /* energies (spec 5.1: 1.5 dB steps) */
    int ai;                             /* energy prediction weight, index in ALPHAS */
    double tq[2];                       /* per-coded-channel noise target relative to the mask */
} frame_t;

/* The mask that band b's noise must stay under in channel c, group g (in M/S, the lower of the
 * two channels'). */
static double band_mask(const frame_t *f, int c, int g, int b)
{
    return f->ms[b] ? (f->MK[0][g][b] < f->MK[1][g][b] ? f->MK[0][g][b] : f->MK[1][g][b])
                    : f->MK[c][g][b];
}

/* The block type, and in a short frame the groups of windows: a new group where a region of the
 * window's 128 lines changes level by more than group_db between two windows, a region that holds
 * something (within 40 dB of the louder window), or always, or never (groups = 8, 1); sent as a
 * 7-bit mask. group_mode 0: one region, the whole window; 1 (N-LOG.md): four, 0-1.4, 1.4-4.1,
 * 4.1-8.3 kHz and above, as an attack in the highs under a loud bass hardly moves the whole
 * window's level. (A change of the whole window's level beyond group_db implies one of a region,
 * the rule of mode 0 is thus contained in mode 1's.) */
static void frame_groups(const mule_enc_params *pr, double X[2][F], frame_t *f, ops_t *o)
{
    f->ng = 0;
    put(o, MULE_S_BTYPE, 0, f->type);
    if (!f->type) {
        f->grp[f->ng++] = (group){0, 0, 1};
        return;
    }
    static const int REGIONS[2][5] = {{0, 128}, {0, 8, 24, 48, 128}};
    const int *rg = REGIONS[pr->group_mode == 1];
    int nr = pr->group_mode == 1 ? 4 : 1;
    double db[MULE_N_SUB], rdb[MULE_N_SUB][4];
    for (int k = 0; k < MULE_N_SUB; k++) {
        double e = 0, er[4] = {0, 0, 0, 0};
        for (int c = 0; c < 2; c++)
            for (int r = 0; r < nr; r++)
                for (int i = rg[r]; i < rg[r + 1]; i++) {
                    double v = X[c][k * 128 + i];
                    e += v * v;
                    er[r] += v * v;
                }
        db[k] = 10 * log10(e + 1e-20);
        for (int r = 0; r < nr; r++)
            rdb[k][r] = 10 * log10(er[r] + 1e-20);
    }
    uint32_t mask = 0;
    int k0 = 0;
    for (int k = 1; k < MULE_N_SUB; k++) {
        int split = pr->groups == 8;
        if (pr->groups == 0) {
            double top = db[k] > db[k - 1] ? db[k] : db[k - 1];
            for (int r = 0; r < nr && !split; r++) {
                double hi = rdb[k][r] > rdb[k - 1][r] ? rdb[k][r] : rdb[k - 1][r];
                split = hi > top - 40 && fabs(rdb[k][r] - rdb[k - 1][r]) > pr->group_db;
            }
        }
        if (split) {
            f->grp[f->ng++] = (group){1, k0, k};
            k0 = k;
            mask |= 1u << (k - 1);
        }
    }
    f->grp[f->ng++] = (group){1, k0, MULE_N_SUB};
    raw(o, 7, mask);
}

/* The prediction gain (dB) of an order-4 LPC over the n values v (Levinson-Durbin; TNS's
 * criterion: a temporal envelope that is not flat within the window). */
static double lpc_gain_db(const double *v, int n)
{
    double r[5] = {0}, a[5] = {1}, err;
    for (int k = 0; k <= 4; k++)
        for (int i = k; i < n; i++)
            r[k] += v[i] * v[i - k];
    if (r[0] <= 0)
        return 0;
    err = r[0];
    for (int i = 1; i <= 4; i++) {
        double acc = r[i];
        for (int j = 1; j < i; j++)
            acc += a[j] * r[i - j];
        double k = -acc / err, t[5];
        for (int j = 0; j < i; j++)
            t[j] = a[j];
        for (int j = 1; j < i; j++)
            a[j] = t[j] + k * t[i - j];
        a[i] = k;
        err *= 1 - k * k;
        if (err <= r[0] * 1e-9)
            break;
    }
    return 10 * log10(r[0] / err);
}

/* Per (channel, group, band): power, flatness (from the FFT powers PW with fft_tonal), M/S
 * powers, then the masks (fine masks in long frames) and the pre-echo control (a long frame's
 * mask may rise by at most pre_db over the previous long frame's). */
static void frame_analysis(const mule_enc_params *pr, const psy_t *py, double X[2][F],
                           double PW[2][F], frame_t *f, state_t *s)
{
    for (int g = 0; g < f->ng; g++)
        for (int b = 0; b < NB; b++) {
            const group *gr = &f->grp[g];
            int n = band_n(gr, b), nw = f->type ? gr->k1 - gr->k0 : 1, w = n / nw;
            double pm0 = 0, pm1 = 0;
            for (int c = 0; c < 2; c++) {
                double sum = 0;
                double col[176];
                for (int i = 0; i < w; i++)
                    col[i] = 0;
                for (int i = 0; i < n; i++) {
                    int idx = coef_index(gr, b, i);
                    double v = X[c][idx];
                    sum += v * v;
                    col[i % w] += pr->fft_tonal ? PW[c][idx] : v * v;
                }
                f->P[c][g][b] = sum / n;
                for (int i = 0; i < w; i++)
                    col[i] /= nw;
                f->FL[c][g][b] = flatness_db(col, w);
            }
            for (int i = 0; i < n; i++) {
                int idx = coef_index(gr, b, i);
                double l = X[0][idx], r = X[1][idx];
                double mm = (l + r) / sqrt(2.0), ss = (l - r) / sqrt(2.0);
                pm0 += mm * mm;
                pm1 += ss * ss;
            }
            f->PM[g][b][0] = pm0 / n;
            f->PM[g][b][1] = pm1 / n;
        }
    for (int c = 0; c < 2; c++)
        for (int g = 0; g < f->ng; g++) {
            psy_masks(py, pr, f->P[c][g], f->FL[c][g], f->MK[c][g], pr->fft_tonal ? pr->fft_noise_db : 5.5);
            if (pr->fine_p > 0 && f->type == 0)
                psy_fine(py, pr, X[c], f->FL[c][g], f->MK[c][g]);
            if (pr->dyn_a > 0)
                psy_dynalloc(pr, f->P[c][g], f->MK[c][g]);
            if (pr->bf_rel_db > 0)
                psy_floor(pr, f->P[c][g], f->MK[c][g]);
            if (pr->opa_mode)
                psy_opus(pr, f->P[c][g], f->FL[c][g], f->MK[c][g]);
            if (pr->hf_db != 0)
                for (int b = pr->hf_band; b < NB; b++)
                    f->MK[c][g][b] *= pow(10, pr->hf_db * (b - pr->hf_band + 1) / (NB - pr->hf_band) / 10);
            for (int b = 0; b < NB; b++)
                if (pr->band_db[b] != 0)
                    f->MK[c][g][b] *= pow(10, pr->band_db[b] / 10);
            if (pr->tns_k > 0 && f->type == 0)
                for (int b = 0; b < NB; b++) {
                    int n = band_n(&f->grp[g], b);
                    if (n < 16)
                        continue;
                    double v[176 * 8];
                    for (int i = 0; i < n; i++)
                        v[i] = X[c][coef_index(&f->grp[g], b, i)];
                    double red = pr->tns_k * (lpc_gain_db(v, n) - 1.5);
                    if (red > 0)
                        f->MK[c][g][b] *= pow(10, -(red > 6 ? 6 : red) / 10);
                }
        }
    if (pr->pre_db > 0) {
        if (f->type == 0) {
            double up = pow(10, pr->pre_db / 10);
            for (int c = 0; c < 2; c++)
                for (int b = 0; b < NB; b++) {
                    if (s->have_pre && f->MK[c][0][b] > s->premask[c][b] * up)
                        f->MK[c][0][b] = s->premask[c][b] * up;
                    s->premask[c][b] = f->MK[c][0][b];
                }
            s->have_pre = 1;
        } else
            s->have_pre = 0;
    }
}

/* Stereo per band (stereo = 0): M/S when its perceptual entropy is lower than L/R's; or always
 * L/R (1), always M/S (2). */
static void stereo_choice(const mule_enc_params *pr, frame_t *f)
{
    for (int b = 0; b < NB; b++) {
        if (pr->stereo == 1) {
            f->ms[b] = 0;
            continue;
        }
        if (pr->stereo == 2) {
            f->ms[b] = 1;
            continue;
        }
        double w = band_n(&f->grp[0], b), lr = 0, mse = 0;
        for (int g = 0; g < f->ng; g++) {
            double mmin = f->MK[0][g][b] < f->MK[1][g][b] ? f->MK[0][g][b] : f->MK[1][g][b];
            lr += 0.5 * log2(1 + f->P[0][g][b] / f->MK[0][g][b]) * w +
                  0.5 * log2(1 + f->P[1][g][b] / f->MK[1][g][b]) * w;
            mse += 0.5 * log2(1 + f->PM[g][b][0] / mmin) * w + 0.5 * log2(1 + f->PM[g][b][1] / mmin) * w;
        }
        f->ms[b] = mse < lr - TIE_EPS;
    }
}

/* The coded vectors Y (M/S or L/R per band) and their energies Q (spec 5.1). */
static void coded_vectors(double X[2][F], frame_t *f)
{
    for (int g = 0; g < f->ng; g++)
        for (int b = 0; b < NB; b++) {
            int n = band_n(&f->grp[g], b);
            for (int i = 0; i < n; i++) {
                int idx = coef_index(&f->grp[g], b, i);
                double l = X[0][idx], r = X[1][idx];
                f->Y[0][idx] = f->ms[b] ? (l + r) / sqrt(2.0) : l;
                f->Y[1][idx] = f->ms[b] ? (l - r) / sqrt(2.0) : r;
            }
        }
    for (int c = 0; c < 2; c++)
        for (int g = 0; g < f->ng; g++)
            for (int b = 0; b < NB; b++) {
                int n = band_n(&f->grp[g], b);
                double e = 0;
                for (int i = 0; i < n; i++) {
                    double v = f->Y[c][coef_index(&f->grp[g], b, i)];
                    e += v * v;
                }
                double q = nearbyint(4 * log2(sqrt(e / n) + 1e-30));
                if (!(q >= MULE_QMIN)) q = MULE_QMIN;           /* NaN included */
                if (q > MULE_QMAX) q = MULE_QMAX;
                f->Q[c][g][b] = (int)q;
            }
}

/* The energy prediction weight of the first group (spec 5.1): the one whose residuals have the
 * smallest sum of log2(1 + |r|); 0 in a key frame. */
static void choose_alpha(const state_t *s, frame_t *f)
{
    f->ai = 0;
    if (f->key)
        return;
    double best = 1e300;
    for (int k = 0; k < 4; k++) {
        double cost = 0;
        for (int c = 0; c < 2; c++) {
            int left = s->qprev[c][0];
            for (int b = 0; b < NB; b++) {
                int pred = floor_div(ALPHAS[k] * s->qprev[c][b] + (32 - ALPHAS[k]) * left, 32);
                cost += log2(1 + abs(f->Q[c][0][b] - pred));
                left = f->Q[c][0][b];
            }
        }
        if (cost < best - TIE_EPS) {
            best = cost;
            f->ai = k;
        }
    }
}

/* The allocations of channel c, group g, from the masks: the step that puts the band's noise at
 * the mask times tq; 0 (noise filling) where the mask is above the band's energy; then the
 * hysteresis (a change of at most alloc_hyst from the previous frame is not made). */
static int allocation_clamp(double av, int *out)
{
    if (isnan(av))
        return -1;
    *out = av < 0 ? 0 : av > MULE_AMAX ? MULE_AMAX : (int)av;
    return 0;
}

static int alloc_from_masks(const mule_enc_params *pr, const frame_t *f, const state_t *s, int c,
                            int g, const int *q, int *a)
{
    const int *ap = s->aprev[c];
    int zh = (pr->zh_db > 0 || pr->zh_keep_db > 0) && !f->key;
    for (int b = 0; b < NB; b++) {
        a[b] = 0;
        double rms = pow(2.0, q[b] / 4.0);
        double target = band_mask(f, c, g, b) * f->tq[c];
        if (q[b] <= MULE_QMIN)
            continue;
        if (!isfinite(rms) || rms <= 0 || !isfinite(target) || target < 0)
            return -1;
        if (target == 0) {
            a[b] = MULE_AMAX;
            continue;
        }
        if (zh) {                               /* m: the band's energy over its noise target, dB */
            double m = 10 * log10(rms * rms / target);
            if (ap[b] == 0 ? m <= pr->zh_db : m <= -pr->zh_keep_db)
                continue;                       /* noise-filled (a = 0) */
            double av = nearbyint(MULE_A0 - 2 * log2(12 * target / (rms * rms)));
            if (av < 1)
                av = 1;
            if (allocation_clamp(av, &a[b]))
                return -1;
            continue;
        }
        if (target >= rms * rms)
            continue;                           /* noise-filled (a = 0) */
        double D = sqrt(12 * target) / rms;
        double av = nearbyint(MULE_A0 - 4 * log2(D));
        if (allocation_clamp(av, &a[b]))
            return -1;
    }
    if (pr->alloc_hyst && !f->key) {
        const int *ah = pr->erd ? s->anom[c] : ap;  /* erd: the steps, not their representation */
        for (int b = 0; b < NB; b++)
            if (a[b] > 0 && ah[b] > 0 && abs(a[b] - ah[b]) <= pr->alloc_hyst)
                a[b] = ah[b];
    }
    return 0;
}

/* The power of band b's strongest coded coefficient (channel c, group g); *sum: the band's total
 * power, if not NULL. */
static double band_peak(const frame_t *f, int c, int g, int b, double *sum)
{
    const group *gr = &f->grp[g];
    int n = band_n(gr, b);
    double peak = 0, s = 0;
    for (int i = 0; i < n; i++) {
        double v = f->Y[c][coef_index(gr, b, i)];
        s += v * v;
        if (v * v > peak)
            peak = v * v;
    }
    if (sum)
        *sum = s;
    return peak;
}

/* A band of n coefficients whose strongest (power peak, total sum) stands tg_ton dB above what a
 * noise of n lines would reach (about 2 ln n times the mean power): a lone line. */
static int lone_line(const mule_enc_params *pr, double peak, double sum, int n)
{
    return n >= 16 && peak >= (sum / n) * 2 * log(n) * pow(10, pr->tg_ton / 10);
}

/* Zero-bit tonal bands (tg, N-LOG.md): a band the masks leave at allocation 0 (noise filling)
 * that holds a lone line: its strongest coefficient at least tg_ton dB above the strongest a
 * noise of the same n lines would reach (about 2 ln n times the mean power). tg 1: the band gets
 * allocation tg_a if that line reaches the mask target minus tg_db (the line coded instead of spread
 * as flat noise over the band); tg 2: the band is sent silent. (The FFT flatness of the masks
 * misses a line that comes and goes: the crest is taken on the coded coefficients.) */
/* Envelope guard (eg): each long frame's band energy modulation per channel, in dB: the strongest
 * of the 8 short blocks of the window (Hann FFT powers, the short windows' places) over their mean;
 * set by encode_ops before encode_frame. */
static double eg_mod[2][NB];

/* eg (N-LOG.md, Garbage): a noise-filled band's energy is restituted stationary over the window,
 * while cymbals move within it; in a long frame, a band from eg_band up left at allocation 0 gets
 * eg_a when its energy peaks eg_db above its mean over the short blocks (in M/S: either channel). */
static void envelope_guard(const mule_enc_params *pr, const frame_t *f, int c, const int *q, int *a)
{
    if (!pr->eg || f->type != 0)
        return;
    for (int b = pr->eg_band; b < NB; b++) {
        if (a[b] != 0 || q[b] <= MULE_QMIN)
            continue;
        double m = f->ms[b] ? fmax(eg_mod[0][b], eg_mod[1][b]) : eg_mod[c][b];
        if (m >= pr->eg_db)
            a[b] = pr->eg_a;
    }
}

static void tonal_guard(const mule_enc_params *pr, const frame_t *f, int c, int g, int *q, int *a)
{
    const group *gr = &f->grp[g];
    for (int b = pr->tg_band; b < NB; b++) {
        if (a[b] != 0 || q[b] <= MULE_QMIN)
            continue;
        int n = band_n(gr, b);
        if (n < 16)
            continue;
        double sum, peak = band_peak(f, c, g, b, &sum);
        if (!lone_line(pr, peak, sum, n))
            continue;
        if (pr->tg == 2)
            q[b] = MULE_QMIN;
        else if (peak >= band_mask(f, c, g, b) * f->tq[c] * pow(10, -pr->tg_db / 10))
            a[b] = pr->tg_a;
    }
}

/* The rate-distortion choice of each coded band's allocation among a-1, a, a+1, band after band:
 * noise / (mask tq) + rd_lambda bits, per coefficient, the bits costed with the tracked models
 * (coefficients and the allocation's own symbol). tail1, tail2: the coefficient tails before the
 * group. */
static void alloc_rd(const mule_enc_params *pr, const frame_t *f, const state_t *s, ops_t *o,
                     int c, int g, const int *q, int *a, int inter_ok, int64_t tail1, int64_t tail2)
{
    const int *ap = pr->erd == 4 ? s->anom[c] : s->aprev[c];  /* erd 4: the nominal allocations */
    int64_t t1 = tail1, t2 = tail2;
    for (int b = 0; b < NB; b++) {
        if (q[b] <= MULE_QMIN || a[b] == 0)
            continue;
        double rms = pow(2.0, q[b] / 4.0);
        double mk = band_mask(f, c, g, b), mtq = mk * f->tq[c];
        int n = band_n(&f->grp[g], b);
        double scale = mtq * n;
        if (!isfinite(mtq) || mtq <= 0 || n <= 0 || !isfinite(scale) || scale <= 0) {
            o->err = 2;
            return;
        }
        band_in in = {f->Y[c], &f->grp[g], b, f->type, inter_ok && s->along[c][b] > 0, 0, s->ylong[c],
                      rms, 0.0, pr->tcq_lam, mtq, pr, NULL};
        double best = 1e300;
        int besta = a[b];
        int64_t bt1 = t1, bt2 = t2;
        for (int cand = a[b] - 1; cand <= a[b] + 1; cand++) {
            if (cand < 1 || cand > MULE_AMAX)
                continue;
            in.e = in.inter ? s->qlong[c][b] - q[b] + cand - s->along[c][b] : 0;
            int64_t c1 = t1, c2 = t2;
            double bits, noise;
            band_code(&in, cand, &c1, &c2, o, 0, NULL, &bits, &noise, NULL, NULL);
            int d = cand - ap[b];
            double ab = sym_bits(o, MULE_S_ALLOC, band_class(b) + 3, d >= -7 && d <= 7 ? d + 7 : 15);
            if (pr->erd == 1 || pr->erd == 2)   /* erd: the cheapest representation of the step */
                for (int dd = -1; dd <= 1; dd += 2) {
                    int e = d + dd;
                    double v = sym_bits(o, MULE_S_ALLOC, band_class(b) + 3, e >= -7 && e <= 7 ? e + 7 : 15);
                    if (v < ab)
                        ab = v;
                }
            bits += ab;
            double j = noise / scale + pr->rd_lambda * bits / n;
            if (!isfinite(j)) {
                o->err = 2;
                return;
            }
            if (j < best - TIE_EPS) {
                best = j;
                besta = cand;
                bt1 = c1;
                bt2 = c2;
            }
        }
        a[b] = besta;
        t1 = bt1;
        t2 = bt2;
    }
}

/* alloc_rd as a Viterbi over the bands (alloc_trellis): states = the 3 candidates of a coded band
 * (one, a = 0, for the others); a path carries its coefficient tails; the allocation symbol costs
 * the cheaper of its difference to the band below (frequency mode) and to the previous frame. */
static void alloc_rd_trellis(const mule_enc_params *pr, const frame_t *f, const state_t *s, ops_t *o,
                             int c, int g, const int *q, int *a, int inter_ok, int64_t tail1, int64_t tail2)
{
    const int *ap = s->aprev[c];
    double J[3], nJ[3];
    int val[3], nval[3], ns = 1, back[NB][3], vals[NB][3];
    int64_t T1[3], T2[3], nT1[3], nT2[3];
    J[0] = 0;
    val[0] = ap[0];                             /* the frequency mode's reference of band 0 */
    T1[0] = tail1;
    T2[0] = tail2;
    for (int b = 0; b < NB; b++) {
        int coded = q[b] > MULE_QMIN && a[b] > 0, nn = 0, cands[3];
        if (coded) {
            for (int cand = a[b] - 1; cand <= a[b] + 1; cand++)
                if (cand >= 1 && cand <= MULE_AMAX)
                    cands[nn++] = cand;
        } else
            cands[nn++] = a[b];
        double rms = pow(2.0, q[b] / 4.0), mk = band_mask(f, c, g, b), mtq = mk * f->tq[c];
        int n = band_n(&f->grp[g], b);
        double scale = mtq * n;
        if (coded && (!isfinite(mtq) || mtq <= 0 || n <= 0 || !isfinite(scale) || scale <= 0)) {
            o->err = 2;
            return;
        }
        for (int k = 0; k < nn; k++) {
            int cand = cands[k];
            nJ[k] = 1e300;
            nval[k] = cand;
            for (int p = 0; p < ns; p++) {
                if (J[p] >= 1e300)
                    continue;                   /* unreachable: tails and back pointer are indeterminate */
                int64_t c1 = T1[p], c2 = T2[p];
                double cost = 0;
                int dt = cand - ap[b], df = cand - val[p];
                double bt = sym_bits(o, MULE_S_ALLOC, band_class(b) + 3, dt >= -7 && dt <= 7 ? dt + 7 : 15);
                double bf = sym_bits(o, MULE_S_ALLOC, band_class(b), df >= -7 && df <= 7 ? df + 7 : 15);
                double abits = bt < bf ? bt : bf;
                if (coded) {
                    band_in in = {f->Y[c], &f->grp[g], b, f->type, inter_ok && s->along[c][b] > 0, 0,
                                  s->ylong[c], rms, 0.0, pr->tcq_lam, mtq, pr, NULL};
                    in.e = in.inter ? s->qlong[c][b] - q[b] + cand - s->along[c][b] : 0;
                    double bits, noise;
                    band_code(&in, cand, &c1, &c2, o, 0, NULL, &bits, &noise, NULL, NULL);
                    if (o->err)
                        return;
                    cost = noise / scale + pr->rd_lambda * (bits + abits) / n;
                } else
                    cost = pr->rd_lambda * abits / (n > 0 ? n : 1);
                double total = J[p] + cost;
                if (isfinite(total) && total < nJ[k] - TIE_EPS) {
                    nJ[k] = total;
                    back[b][k] = p;
                    nT1[k] = c1;
                    nT2[k] = c2;
                }
            }
        }
        int any = 0;
        for (int k = 0; k < nn; k++) {
            J[k] = nJ[k];
            val[k] = nval[k];
            vals[b][k] = nval[k];
            if (nJ[k] < 1e300) {
                any = 1;
                T1[k] = nT1[k];
                T2[k] = nT2[k];
            } else
                T1[k] = T2[k] = 0;
        }
        if (!any) {
            o->err = 2;
            return;
        }
        ns = nn;
    }
    int k = -1;
    for (int i = 0; i < ns; i++)
        if (J[i] < 1e300 && (k < 0 || J[i] < J[k] - TIE_EPS))
            k = i;
    if (k < 0) {
        o->err = 2;
        return;
    }
    for (int b = NB - 1; b >= 0; b--) {
        a[b] = vals[b][k];
        k = back[b][k];
    }
}

/* The cost in bits of a residual d of the energy or allocation alphabets (signed_ops). */
static double signed_bits(const ops_t *o, int stream, int ctx, int d)
{
    if (d >= -7 && d <= 7)
        return sym_bits(o, stream, ctx, d + 7);
    uint32_t v = (uint32_t)(abs(d) - 8);
    int k = ilog2(v + 1);
    return sym_bits(o, stream, ctx, 15) + sym_bits(o, MULE_S_EAESC, 0, k) + k + 1;
}

/* Probe erd (mule_enc.h): after the allocations, each coded band's representation (q + d, a + d),
 * d in -1..1, chosen by one Viterbi over the group's bands. A path carries its last energy (the
 * prediction of the next one), its last residual (the energy context) and its last allocation (the
 * frequency mode's reference); the allocation symbol costs the cheaper of its two modes, as in
 * alloc_rd_trellis. The coefficients' bits and noise depend on d through the allocation class
 * only: costed once per candidate, with the tails of the d = 0 path. */
static void energy_rd(const mule_enc_params *pr, const frame_t *f, const state_t *s, ops_t *o,
                      int c, int g, int *q, int *a, int inter_ok, int64_t tail1, int64_t tail2)
{
    const int *ap = s->aprev[c], *qp = s->qprev[c];
    int alpha = g == 0 ? ALPHAS[f->ai] : 26;
    double J[3], nJ[3];
    int ns = 1, lq[3], lr[3], la[3], nlq[3], nlr[3], nla[3], back[NB][3], dl[NB][3];
    J[0] = 0;
    lq[0] = qp[0];
    lr[0] = 0;
    la[0] = ap[0];
    int64_t t1 = tail1, t2 = tail2;
    for (int b = 0; b < NB; b++) {
        int coded = q[b] > MULE_QMIN && a[b] > 0, nd = 0, ds[3];
        int ok = coded;
        if (ok && f->type == 0)                 /* a sloped noise band reads its neighbours' q */
            for (int nb = b - 1; nb <= b + 1; nb += 2)
                if (nb >= MULE_NF_START && nb < NB && a[nb] == 0 && q[nb] > MULE_QMIN)
                    ok = 0;
        for (int d = -1; d <= 1; d++) {
            if (d && !ok)
                continue;
            if (d && (a[b] + d < 1 || a[b] + d > MULE_AMAX || q[b] + d <= MULE_QMIN ||
                      q[b] + d > MULE_QMAX))
                continue;
            if (d && pr->erd == 2 && (a[b] + d) / 3 != a[b] / 3)  /* the same coefficient contexts */
                continue;
            ds[nd++] = d;
        }
        double cb[3] = {0, 0, 0};               /* the coefficients: noise / mask + lambda bits */
        if (coded) {
            double mtq = band_mask(f, c, g, b) * f->tq[c];
            if (!isfinite(mtq) || mtq <= 0) {
                o->err = 2;
                return;
            }
            int64_t z1 = t1, z2 = t2;
            for (int k = 0; k < nd; k++) {
                int qq = q[b] + ds[k], aa = a[b] + ds[k];
                band_in in = {f->Y[c], &f->grp[g], b, f->type, inter_ok && s->along[c][b] > 0, 0,
                              s->ylong[c], pow(2.0, qq / 4.0), 0.0, pr->tcq_lam, mtq, pr, NULL};
                in.e = in.inter ? s->qlong[c][b] - qq + aa - s->along[c][b] : 0;
                int64_t c1 = t1, c2 = t2;
                double bits, noise;
                band_code(&in, aa, &c1, &c2, o, 0, NULL, &bits, &noise, NULL, NULL);
                if (o->err)
                    return;
                cb[k] = noise / mtq + pr->rd_lambda * bits;
                if (ds[k] == 0) {
                    z1 = c1;
                    z2 = c2;
                }
            }
            t1 = z1;
            t2 = z2;
        }
        for (int k = 0; k < nd; k++) {
            int qq = q[b] + ds[k], aa = a[b] + ds[k];
            nJ[k] = 1e300;
            for (int p = 0; p < ns; p++) {
                if (J[p] >= 1e300)
                    continue;
                int pred = floor_div(alpha * qp[b] + (32 - alpha) * lq[p], 32);
                int r = qq - pred;
                int ctx = band_class(b) * 3 + (abs(lr[p]) < 2 ? abs(lr[p]) : 2);
                double eb = signed_bits(o, MULE_S_ENERGY, ctx, r);
                double bt = signed_bits(o, MULE_S_ALLOC, band_class(b) + 3, aa - ap[b]);
                double bf = signed_bits(o, MULE_S_ALLOC, band_class(b), aa - (b ? la[p] : ap[0]));
                double total = J[p] + cb[k] + pr->rd_lambda * (eb + (bt < bf ? bt : bf));
                if (isfinite(total) && total < nJ[k] - TIE_EPS) {
                    nJ[k] = total;
                    back[b][k] = p;
                    nlq[k] = qq;
                    nlr[k] = r;
                    nla[k] = aa;
                }
            }
            dl[b][k] = ds[k];
        }
        int any = 0;
        for (int k = 0; k < nd; k++) {
            J[k] = nJ[k];
            if (nJ[k] < 1e300) {
                any = 1;
                lq[k] = nlq[k];
                lr[k] = nlr[k];
                la[k] = nla[k];
            }
        }
        if (!any) {
            o->err = 2;
            return;
        }
        ns = nd;
    }
    int k = 0;
    for (int i = 1; i < ns; i++)
        if (J[i] < J[k] - TIE_EPS)
            k = i;
    for (int b = NB - 1; b >= 0; b--) {
        q[b] += dl[b][k];
        a[b] += dl[b][k];
        k = back[b][k];
    }
}

/* The energies of channel c, group g (spec 5.1): residuals from the prediction (weight alpha
 * between the previous frame and the band below). */
static void code_energies(const frame_t *f, state_t *s, ops_t *o, int c, int g, const int *q)
{
    int alpha = g == 0 ? ALPHAS[f->ai] : 26;
    int left = s->qprev[c][0], rprev = 0;
    for (int b = 0; b < NB; b++) {
        int pred = floor_div(alpha * s->qprev[c][b] + (32 - alpha) * left, 32);
        int r = q[b] - pred;
        int ctx = band_class(b) * 3 + (abs(rprev) < 2 ? abs(rprev) : 2);
        if (mule_enc_trace) {
            int32_t rec[MULE_TRACE_W] = {1, clip32(o->n), mule_enc_trace->frame, c, f->type, b, q[b], pred, r,
                                         ctx, alpha, g, f->key, s->qprev[c][b], f->ms[b], 0, 0, 0, 0, 0};
            trace_add(rec);
        }
        signed_ops(o, MULE_S_ENERGY, ctx, r);
        left = q[b];
        rprev = r;
    }
    memcpy(s->qprev[c], q, sizeof(int) * NB);
}

/* The allocations of channel c (spec 5.2): the mode (from the band below, or from the previous
 * frame: the cheaper by a log2(1 + |d|) estimate, with alloc_auto), then the differences. */
static void code_allocations(const mule_enc_params *pr, state_t *s, ops_t *o, int c, const int *a)
{
    const int *ap = s->aprev[c];
    double cf = 0, ct = 0;
    for (int b = 0; b < NB; b++) {
        cf += log2(1 + abs(a[b] - (b ? a[b - 1] : ap[0])));
        ct += log2(1 + abs(a[b] - ap[b]));
    }
    int mode = pr->alloc_auto && ct < cf - TIE_EPS;
    put(o, MULE_S_AMODE, 0, mode);
    for (int b = 0; b < NB; b++) {
        int ref = mode ? ap[b] : (b ? a[b - 1] : ap[0]);
        signed_ops(o, MULE_S_ALLOC, band_class(b) + 3 * mode, a[b] - ref);
    }
    memcpy(s->aprev[c], a, sizeof(int) * NB);
}

/* The coefficients of channel c, group g (spec 5.3): with tcq_chain, one Viterbi over the
 * group's coded bands, the trellis state running on (point 16), then each band's symbols;
 * else each band's own Viterbi. ycur gets a long frame's indices. */
static void code_coefficients(const mule_enc_params *pr, const frame_t *f, const state_t *s,
                              ops_t *o, int c, int g, const int *q, const int *a, int inter_ok,
                              int64_t *tail1, int64_t *tail2, int *ycur, double *nf_acc)
{
    band_in bins[NB];
    for (int b = 0; b < NB; b++) {
        if (q[b] <= MULE_QMIN || a[b] == 0)
            continue;
        double rms = pow(2.0, q[b] / 4.0);
        int inter = inter_ok && s->along[c][b] > 0;
        bins[b] = (band_in){f->Y[c], &f->grp[g], b, f->type, inter,
                            inter ? s->qlong[c][b] - q[b] + a[b] - s->along[c][b] : 0, s->ylong[c],
                            rms, 0.0, pr->tcq_lam, band_mask(f, c, g, b) * f->tq[c], pr,
                            b >= MULE_NF_START ? nf_acc : NULL};
    }
    int chain = pr->tcq_chain && pr->tcq_rd && o->mr;
    static int64_t ck[MULE_F];
    int cstart[NB];
    if (chain) {
        static double cx[MULE_F], cw[MULE_F];
        static int cac[MULE_F];
        static int64_t cpm[MULE_F];
        int m = 0;
        for (int b = 0; b < NB; b++) {
            cstart[b] = m;
            if (q[b] <= MULE_QMIN || a[b] == 0)
                continue;
            int ac, n = band_n(&f->grp[g], b);
            double u, lam;
            if (band_prep(&bins[b], a[b], cx + m, cpm + m, &ac, &u, &lam, o->esc)) {
                ops_range_error(o);
                break;
            }
            for (int i = 0; i < n; i++) {
                cw[m + i] = u * u / bins[b].mtq;
                cac[m + i] = ac;
            }
            m += n;
        }
        if (!o->err)
            tcq_viterbi_chain(cx, cw, cac, m, pr->tcq_rdl * pr->rd_lambda, o, cpm, *tail1, *tail2,
                              pr->tcq_states, mule_tcq_mask(pr->tcq_states), 0, ck);
    }
    int tst_run = 0;
    for (int b = 0; b < NB; b++) {
        if (q[b] <= MULE_QMIN || a[b] == 0)
            continue;
        double bn = 0.0;
        band_code(&bins[b], a[b], tail1, tail2, o, 1, ycur, NULL,
                  mule_enc_trace_worst ? &bn : NULL, chain ? ck + cstart[b] : NULL,
                  pr->tcq_chain ? &tst_run : NULL);
        if (mule_enc_trace_worst) {           /* actual TCQ error, for the offline worst-case DP */
            double mask = band_mask(f, c, g, b);
            int n = band_n(&f->grp[g], b);
            int32_t rec[MULE_TRACE_W] = {3, clip32(o->n), mule_enc_trace->frame, c, f->type, b, a[b],
                                         f->ms[b], g, (int32_t)lround(1000 * log10(bn / (mask * n) + 1e-30)),
                                         (int32_t)lround(1000 * log10(bn / (bins[b].mtq * n) + 1e-30)), n,
                                         0, 0, 0, 0, 0, 0, 0, 0};
            trace_add(rec);
        }
    }
}

/* v4 (spec 5.3): the noise level of the channel's zero coefficients in coded bands from
 * MULE_NF_START, nf 1..7 for an rms of 0.5 * 2^(-(nf - 1)/2) level units (-6 to -24 dB), the
 * nearest to the measured rms of what the zeros left out (nf_acc: sum of squares, count) plus
 * nf_off_db; 0 (no noise) below -25.5 dB or without zeros. */
static int nf_level(const mule_enc_params *pr, const double *nf_acc)
{
    if (!isfinite(nf_acc[0]) || !isfinite(nf_acc[1]))
        return -1;
    if (nf_acc[1] <= 0 || nf_acc[0] <= 0)
        return 0;
    double db = 10 * log10(nf_acc[0] / nf_acc[1]) + pr->nf_off_db - 20 * log10(0.5);
    double n = 1 - db / 3;
    if (!isfinite(db) || !isfinite(n))
        return -1;
    if (n >= 7.5)
        return 0;
    return n < 1 ? 1 : (int)lround(n);
}

/* One frame's coding operations (spec 5) from its MDCT coefficients X (L, R) and FFT powers PW:
 * block type and groups; analysis and masks; stereo per band; energies and their prediction
 * weight; then per coded channel and group the allocations (masks, hysteresis, RD choice),
 * energies, allocations and coefficients. key: the first frame of a key packet (predictions
 * reset). */
static void encode_frame(const mule_enc_params *pr, const psy_t *psy_l, const psy_t *psy_s,
                         int type, int key, double X[2][F], double PW[2][F], state_t *s, ops_t *o,
                         const double *qchannel)
{
    static frame_t fr;                          /* large: not on the stack; calls are serialized */
    frame_t *f = &fr;
    double tq[2];
    if (qchannel) {
        for (int c = 0; c < 2; c++)
            tq[c] = pow(10, (pr->q_db + qchannel[c] + (type ? pr->short_db : 0.0)) / 10);
    } else {                                    /* legacy shared target, same arithmetic as before */
        double shared = pow(10, (pr->q_db + (type ? pr->short_db : 0.0)) / 10);
        tq[0] = tq[1] = shared;
    }
    for (int c = 0; c < 2; c++)
        if (!isfinite(tq[c]) || tq[c] <= 0) {
            o->err = 1;
            return;
        }
    f->type = type;
    f->key = key;
    frame_groups(pr, X, f, o);
    frame_analysis(pr, type ? psy_s : psy_l, X, PW, f, s);
    stereo_choice(pr, f);
    coded_vectors(X, f);
    choose_alpha(s, f);
    put(o, MULE_S_ALPHA, 0, f->ai);
    for (int b = 0; b < NB; b++)
        put(o, MULE_S_STEREO, band_class(b), f->ms[b]);

    f->tq[0] = tq[0];
    f->tq[1] = tq[1];
    for (int c = 0; c < 2; c++) {
        int64_t tail1 = 0, tail2 = 0;
        int inter_ok = type == 0 && s->lvalid[c];
        if (mule_enc_trace)
            mule_enc_trace->ch = c;
        int ycur[F];
        memset(ycur, 0, sizeof ycur);
        int a[NB] = {0};
        int *q = NULL;
        double nf_acc[2] = {0, 0};
        int64_t nf_pos = o->n;                  /* the zeros' noise level, before the energies (its */
        ops_add(o, mule_stream_off[MULE_S_NFLEV], 0);   /* value once measured, below) */
        for (int g = 0; g < f->ng; g++) {
            q = f->Q[c][g];
            if (alloc_from_masks(pr, f, s, c, g, q, a)) {
                o->err = 2;
                return;
            }
            if (pr->tg)
                tonal_guard(pr, f, c, g, q, a);
            envelope_guard(pr, f, c, q, a);     /* (no-op without eg) */
            for (int b = pr->nf_top; b < NB; b++)   /* nf_top: uncoded high bands silent, not */
                if (a[b] == 0)                      /* noise (Apple above 16 kHz, N-LOG.md) */
                    q[b] = MULE_QMIN;
            if (pr->rd_lambda > 0 && o->mr) {
                if (pr->alloc_trellis)
                    alloc_rd_trellis(pr, f, s, o, c, g, q, a, inter_ok, tail1, tail2);
                else
                    alloc_rd(pr, f, s, o, c, g, q, a, inter_ok, tail1, tail2);
            }
            if (pr->nf_bias > 0)                /* noise-filled bands: energy sent lower */
                for (int b = 0; b < NB; b++)
                    if (a[b] == 0 && q[b] > MULE_QMIN) {
                        int v = q[b] - pr->nf_bias;
                        q[b] = v > MULE_QMIN + 1 ? v : MULE_QMIN + 1;
                    }
            memcpy(s->anom[c], a, sizeof a);
            if (pr->erd && pr->rd_lambda > 0 && o->mr)
                energy_rd(pr, f, s, o, c, g, q, a, inter_ok, tail1, tail2);
            code_energies(f, s, o, c, g, q);
            code_allocations(pr, s, o, c, a);
            if (mule_enc_trace)                 /* band records: the figures (docs/blog) */
                for (int b = 0; b < NB; b++) {
                    double pw = f->ms[b] ? f->PM[g][b][c] : f->P[c][g][b];
                    double fl = f->FL[c][g][b], mk = band_mask(f, c, g, b), pk = band_peak(f, c, g, b, NULL);
                    if (f->ms[b] && f->FL[1 - c][g][b] < fl)
                        fl = f->FL[1 - c][g][b];
                    int32_t rec[MULE_TRACE_W] = {2, clip32(o->n), mule_enc_trace->frame, c, f->type, b, a[b],
                                                 f->ms[b], g, (int32_t)lround(1000 * log10(mk + 1e-30)),
                                                 (int32_t)lround(1000 * log10(pw + 1e-30)), q[b],
                                                 f->grp[g].k0, f->grp[g].k1, (int32_t)lround(100 * fl),
                                                 (int32_t)lround(1000 * log10((pk + 1e-30) / (mk * f->tq[c] + 1e-30))),
                                                 0, 0, 0, 0};
                    trace_add(rec);
                }
            code_coefficients(pr, f, s, o, c, g, q, a, inter_ok, &tail1, &tail2, ycur, nf_acc);
        }
        if (nf_pos < o->n) {                    /* the level, now measured (the tracked model too: */
            int v = nf_level(pr, nf_acc);       /* NFLEV's one context sees only these symbols) */
            if (v < 0 || v > 7) {
                o->err = 2;
                return;
            }
            o->v[nf_pos] = (uint32_t)v;
            if (mule_enc_trace_worst && o->mr)  /* analysis: charge NFLEV without moving the leveler */
                o->analysis_bits += sym_bits(o, MULE_S_NFLEV, 0, v);
            if (o->mr)
                mule_model_update(&o->mr->m[mule_stream_off[MULE_S_NFLEV]], v);
        }
        if (type == 0) {                        /* the inter-frame context of the next frame */
            memcpy(s->ylong[c], ycur, sizeof ycur);
            memcpy(s->qlong[c], q, sizeof(int) * NB);
            memcpy(s->along[c], a, sizeof a);
            s->lvalid[c] = 1;
        } else
            s->lvalid[c] = 0;
    }
}

/* ---------------------------------------------------------------- API */

/* Every floating-point setting must be finite, including each per-band offset. Derived values
 * are checked at their uses; finiteness here alone does not make extreme values meaningful. */
static int finite_params(const mule_enc_params *p)
{
    return isfinite(p->q_db) && isfinite(p->group_db) && isfinite(p->ath_db) &&
           isfinite(p->low_db) && isfinite(p->mid_db) && isfinite(p->ton_scale) &&
           isfinite(p->tcap_db) && isfinite(p->fft_noise_db) && isfinite(p->rd_lambda) &&
           isfinite(p->tcq_lam) && isfinite(p->tcq_rdl) && isfinite(p->fine_p) &&
           isfinite(p->pre_db) && isfinite(p->tg_db) && isfinite(p->sp_dz) &&
           isfinite(p->dyn_a) && isfinite(p->nf_off_db) && isfinite(p->tr_db) &&
           isfinite(p->short_db) && isfinite(p->eg_db) && isfinite(p->tg_ton) &&
           isfinite(p->tr_hf_fc) && isfinite(p->tr_hf_db) && isfinite(p->tr_hf_ton) &&
           isfinite(p->tr_decay_db) && isfinite(p->ath_rel_db) && isfinite(p->ath_ref_db) &&
           isfinite(p->ath_rel_rel) && isfinite(p->bf_rel_db) && isfinite(p->bf_snr_db) &&
           isfinite(p->rc_k) && isfinite(p->rc_tau) && isfinite(p->rc_max) &&
           isfinite(p->rc_r0) && isfinite(p->rc_slope) && isfinite(p->opa_kbps) &&
           isfinite(p->opa_eta) && isfinite(p->opa_k) && isfinite(p->opa_alpha) &&
           isfinite(p->hf_db) && isfinite(p->zh_db) && isfinite(p->zh_keep_db) &&
           isfinite(p->tr_pitch) && isfinite(p->opa_ton_k) && isfinite(p->tns_k);
}

/* The settings this encoder accepts: key frames a multiple of 4, trellis sizes 8 to 64. */
static int params_ok(const mule_enc_params *pr)
{
    if (!pr)
        return 0;
    if (!finite_params(pr))
        return 0;
    for (int b = 0; b < NB; b++)
        if (!isfinite(pr->band_db[b]))
            return 0;
    int ns = pr->tcq_states, nr = pr->tcq_rd_states;
    return pr->keyframe > 0 && pr->keyframe <= 255 && pr->keyframe % 4 == 0 &&
           (pr->groups == 0 || pr->groups == 1 || pr->groups == 8) &&
           pr->stereo >= 0 && pr->stereo <= 2 && pr->spread_mode >= 0 && pr->spread_mode <= 3 &&
           (pr->group_mode == 0 || pr->group_mode == 1) &&
           pr->opa_mode >= 0 && pr->opa_mode <= 3 && pr->tg >= 0 && pr->tg <= 2 &&
           (pr->alloc_trellis == 0 || pr->alloc_trellis == 1) && (pr->erd >= 0 && pr->erd <= 4) &&
           (pr->fine_w == 1 || pr->fine_w == 2 || pr->fine_w == 4 || pr->fine_w == 8) &&
           pr->nf_bias >= 0 && pr->nf_bias <= INT_MAX + MULE_QMIN + 2 &&
           pr->rc_r0 > 0 && pr->rc_slope > 0 && pr->ton_scale > 0 &&
           (pr->rc_k <= 0 || pr->rc_tau > 0) &&
           (!pr->tr_hf || (pr->tr_hf_fc > 0 && pr->tr_hf_fc < MULE_RATE / 2)) &&
           (ns == 8 || ns == 16 || ns == 32 || ns == 64) &&
           (nr == 0 || nr == 8 || nr == 16 || nr == 32 || nr == 64) &&
           pr->tg_band >= 0 && pr->tg_band <= NB && pr->nf_top >= 0 && pr->nf_top <= NB &&
           pr->tg_a >= 1 && pr->tg_a <= MULE_AMAX && pr->eg_band >= 0 && pr->eg_band <= NB &&
           pr->eg_a >= 1 && pr->eg_a <= MULE_AMAX && pr->hf_band >= 0 && pr->hf_band < NB &&
           pr->zh_db >= 0 && pr->zh_keep_db >= 0;
}

/* Checked public-input arithmetic, shared by every encoder entry point. Besides the frame count,
 * reject lengths whose granule or stereo offset count could overflow. */
static int encode_args(const double *pcm, int64_t L, const mule_enc_params *pr, int *T)
{
    if (L < 0 || L > INT64_MAX - MULE_PRE_SKIP || (L && !pcm) || !params_ok(pr))
        return -1;
    int64_t frames = L / F + (L % F != 0) + 1;
    if (frames > INT_MAX / 2 || (uint64_t)frames + 1 > SIZE_MAX / sizeof(int64_t) ||
        (uint64_t)frames > SIZE_MAX / sizeof(double))
        return -1;
    *T = (int)frames;
    return 0;
}

/* Analysis and frame coding of the whole signal: its operations (out) and each frame's first
 * operation (fstart[0..T]). The frame t covers samples [1024 (t - 1), 1024 (t + 1)). -1 if out
 * of memory (out then empty). */
static int encode_ops(const double *pcm, int64_t L, const mule_enc_params *pr, int T, ops_t *out,
                      int64_t *fstart, const double *qoffset, int qstride,
                      const uint8_t *stereo_mode, double *fbits)
{
    uint8_t *types = malloc((size_t)T), *first = malloc((size_t)T);
    mdct_t ml = {0}, msh = {0};
    ops_t o = {0};
    o.esc = pr->coef_a8 ? 7 : 15;
    state_t *s = calloc(1, sizeof *s);
    double (*X)[F] = malloc(sizeof(double) * 2 * F);
    double (*PW)[F] = malloc(sizeof(double) * 2 * F);
    int rc = -1;
    if (!types || !first || !s || !X || !PW || block_types(pcm, L, T, first, pr->tr_db, TR_FC, 0, pr->tr_decay_db, pr->tr_pitch) ||
        mdct_init(&ml, MULE_N_LONG) || mdct_init(&msh, MULE_N_SHORT))
        goto done;
    memcpy(types, first, (size_t)T);
    if (pr->tr_hf) {                            /* the highs pass, its frames added */
        if (block_types(pcm, L, T, types, pr->tr_hf_db, pr->tr_hf_fc, 1, pr->tr_decay_db, pr->tr_pitch))
            goto done;
        if (pr->tr_hf_ton > 0)
            hf_tonal_veto(pcm, L, T, types, first, pr->tr_hf_ton, &ml);
    }
    psy_t pl, ps;
    psy_init(&pl, 1024);
    psy_init(&ps, 128);
    double wl[4][MULE_N_LONG], wsh[MULE_N_SHORT];
    for (int v = 0; v < 4; v++) {                   /* long windows: left short?, right short? */
        int sl = v & 1 ? 128 : 1024, sr = v & 2 ? 128 : 1024;
        for (int i = 0; i < F; i++) {
            wl[v][i] = win_half(i, F, sl);
            wl[v][MULE_N_LONG - 1 - i] = win_half(i, F, sr);
        }
    }
    for (int i = 0; i < MULE_N_SHORT; i++)
        wsh[i] = i < 128 ? win_slope(i, 128) : win_slope(MULE_N_SHORT - 1 - i, 128);

    if (pr->rd_lambda > 0 && !(o.mr = mule_models_alloc()))
        goto done;
    double seg[MULE_N_LONG], tmp[MULE_N_LONG];
    double lev = -200.0;                        /* the relative ATH's level follower (dBFS) */
    double rtarget = pr->rc_r0 * pow(2, -pr->q_db / pr->rc_slope), rate = rtarget; /* the rate leveler: target, average (kb/s) */
    if (!isfinite(rtarget) || rtarget <= 0)
        goto done;
    for (int t = 0; t < T; t++) {
        double ms = 0;
        fstart[t] = o.n;
        if (mule_enc_trace)
            mule_enc_trace->frame = t;
        int key = t % pr->keyframe == 0;
        if (key) {
            for (int c = 0; c < 2; c++)
                for (int b = 0; b < NB; b++) {
                    s->qprev[c][b] = MULE_Q_RESET;
                    s->aprev[c][b] = MULE_A_RESET;
                    s->anom[c][b] = MULE_A_RESET;
                }
            s->lvalid[0] = s->lvalid[1] = 0;
            if (o.mr)
                mule_models_reset_a8(o.mr, o.esc == 7);
        }
        int type = types[t];
        for (int c = 0; c < 2; c++) {
            /* padded segment [F t, F t + 2F) = original [F (t-1), F (t+1)) */
            for (int i = 0; i < MULE_N_LONG; i++) {
                int64_t j = (int64_t)F * (t - 1) + i;
                seg[i] = j >= 0 && j < L ? pcm_sample(pcm[2 * j + c]) : 0.0;
                ms += seg[i] * seg[i];
            }
            if (pr->fft_tonal) {
                if (!type)
                    fft_power(&ml, seg, PW[c]);
                else
                    for (int k = 0; k < MULE_N_SUB; k++)
                        fft_power(&msh, seg + MULE_SHORT_OFF + 128 * k, PW[c] + 128 * k);
            }
            if (!type && pr->eg) {              /* envelope guard: band energies per short block */
                double E[MULE_N_SUB][NB] = {{0}}, pw[128];
                for (int k = 0; k < MULE_N_SUB; k++) {
                    fft_power(&msh, seg + MULE_SHORT_OFF + 128 * k, pw);
                    for (int b = 0; b < NB; b++)
                        for (int l = EDGES[b]; l < EDGES[b + 1]; l++)
                            E[k][b] += pw[l];
                }
                for (int b = 0; b < NB; b++) {
                    double mx = 0, mean = 0;
                    for (int k = 0; k < MULE_N_SUB; k++) {
                        mean += E[k][b] / MULE_N_SUB;
                        mx = E[k][b] > mx ? E[k][b] : mx;
                    }
                    eg_mod[c][b] = mean > 0 ? 10 * log10(mx / mean) : 0.0;
                }
            }
            if (!type) {
                int v = (t > 0 && types[t - 1]) | (t + 1 < T && types[t + 1] ? 2 : 0);
                for (int i = 0; i < MULE_N_LONG; i++)
                    tmp[i] = seg[i] * wl[v][i];
                mdct_fwd(&ml, tmp, X[c]);
            } else {
                for (int k = 0; k < MULE_N_SUB; k++) {
                    for (int i = 0; i < MULE_N_SHORT; i++)
                        tmp[i] = seg[MULE_SHORT_OFF + 128 * k + i] * wsh[i];
                    mdct_fwd(&msh, tmp, X[c] + 128 * k);
                }
            }
        }
        /* Finite input can still overflow the filter, transform or their energies. Do not let
         * NaNs fall through the psychoacoustic comparisons and silently encode digital silence. */
        int finite = isfinite(ms);
        for (int c = 0; c < 2; c++)
            for (int i = 0; i < F; i++)
                finite = finite && isfinite(X[c][i]) && (!pr->fft_tonal || isfinite(PW[c][i]));
        if (!finite) {
            o.err = 2;
            break;
        }
        mule_enc_params pf = *pr;               /* this frame's settings */
        if (pf.opa_kbps <= 0)                   /* Opus' allocation: the setting's rate */
            pf.opa_kbps = rtarget;
        if (pf.opa_mode && (!isfinite(pf.opa_kbps) || pf.opa_kbps <= 0)) {
            o.err = 1;
            break;
        }
        if (pr->ath_rel_db > 0) {               /* relative ATH */
            double lf = 10 * log10(ms / (2 * MULE_N_LONG) + 1e-20);
            lev = lf > lev - pr->ath_rel_rel ? lf : lev - pr->ath_rel_rel;
            double down = pr->ath_ref_db - lev;
            down = down < 0 ? 0 : (down > pr->ath_rel_db ? pr->ath_rel_db : down);
            pf.ath_db -= down;
        }
        if (pr->rc_k > 0) {                     /* rate leveler */
            double off = pr->rc_k * pr->rc_slope * log2(rate / rtarget);
            off = off > pr->rc_max ? pr->rc_max : (off < -pr->rc_max ? -pr->rc_max : off);
            pf.q_db += off;
        }
        if (stereo_mode)                       /* optional encoder-only stereo policy */
            pf.stereo = stereo_mode[t];
        if (qoffset && qstride == 1)            /* legacy shared offline quality offset */
            pf.q_db += qoffset[t];
        double b0 = o.bits, x0 = o.analysis_bits;
        encode_frame(&pf, &pl, &ps, type, key, X, PW, s, &o,
                     qoffset && qstride == 2 ? qoffset + 2 * t : NULL);
        if (o.err)
            break;
        if (fbits)
            fbits[t] = (o.bits - b0) + (o.analysis_bits - x0);
        if (pr->rc_k > 0) {                     /* this frame's rate (kb/s), into the average */
            double r = (o.bits - b0) * 44100.0 / F / 1000;
            rate += (r - rate) / pr->rc_tau;
            if (!isfinite(rate) || rate <= 0) {
                o.err = 1;
                break;
            }
        }
    }
    fstart[T] = o.n;
    rc = o.err == 2 ? -3 : o.err ? -1 : 0;
done:
    if (o.mr)
        mule_models_free(o.mr);
    o.mr = NULL;
    free(X);
    free(PW);
    free(s);
    mdct_free(&ml);
    mdct_free(&msh);
    free(types);
    free(first);
    if (rc) {                                   /* nothing half made is handed back */
        free(o.m);
        free(o.v);
        o = (ops_t){0};
    }
    *out = o;
    return rc;
}

/* See mule_enc.h: the coding operations only (tests and training). */
int mule_encode_ops(const double *pcm, int64_t L, const mule_enc_params *pr, int32_t **model,
                    uint32_t **val, int64_t *n, int64_t **frame_start, int *frames)
{
    int T;
    if (encode_args(pcm, L, pr, &T))
        return -1;
    ops_t o = {0};
    int64_t *fstart = malloc(sizeof(int64_t) * (size_t)(T + 1));
    if (!fstart)
        return -1;
    int rc = encode_ops(pcm, L, pr, T, &o, fstart, NULL, 0, NULL, NULL);
    if (rc) {
        free(fstart);
        return rc;
    }
    *model = o.m;
    *val = o.v;
    *n = o.n;
    *frame_start = fstart;
    *frames = T;
    return 0;
}

/* See mule_enc.h: mule_encode_ops plus the measurement trace. */
int mule_encode_trace(const double *pcm, int64_t L, const mule_enc_params *pr, int32_t **model,
                      uint32_t **val, int64_t *n, int64_t **frame_start, int *frames,
                      int32_t **trace, int64_t *ntrace)
{
    trace_t t = {0};
    mule_enc_trace = &t;
    int r = mule_encode_ops(pcm, L, pr, model, val, n, frame_start, frames);
    mule_enc_trace = NULL;
    if (r || t.err) {
        free(t.r);
        if (!r) {
            free(*model);
            free(*val);
            free(*frame_start);
        }
        return r ? r : -1;
    }
    *trace = t.r;
    *ntrace = t.n;
    return 0;
}

/* Experimental offline two-pass analysis: the same operations and trace as mule_encode_trace,
 * plus each frame's ideal coded bits. qoffset, when non-NULL, has one additive q_db offset per
 * frame. rd_lambda must be enabled so the model cost is tracked. */
int mule_encode_analyze(const double *pcm, int64_t L, const mule_enc_params *pr,
                        const double *qoffset, int32_t **model, uint32_t **val, int64_t *n,
                        int64_t **frame_start, int *frames, double **frame_bits,
                        int32_t **trace, int64_t *ntrace)
{
    int T;
    if (encode_args(pcm, L, pr, &T) || pr->rd_lambda <= 0)
        return -1;
    if (qoffset)
        for (int t = 0; t < T; t++)
            if (!isfinite(qoffset[t]))
                return -1;
    ops_t o = {0};
    int64_t *fstart = malloc(sizeof(int64_t) * (size_t)(T + 1));
    double *fbits = malloc(sizeof(double) * (size_t)T);
    if (!fstart || !fbits) {
        free(fstart);
        free(fbits);
        return -1;
    }
    trace_t t = {0};
    mule_enc_trace = &t;
    mule_enc_trace_worst = 1;
    int rc = encode_ops(pcm, L, pr, T, &o, fstart, qoffset, 1, NULL, fbits);
    mule_enc_trace_worst = 0;
    mule_enc_trace = NULL;
    if (rc || t.err) {
        free(o.m);
        free(o.v);
        free(fstart);
        free(fbits);
        free(t.r);
        return rc ? rc : -1;
    }
    *model = o.m;
    *val = o.v;
    *n = o.n;
    *frame_start = fstart;
    *frames = T;
    *frame_bits = fbits;
    *trace = t.r;
    *ntrace = t.n;
    return 0;
}

/* Experimental stereo analysis: two interleaved per-channel offsets and optional per-frame
 * stereo mode. The bitstream syntax and decoder are unchanged. */
int mule_encode_analyze_c(const double *pcm, int64_t L, const mule_enc_params *pr,
                          const double *qoffset, const uint8_t *stereo_mode,
                          int32_t **model, uint32_t **val, int64_t *n,
                          int64_t **frame_start, int *frames, double **frame_bits,
                          int32_t **trace, int64_t *ntrace)
{
    int T;
    if (encode_args(pcm, L, pr, &T) || pr->rd_lambda <= 0 || !qoffset)
        return -1;
    for (int t = 0; t < 2 * T; t++)
        if (!isfinite(qoffset[t]))
            return -1;
    if (stereo_mode)
        for (int t = 0; t < T; t++)
            if (stereo_mode[t] > 2)
                return -1;
    ops_t o = {0};
    int64_t *fstart = malloc(sizeof(int64_t) * (size_t)(T + 1));
    double *fbits = malloc(sizeof(double) * (size_t)T);
    if (!fstart || !fbits) {
        free(fstart);
        free(fbits);
        return -1;
    }
    trace_t t = {0};
    mule_enc_trace = &t;
    mule_enc_trace_worst = 1;
    int rc = encode_ops(pcm, L, pr, T, &o, fstart, qoffset, 2, stereo_mode, fbits);
    mule_enc_trace_worst = 0;
    mule_enc_trace = NULL;
    if (rc || t.err) {
        free(o.m);
        free(o.v);
        free(fstart);
        free(fbits);
        free(t.r);
        return rc ? rc : -1;
    }
    *model = o.m;
    *val = o.v;
    *n = o.n;
    *frame_start = fstart;
    *frames = T;
    *frame_bits = fbits;
    *trace = t.r;
    *ntrace = t.n;
    return 0;
}

/* See mule_enc.h: the whole Ogg MULE file (enc_ogg.c). 0, -1 (out of memory, bad settings),
 * -2 (a frame alone exceeds MULE_PACKET_MAX), -3 (an unrepresentable coefficient). */
int mule_encode(const double *pcm, int64_t L, const mule_enc_params *pr,
                const char *const *tags, int ntags, uint8_t **out, size_t *out_len,
                size_t *audio_bytes)
{
    int T;
    if (encode_args(pcm, L, pr, &T))
        return -1;
    ops_t o = {0};
    int64_t *fstart = malloc(sizeof(int64_t) * (size_t)(T + 1));
    if (!fstart)
        return -1;
    int rc = encode_ops(pcm, L, pr, T, &o, fstart, NULL, 0, NULL, NULL);
    if (rc) {
        free(fstart);
        return rc;
    }
    o.esc = pr->coef_a8 ? 7 : 15;
    rc = ogg_write(pr, &o, fstart, T, L, tags, ntags, out, out_len, audio_bytes);
    free(o.m);
    free(o.v);
    free(fstart);
    return rc;
}

/* Experimental offline two-pass encode: qoffset has one additive q_db offset per frame. */
int mule_encode_q(const double *pcm, int64_t L, const mule_enc_params *pr, const double *qoffset,
                  const char *const *tags, int ntags, uint8_t **out, size_t *out_len,
                  size_t *audio_bytes)
{
    int T;
    if (encode_args(pcm, L, pr, &T) || !qoffset)
        return -1;
    for (int t = 0; t < T; t++)
        if (!isfinite(qoffset[t]))
            return -1;
    ops_t o = {0};
    int64_t *fstart = malloc(sizeof(int64_t) * (size_t)(T + 1));
    if (!fstart)
        return -1;
    int rc = encode_ops(pcm, L, pr, T, &o, fstart, qoffset, 1, NULL, NULL);
    if (rc) {
        free(fstart);
        return rc;
    }
    o.esc = pr->coef_a8 ? 7 : 15;
    rc = ogg_write(pr, &o, fstart, T, L, tags, ntags, out, out_len, audio_bytes);
    free(o.m);
    free(o.v);
    free(fstart);
    return rc;
}

/* Experimental stereo encode: two interleaved per-channel offsets and optional per-frame mode. */
int mule_encode_qc(const double *pcm, int64_t L, const mule_enc_params *pr,
                   const double *qoffset, const uint8_t *stereo_mode,
                   const char *const *tags, int ntags, uint8_t **out, size_t *out_len,
                   size_t *audio_bytes)
{
    int T;
    if (encode_args(pcm, L, pr, &T) || !qoffset)
        return -1;
    for (int t = 0; t < 2 * T; t++)
        if (!isfinite(qoffset[t]))
            return -1;
    if (stereo_mode)
        for (int t = 0; t < T; t++)
            if (stereo_mode[t] > 2)
                return -1;
    ops_t o = {0};
    int64_t *fstart = malloc(sizeof(int64_t) * (size_t)(T + 1));
    if (!fstart)
        return -1;
    int rc = encode_ops(pcm, L, pr, T, &o, fstart, qoffset, 2, stereo_mode, NULL);
    if (rc) {
        free(fstart);
        return rc;
    }
    o.esc = pr->coef_a8 ? 7 : 15;
    rc = ogg_write(pr, &o, fstart, T, L, tags, ntags, out, out_len, audio_bytes);
    free(o.m);
    free(o.v);
    free(fstart);
    return rc;
}

/* Frees arrays returned by the encode and analysis APIs. */
void mule_free(void *p)
{
    free(p);
}
