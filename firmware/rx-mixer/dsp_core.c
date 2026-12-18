// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include "dsp_core.h"
#include <string.h>

static uint32_t crc32_table[256];
static bool crc32_ready = false;

static void ensure_crc32_table(void) {
    if (crc32_ready) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (unsigned k = 0; k < 8; k++) {
            c = (c & 1u) ? ((c >> 1) ^ 0xedb88320u) : (c >> 1);
        }
        crc32_table[i] = c;
    }
    crc32_ready = true;
}

uint32_t dsp_crc32(const uint8_t *data, size_t len) {
    ensure_crc32_table();
    uint32_t c = 0xffffffffu;
    for (size_t i = 0; i < len; i++) {
        c = crc32_table[(c ^ data[i]) & 0xffu] ^ (c >> 8);
    }
    return ~c;
}

// Self-contained double-precision 10^e without <math.h> (Core 0 only)
static double pow10_d(double e) {
    if (e <= -6.0) return 0.0;
    if (e == 0.0) return 1.0;
    if (e > 2.0) e = 2.0;
    // 10^e = 2^(e * log2(10))
    const double x = e * 3.32192809488736234787;
    int32_t n = (int32_t)x;
    if ((double)n > x) n--;
    const double f = x - (double)n;
    const double u = f * 0.69314718055994530942;

    double poly = 1.0 + u / 8.0;
    poly = 1.0 + u * poly / 7.0;
    poly = 1.0 + u * poly / 6.0;
    poly = 1.0 + u * poly / 5.0;
    poly = 1.0 + u * poly / 4.0;
    poly = 1.0 + u * poly / 3.0;
    poly = 1.0 + u * poly / 2.0;
    poly = 1.0 + u * poly;

    double pow2 = (n >= 0) ? (double)(1u << (unsigned)n) : (1.0 / (double)(1u << (unsigned)(-n)));
    return poly * pow2;
}

float dsp_db_x100_to_linear(int32_t db_x100) {
    if (db_x100 <= -12000) return 0.0f;
    if (db_x100 == 0) return 1.0f;
    if (db_x100 > 2500) db_x100 = 2500;
    return (float)pow10_d((double)db_x100 * 0.0005);
}

// High-accuracy Taylor sin(t) and cos(t) for |t| <= pi/4 without <math.h> (Core 0 only)
static double poly_sin_q(double t) {
    double t2 = t * t;
    double p = 1.0 - t2 * (1.0 / 72.0);
    p = 1.0 - t2 * (1.0 / 42.0) * p;
    p = 1.0 - t2 * (1.0 / 20.0) * p;
    p = 1.0 - t2 * (1.0 / 6.0) * p;
    return t * p;
}

static double poly_cos_q(double t) {
    double t2 = t * t;
    double p = 1.0 - t2 * (1.0 / 90.0);
    p = 1.0 - t2 * (1.0 / 56.0) * p;
    p = 1.0 - t2 * (1.0 / 30.0) * p;
    p = 1.0 - t2 * (1.0 / 12.0) * p;
    return 1.0 - 0.5 * t2 * p;
}

static void sin_cos_w0(double w0, double *sin_out, double *cos_out) {
    const double pi     = 3.14159265358979323846;
    const double pi_2   = 1.57079632679489661923;
    const double pi_4   = 0.78539816339744830962;
    const double pi_3_4 = 2.35619449019234492885;
    if (w0 <= pi_4) {
        *sin_out = poly_sin_q(w0);
        *cos_out = poly_cos_q(w0);
    } else if (w0 <= pi_3_4) {
        double t = w0 - pi_2;
        *sin_out = poly_cos_q(t);
        *cos_out = -poly_sin_q(t);
    } else {
        double t = pi - w0;
        *sin_out = poly_sin_q(t);
        *cos_out = -poly_cos_q(t);
    }
}

DSP_INLINE_CRITICAL float dsp_flush_tiny(float x) {
    return (x > -1.0e-20f && x < 1.0e-20f) ? 0.0f : x;
}

// Snap to target once within 1e-7 so combined low gains smooth cleanly without stalling in subnormals.
DSP_INLINE_CRITICAL float dsp_smooth_step(float cur, float target, float alpha) {
    float diff = target - cur;
    if (diff > -1.0e-7f && diff < 1.0e-7f) return target;
    float next = cur + alpha * diff;
    return (next == cur) ? target : next;
}

DSP_INLINE_CRITICAL uint16_t peak_u16_from_abs(float a) {
    if (a <= 0.0f) return 0u;
    if (a >= 1.0f) return 32768u;
    uint32_t v = (uint32_t)(a * 32768.0f + 0.5f);
    return (uint16_t)(v > 32768u ? 32768u : v);
}

bool dsp_float_sane(float x) {
    return (x == x) && (x > -100000.0f && x < 100000.0f);
}

bool dsp_biquad_stable(const dsp_biquad_coeff_t *c) {
    if (!dsp_float_sane(c->b0) || !dsp_float_sane(c->b1) || !dsp_float_sane(c->b2) ||
        !dsp_float_sane(c->a1) || !dsp_float_sane(c->a2)) return false;
    // +24 dB shelves reach |b1| ~ 31.7; stability is decided by the poles (a1, a2) only.
    if (!(c->b0 > -64.0f && c->b0 < 64.0f &&
          c->b1 > -64.0f && c->b1 < 64.0f &&
          c->b2 > -64.0f && c->b2 < 64.0f &&
          c->a1 > -2.0f && c->a1 < 2.0f)) return false;
    if (!(c->a2 > -1.0f && c->a2 < 1.0f)) return false;
    float abs_a1 = c->a1 < 0.0f ? -c->a1 : c->a1;
    return (1.0f + c->a2) > abs_a1;
}

// Verify Jury stability directly on the rounded float32 TPT SVF transition matrix F:
//   F = [[2*a1 - 1, -2*a2], [2*a2, 1 - 2*a3]]
//   det(F) = (2*a1 - 1)*(1 - 2*a3) + 4*a2^2, trace(F) = 2*(a1 - a3).
bool dsp_svf_stable(const dsp_svf_coeff_t *c) {
    if (!c) return false;
    if (!dsp_float_sane(c->a1) || !dsp_float_sane(c->a2) || !dsp_float_sane(c->a3) ||
        !dsp_float_sane(c->m0) || !dsp_float_sane(c->m1) || !dsp_float_sane(c->m2)) return false;
    // Unity bypass has a1=a2=a3=0, m0=1, m1=m2=0.
    if (c->a1 == 0.0f && c->a2 == 0.0f && c->a3 == 0.0f &&
        c->m0 == 1.0f && c->m1 == 0.0f && c->m2 == 0.0f) return true;
    if (!(c->a1 > 0.0f && c->a1 < 1.0f && c->a2 > 0.0f && c->a3 > 0.0f && c->a3 < 1.0f)) return false;
    if (!(c->m0 > -64.0f && c->m0 < 64.0f &&
          c->m1 > -1024.0f && c->m1 < 1024.0f &&
          c->m2 > -64.0f && c->m2 < 64.0f)) return false;
    float det = (2.0f * c->a1 - 1.0f) * (1.0f - 2.0f * c->a3) + 4.0f * c->a2 * c->a2;
    float tr = 2.0f * (c->a1 - c->a3);
    float abs_tr = tr < 0.0f ? -tr : tr;
    if (!(det > -1.0f && det < 1.0f)) return false;
    return (1.0f + det) > abs_tr;
}

bool dsp_eq_band_def_sanitize(dsp_eq_band_def_t *d) {
    if (!d) return false;
    if (d->type > DSP_EQ_FILT_HSC) return false;
    if (!dsp_float_sane(d->fc_hz) || !dsp_float_sane(d->gain_db) || !dsp_float_sane(d->q)) return false;
    d->enabled = d->enabled ? 1u : 0u;
    d->reserved = 0u;
    if (d->fc_hz < DSP_EQ_FC_MIN_HZ) d->fc_hz = DSP_EQ_FC_MIN_HZ;
    if (d->fc_hz > DSP_EQ_FC_MAX_HZ) d->fc_hz = DSP_EQ_FC_MAX_HZ;
    if (d->gain_db < -30.0f) d->gain_db = -30.0f;
    if (d->gain_db > 24.0f) d->gain_db = 24.0f;
    if (d->q < DSP_EQ_Q_MIN) d->q = DSP_EQ_Q_MIN;
    if (d->q > DSP_EQ_Q_MAX) d->q = DSP_EQ_Q_MAX;
    return true;
}

void dsp_eq_default_defs(dsp_eq_band_def_t defs[DSP_EQ_BANDS]) {
    static const float default_fc[DSP_EQ_BANDS] = {
        31.5f, 63.0f, 125.0f, 250.0f, 500.0f, 1000.0f,
        2000.0f, 4000.0f, 8000.0f, 12000.0f, 16000.0f
    };
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        uint8_t t = (b == 0u) ? DSP_EQ_FILT_LSC :
                    (b == DSP_EQ_BANDS - 1u) ? DSP_EQ_FILT_HSC : DSP_EQ_FILT_PK;
        float q = (t == DSP_EQ_FILT_PK) ? 1.41f : 0.71f;
        defs[b] = (dsp_eq_band_def_t){
            .type = t,
            .enabled = 1u,
            .reserved = 0u,
            .fc_hz = default_fc[b],
            .gain_db = 0.0f,
            .q = q
        };
    }
}

bool dsp_compute_rbj_biquad(const dsp_eq_band_def_t *def, dsp_biquad_coeff_t *out_coeff) {
    if (!def || !out_coeff) return false;
    dsp_eq_band_def_t d = *def;
    if (!dsp_eq_band_def_sanitize(&d)) return false;

    if (!d.enabled || (d.gain_db > -0.0005f && d.gain_db < 0.0005f)) {
        *out_coeff = (dsp_biquad_coeff_t){ 1.0f, 0.0f, 0.0f, 0.0f, 0.0f };
        return true;
    }

    const double fs = 48000.0;
    const double two_pi = 6.28318530717958647692;
    const double gdb = (double)d.gain_db;
    const double a_amp = pow10_d(gdb * 0.025);      // 10^(gdb / 40)
    const double sqrt_a = pow10_d(gdb * 0.0125);    // sqrt(A) = 10^(gdb / 80)
    const double w0 = two_pi * (double)d.fc_hz / fs;
    double sw = 0.0, cw = 1.0;
    sin_cos_w0(w0, &sw, &cw);
    const double alpha = sw / (2.0 * (double)d.q);

    double b0, b1, b2, a0, a1, a2;
    if (d.type == DSP_EQ_FILT_PK) {
        b0 = 1.0 + alpha * a_amp;
        b1 = -2.0 * cw;
        b2 = 1.0 - alpha * a_amp;
        a0 = 1.0 + alpha / a_amp;
        a1 = -2.0 * cw;
        a2 = 1.0 - alpha / a_amp;
    } else if (d.type == DSP_EQ_FILT_LSC) {
        double sa = 2.0 * sqrt_a * alpha;
        b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cw + sa);
        b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cw);
        b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cw - sa);
        a0 = (a_amp + 1.0) + (a_amp - 1.0) * cw + sa;
        a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cw);
        a2 = (a_amp + 1.0) + (a_amp - 1.0) * cw - sa;
    } else {
        double sa = 2.0 * sqrt_a * alpha;
        b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cw + sa);
        b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cw);
        b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cw - sa);
        a0 = (a_amp + 1.0) - (a_amp - 1.0) * cw + sa;
        a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cw);
        a2 = (a_amp + 1.0) - (a_amp - 1.0) * cw - sa;
    }

    if (a0 == 0.0) return false;
    double inv_a0 = 1.0 / a0;
    dsp_biquad_coeff_t c = {
        .b0 = (float)(b0 * inv_a0),
        .b1 = (float)(b1 * inv_a0),
        .b2 = (float)(b2 * inv_a0),
        .a1 = (float)(a1 * inv_a0),
        .a2 = (float)(a2 * inv_a0)
    };
    if (!dsp_biquad_stable(&c)) return false;
    *out_coeff = c;
    return true;
}

// Compute Cytomic TPT SVF coefficients in double precision, mathematically identical to RBJ PK/LSC/HSC,
// then verify stability on the rounded float32 coefficients (Core 0 only).
bool dsp_compute_svf(const dsp_eq_band_def_t *def, dsp_svf_coeff_t *out_coeff) {
    if (!def || !out_coeff) return false;
    dsp_eq_band_def_t d = *def;
    if (!dsp_eq_band_def_sanitize(&d)) return false;

    if (!d.enabled || (d.gain_db > -0.0005f && d.gain_db < 0.0005f)) {
        *out_coeff = (dsp_svf_coeff_t){ 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f };
        return true;
    }

    const double fs = 48000.0;
    const double pi = 3.14159265358979323846;
    const double gdb = (double)d.gain_db;
    const double a_amp = pow10_d(gdb * 0.025);   // 10^(gdb / 40)
    const double sqrt_a = pow10_d(gdb * 0.0125); // sqrt(A) = 10^(gdb / 80)
    const double half_w0 = pi * (double)d.fc_hz / fs;
    double sh = 0.0, ch = 1.0;
    sin_cos_w0(half_w0, &sh, &ch);
    if (ch <= 1.0e-12) return false;
    const double g0 = sh / ch; // tan(pi * fc / fs)

    double g, k, m0, m1, m2;
    if (d.type == DSP_EQ_FILT_PK) {
        g = g0;
        k = 1.0 / ((double)d.q * a_amp);
        m0 = 1.0;
        m1 = k * (a_amp * a_amp - 1.0);
        m2 = 0.0;
    } else if (d.type == DSP_EQ_FILT_LSC) {
        g = g0 / sqrt_a;
        k = 1.0 / (double)d.q;
        m0 = 1.0;
        m1 = k * (a_amp - 1.0);
        m2 = a_amp * a_amp - 1.0;
    } else {
        g = g0 * sqrt_a;
        k = 1.0 / (double)d.q;
        m0 = a_amp * a_amp;
        m1 = k * (1.0 - a_amp) * a_amp;
        m2 = 1.0 - a_amp * a_amp;
    }

    double denom = 1.0 + g * (g + k);
    if (denom <= 0.0) return false;
    double a1 = 1.0 / denom;
    double a2 = g * a1;
    double a3 = g * a2;

    dsp_svf_coeff_t c = {
        .a1 = (float)a1,
        .a2 = (float)a2,
        .a3 = (float)a3,
        .m0 = (float)m0,
        .m1 = (float)m1,
        .m2 = (float)m2
    };
    if (!dsp_svf_stable(&c)) return false;
    *out_coeff = c;
    return true;
}

static bool svf_coeff_equal(const dsp_svf_coeff_t *a, const dsp_svf_coeff_t *b) {
    return a->a1 == b->a1 && a->a2 == b->a2 && a->a3 == b->a3 &&
           a->m0 == b->m0 && a->m1 == b->m1 && a->m2 == b->m2;
}

static bool bank_cfg_equal(const dsp_eq_bank_cfg_t *a, const dsp_eq_bank_cfg_t *b) {
    if (a->enabled != b->enabled || a->count != b->count ||
        a->eq_target != b->eq_target ||
        a->pre_gain != b->pre_gain || a->post_gain != b->post_gain) return false;
    for (unsigned i = 0; i < a->count; i++) {
        if (!svf_coeff_equal(&a->stages[i], &b->stages[i])) return false;
    }
    return true;
}

static float freq_ratio_dist(float f1, float f2) {
    if (f1 <= 0.0f || f2 <= 0.0f) return 1.0e9f;
    return (f1 >= f2) ? (f1 / f2) : (f2 / f1);
}

// Build an optimized, cut/boost-interleaved SVF bank snapshot (Core 0 only).
// Pairing each high-Q boost immediately after its closest-frequency cut minimizes intermediate
// peak amplitude (e.g. 5x +6dB & 5x -6dB Q20 LSC stays near 0 dB instead of +104 dB error).
static void build_eq_bank_cfg(bool enabled, uint8_t eq_target, float preamp_linear,
                              const dsp_eq_band_def_t defs[DSP_EQ_BANDS],
                              dsp_eq_bank_cfg_t *out_cfg) {
    out_cfg->enabled = enabled;
    out_cfg->count = 0u;
    out_cfg->eq_target = (eq_target == DSP_EQ_TARGET_GAME_ONLY) ? DSP_EQ_TARGET_GAME_ONLY : DSP_EQ_TARGET_ALL;
    out_cfg->pre_gain = (preamp_linear <= 1.0f) ? preamp_linear : 1.0f;
    out_cfg->post_gain = (preamp_linear > 1.0f) ? preamp_linear : 1.0f;

    unsigned cut_idx[DSP_EQ_BANDS];
    unsigned cut_cnt = 0u;
    unsigned boost_idx[DSP_EQ_BANDS];
    unsigned boost_cnt = 0u;
    dsp_svf_coeff_t raw_coeffs[DSP_EQ_BANDS];

    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        if (!defs[b].enabled || (defs[b].gain_db > -0.0005f && defs[b].gain_db < 0.0005f)) {
            continue;
        }
        if (!dsp_compute_svf(&defs[b], &raw_coeffs[b])) continue;
        if (defs[b].gain_db < 0.0f) cut_idx[cut_cnt++] = b;
        else boost_idx[boost_cnt++] = b;
    }

    // Sort boosts by descending resonance severity (gain_db * q) so sharpest boosts pair first.
    for (unsigned i = 1; i < boost_cnt; i++) {
        unsigned key = boost_idx[i];
        float key_score = defs[key].gain_db * defs[key].q;
        unsigned j = i;
        while (j > 0u) {
            unsigned prev = boost_idx[j - 1u];
            if (defs[prev].gain_db * defs[prev].q >= key_score) break;
            boost_idx[j] = prev;
            j--;
        }
        boost_idx[j] = key;
    }

    bool cut_used[DSP_EQ_BANDS];
    for (unsigned i = 0; i < DSP_EQ_BANDS; i++) cut_used[i] = false;

    unsigned paired_order[DSP_EQ_BANDS];
    unsigned paired_cnt = 0u;
    unsigned rem_boosts[DSP_EQ_BANDS];
    unsigned rem_boost_cnt = 0u;

    for (unsigned i = 0; i < boost_cnt; i++) {
        unsigned bi = boost_idx[i];
        int best_ci = -1;
        float best_dist = 1.0e9f;
        for (unsigned j = 0; j < cut_cnt; j++) {
            if (cut_used[j]) continue;
            unsigned ci = cut_idx[j];
            float d = freq_ratio_dist(defs[bi].fc_hz, defs[ci].fc_hz);
            // Prefer same filter type on tie (exact pole-zero cancellation for matching shelves/bells).
            if (defs[bi].type != defs[ci].type) d *= 1.02f;
            if (d < best_dist) {
                best_dist = d;
                best_ci = (int)j;
            }
        }
        if (best_ci >= 0) {
            cut_used[best_ci] = true;
            paired_order[paired_cnt++] = cut_idx[best_ci];
            paired_order[paired_cnt++] = bi;
        } else {
            rem_boosts[rem_boost_cnt++] = bi;
        }
    }

    // Order: [unmatched cuts] -> [paired (cut, boost)...] -> [unmatched boosts (mildest first)].
    unsigned pos = 0u;
    for (unsigned j = 0; j < cut_cnt; j++) {
        if (!cut_used[j]) out_cfg->stages[pos++] = raw_coeffs[cut_idx[j]];
    }
    for (unsigned i = 0; i < paired_cnt; i++) {
        out_cfg->stages[pos++] = raw_coeffs[paired_order[i]];
    }
    for (unsigned i = rem_boost_cnt; i > 0u; i--) {
        out_cfg->stages[pos++] = raw_coeffs[rem_boosts[i - 1u]];
    }
    out_cfg->count = (uint8_t)pos;
    for (unsigned i = pos; i < DSP_EQ_BANDS; i++) {
        out_cfg->stages[i] = (dsp_svf_coeff_t){ 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f };
    }
}

DSP_INLINE_CRITICAL int16_t read_s16le(const uint8_t *p) {
    return (int16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static void put_u16le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put_u32le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

// Explicit volatile/field-by-field SRAM helpers keep GCC from emitting Flash-resident memset()/memcpy().
DSP_INLINE_CRITICAL void zero_svf_states_inline(dsp_svf_state_t st[DSP_EQ_BANDS]) {
    volatile float *p = (volatile float *)st;
    for (unsigned i = 0; i < DSP_EQ_BANDS * 4u; i++) {
        p[i] = 0.0f;
    }
}

DSP_INLINE_CRITICAL void copy_svf_states_inline(dsp_svf_state_t dst[DSP_EQ_BANDS],
                                                const dsp_svf_state_t src[DSP_EQ_BANDS]) {
    volatile float *d = (volatile float *)dst;
    const volatile float *s = (const volatile float *)src;
    for (unsigned i = 0; i < DSP_EQ_BANDS * 4u; i++) {
        d[i] = s[i];
    }
}

DSP_INLINE_CRITICAL void copy_bank_cfg_inline(dsp_eq_bank_cfg_t *dst, const dsp_eq_bank_cfg_t *src) {
    dst->enabled = src->enabled;
    dst->count = src->count;
    dst->eq_target = src->eq_target;
    dst->pre_gain = src->pre_gain;
    dst->post_gain = src->post_gain;
    unsigned n = src->count;
    if (n > DSP_EQ_BANDS) n = DSP_EQ_BANDS;
    for (unsigned i = 0; i < n; i++) {
        dst->stages[i].a1 = src->stages[i].a1;
        dst->stages[i].a2 = src->stages[i].a2;
        dst->stages[i].a3 = src->stages[i].a3;
        dst->stages[i].m0 = src->stages[i].m0;
        dst->stages[i].m1 = src->stages[i].m1;
        dst->stages[i].m2 = src->stages[i].m2;
    }
}

void dsp_eq_reset_states(dsp_eq_t *eq) {
    zero_svf_states_inline(eq->cur_st);
    zero_svf_states_inline(eq->next_st);
}

DSP_INLINE_CRITICAL void zero_f32_inline(float *dst, unsigned n) {
    volatile float *vd = dst;
    for (unsigned i = 0; i < n; i++) {
        vd[i] = 0.0f;
    }
}

// Block-oriented TPT SVF EQ engine (outer loop = stage, inner loop = samples) so coefficients
// and filter states stay in FPv5-SP registers across all 32 frames. Returns false if NaN/Inf/runaway
// (> 1e5) is detected, clearing that bank's states and zeroing the block output.
static bool __attribute__((noinline)) DSP_TIME_CRITICAL(dsp_eq_run_bank_block)(
    const dsp_eq_bank_cfg_t *cfg,
    dsp_svf_state_t st[DSP_EQ_BANDS],
    float *buf_l, float *buf_r,
    unsigned frames)
{
    if (!cfg->enabled || frames == 0u) return true;
    const float pre = cfg->pre_gain;
    if (pre != 1.0f) {
        for (unsigned i = 0; i < frames; i++) {
            buf_l[i] *= pre;
            buf_r[i] *= pre;
        }
    }

    unsigned n = cfg->count;
    if (n > DSP_EQ_BANDS) n = DSP_EQ_BANDS;
    for (unsigned b = 0; b < n; b++) {
        const dsp_svf_coeff_t *c = &cfg->stages[b];
        dsp_svf_state_t *s = &st[b];
        const float a1 = c->a1;
        const float a2 = c->a2;
        const float a3 = c->a3;
        const float m0 = c->m0;
        const float m1 = c->m1;
        const float m2 = c->m2;
        float ic1_l = s->ic1_l;
        float ic2_l = s->ic2_l;
        float ic1_r = s->ic1_r;
        float ic2_r = s->ic2_r;

        for (unsigned i = 0; i < frames; i++) {
            float xl = buf_l[i];
            float v3_l = xl - ic2_l;
            float v1_l = a1 * ic1_l + a2 * v3_l;
            float v2_l = ic2_l + a2 * ic1_l + a3 * v3_l;
            ic1_l = 2.0f * v1_l - ic1_l;
            ic2_l = 2.0f * v2_l - ic2_l;
            buf_l[i] = m0 * xl + m1 * v1_l + m2 * v2_l;

            float xr = buf_r[i];
            float v3_r = xr - ic2_r;
            float v1_r = a1 * ic1_r + a2 * v3_r;
            float v2_r = ic2_r + a2 * ic1_r + a3 * v3_r;
            ic1_r = 2.0f * v1_r - ic1_r;
            ic2_r = 2.0f * v2_r - ic2_r;
            buf_r[i] = m0 * xr + m1 * v1_r + m2 * v2_r;
        }

        // Flush tiny states once per block (1e-18f threshold cannot decay into subnormals within 32 samples).
        s->ic1_l = (ic1_l > -1.0e-18f && ic1_l < 1.0e-18f) ? 0.0f : ic1_l;
        s->ic2_l = (ic2_l > -1.0e-18f && ic2_l < 1.0e-18f) ? 0.0f : ic2_l;
        s->ic1_r = (ic1_r > -1.0e-18f && ic1_r < 1.0e-18f) ? 0.0f : ic1_r;
        s->ic2_r = (ic2_r > -1.0e-18f && ic2_r < 1.0e-18f) ? 0.0f : ic2_r;

        if (!(ic1_l > -DSP_SVF_SANITY_LIMIT && ic1_l < DSP_SVF_SANITY_LIMIT &&
              ic2_l > -DSP_SVF_SANITY_LIMIT && ic2_l < DSP_SVF_SANITY_LIMIT &&
              ic1_r > -DSP_SVF_SANITY_LIMIT && ic1_r < DSP_SVF_SANITY_LIMIT &&
              ic2_r > -DSP_SVF_SANITY_LIMIT && ic2_r < DSP_SVF_SANITY_LIMIT)) {
            zero_svf_states_inline(st);
            zero_f32_inline(buf_l, frames);
            zero_f32_inline(buf_r, frames);
            return false;
        }
    }

    const float post = cfg->post_gain;
    bool ok = true;
    for (unsigned i = 0; i < frames; i++) {
        float xl = buf_l[i] * post;
        float xr = buf_r[i] * post;
        if (!(xl > -DSP_SVF_SANITY_LIMIT && xl < DSP_SVF_SANITY_LIMIT &&
              xr > -DSP_SVF_SANITY_LIMIT && xr < DSP_SVF_SANITY_LIMIT)) {
            ok = false;
            break;
        }
        buf_l[i] = xl;
        buf_r[i] = xr;
    }
    if (!ok) {
        zero_svf_states_inline(st);
        zero_f32_inline(buf_l, frames);
        zero_f32_inline(buf_r, frames);
        return false;
    }
    return true;
}

static float clamp_preamp_linear(int32_t *preamp_db_x100_io) {
    int32_t p = *preamp_db_x100_io;
    if (p < DSP_PREAMP_DB_MIN_X100) p = DSP_PREAMP_DB_MIN_X100;
    if (p > DSP_PREAMP_DB_MAX_X100) p = DSP_PREAMP_DB_MAX_X100;
    *preamp_db_x100_io = p;
    float lin = dsp_db_x100_to_linear(p);
    if (lin < DSP_EQ_PREAMP_MIN_LINEAR) lin = DSP_EQ_PREAMP_MIN_LINEAR;
    if (lin > DSP_EQ_PREAMP_MAX_LINEAR) lin = DSP_EQ_PREAMP_MAX_LINEAR;
    return lin;
}

void dsp_eq_init_flat(dsp_eq_t *eq, bool enabled) {
    memset(eq, 0, sizeof(*eq));
    eq->enabled = enabled;
    eq->preamp_db_x100 = 0;
    eq->preamp_linear = 1.0f;
    dsp_eq_default_defs(eq->defs);
    build_eq_bank_cfg(enabled, DSP_EQ_TARGET_ALL, 1.0f, eq->defs, &eq->staged_cfg);
    eq->cur_cfg = eq->staged_cfg;
    eq->staged_gen = 1u;
    eq->active_gen = 1u;
    eq->next_gen = 1u;
    eq->xfade_pos = 0u;
    eq->out_gate = 1.0f;
    eq->fault_mute = 1.0f;
    zero_svf_states_inline(eq->cur_st);
    zero_svf_states_inline(eq->next_st);
}

void dsp_eq_set_preamp_db_x100(dsp_eq_t *eq, int32_t preamp_db_x100) {
    float lin = clamp_preamp_linear(&preamp_db_x100);
    dsp_eq_band_def_t defs_copy[DSP_EQ_BANDS];
    bool en_now;
    uint8_t tgt_now;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    en_now = eq->enabled;
    tgt_now = eq->staged_cfg.eq_target;
    memcpy(defs_copy, eq->defs, sizeof(defs_copy));
    dsp_unlock_irq(irq);

    dsp_eq_bank_cfg_t next_cfg;
    build_eq_bank_cfg(en_now, tgt_now, lin, defs_copy, &next_cfg);

    dsp_lock_irq(&irq);
    eq->preamp_db_x100 = (int16_t)preamp_db_x100;
    eq->preamp_linear = lin;
    if (!bank_cfg_equal(&eq->staged_cfg, &next_cfg)) {
        eq->staged_cfg = next_cfg;
        eq->staged_gen++;
    }
    dsp_unlock_irq(irq);
}

bool dsp_eq_set_band_def(dsp_eq_t *eq, unsigned band, const dsp_eq_band_def_t *def) {
    if (band >= DSP_EQ_BANDS || !def) return false;
    dsp_eq_band_def_t clean = *def;
    dsp_svf_coeff_t coeff;
    if (!dsp_eq_band_def_sanitize(&clean)) return false;
    if (!dsp_compute_svf(&clean, &coeff)) return false;

    dsp_eq_band_def_t defs_copy[DSP_EQ_BANDS];
    bool en_now;
    uint8_t tgt_now;
    float pre_lin;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    en_now = eq->enabled;
    tgt_now = eq->staged_cfg.eq_target;
    pre_lin = eq->preamp_linear;
    memcpy(defs_copy, eq->defs, sizeof(defs_copy));
    dsp_unlock_irq(irq);

    defs_copy[band] = clean;
    dsp_eq_bank_cfg_t next_cfg;
    build_eq_bank_cfg(en_now, tgt_now, pre_lin, defs_copy, &next_cfg);

    dsp_lock_irq(&irq);
    eq->defs[band] = clean;
    if (!bank_cfg_equal(&eq->staged_cfg, &next_cfg)) {
        eq->staged_cfg = next_cfg;
        eq->staged_gen++;
    }
    dsp_unlock_irq(irq);
    return true;
}

void dsp_eq_commit_defs(dsp_eq_t *eq, int32_t preamp_db_x100, const dsp_eq_band_def_t defs[DSP_EQ_BANDS]) {
    float lin = clamp_preamp_linear(&preamp_db_x100);
    dsp_eq_band_def_t clean_defs[DSP_EQ_BANDS];
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        clean_defs[b] = defs[b];
        dsp_svf_coeff_t tmp;
        if (!dsp_eq_band_def_sanitize(&clean_defs[b]) ||
            !dsp_compute_svf(&clean_defs[b], &tmp)) {
            clean_defs[b] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 0u, 0u, 1000.0f, 0.0f, 1.41f };
        }
    }

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    bool en_now = eq->enabled;
    uint8_t tgt_now = eq->staged_cfg.eq_target;
    dsp_unlock_irq(irq);

    dsp_eq_bank_cfg_t next_cfg;
    build_eq_bank_cfg(en_now, tgt_now, lin, clean_defs, &next_cfg);

    dsp_lock_irq(&irq);
    eq->preamp_db_x100 = (int16_t)preamp_db_x100;
    eq->preamp_linear = lin;
    memcpy(eq->defs, clean_defs, sizeof(eq->defs));
    if (!bank_cfg_equal(&eq->staged_cfg, &next_cfg)) {
        eq->staged_cfg = next_cfg;
        eq->staged_gen++;
    }
    dsp_unlock_irq(irq);
}

void dsp_eq_process_stereo(dsp_eq_t *eq, float *l_io, float *r_io) {
    if (eq->active_gen != eq->staged_gen) {
        copy_bank_cfg_inline(&eq->cur_cfg, &eq->staged_cfg);
        zero_svf_states_inline(eq->cur_st);
        eq->active_gen = eq->staged_gen;
        eq->xfade_pos = 0u;
    }
    if (!eq->cur_cfg.enabled) return;
    (void)dsp_eq_run_bank_block(&eq->cur_cfg, eq->cur_st, l_io, r_io, 1u);
}

static void recompute_gains_unlocked(dsp_mixer_t *m) {
    bool master_muted = (m->params.user_mute_mask & DSP_MUTE_MASTER) != 0u;
    bool game_muted = (m->params.user_mute_mask & DSP_MUTE_GAME) != 0u;
    bool pc_user_muted = (m->params.user_mute_mask & DSP_MUTE_PC) != 0u;
    bool mic_user_muted = (m->params.user_mute_mask & DSP_MUTE_MIC_SEND) != 0u;

    m->target_game_gain = game_muted ? 0.0f : dsp_db_x100_to_linear(m->params.game_db_x100);
    m->target_master_gain = master_muted ? 0.0f : dsp_db_x100_to_linear(m->params.master_db_x100);

    for (unsigned ch = 0; ch < 2u; ch++) {
        bool win_muted = ((m->params.win_mute_mask & 1u) != 0u) ||
                         ((m->params.win_mute_mask & (1u << (ch + 1u))) != 0u) ||
                         (m->params.win_vol_db_x100[0] <= -6000) ||
                         (m->params.win_vol_db_x100[ch + 1u] <= -6000);
        int32_t db = m->params.win_vol_db_x100[0] + m->params.win_vol_db_x100[ch + 1u] + m->params.pc_trim_db_x100;
        float g = (win_muted || pc_user_muted) ? 0.0f : dsp_db_x100_to_linear(db);
        if (ch == 0u) m->target_pc_gain_l = g;
        else m->target_pc_gain_r = g;
    }

    // Combined output-referenced targets prevent quadratic overshoot when Game/PC and Master move oppositely.
    m->target_game_out = m->target_game_gain * m->target_master_gain;
    m->target_pc_out_l = m->target_pc_gain_l * m->target_master_gain;
    m->target_pc_out_r = m->target_pc_gain_r * m->target_master_gain;

    for (unsigned ch = 0; ch < 2u; ch++) {
        bool c_muted = ((m->params.chat_win_mute_mask & 1u) != 0u) ||
                       ((m->params.chat_win_mute_mask & (1u << (ch + 1u))) != 0u) ||
                       (m->params.chat_win_vol_db_x100[0] <= -6000) ||
                       (m->params.chat_win_vol_db_x100[ch + 1u] <= -6000);
        int32_t cdb = m->params.chat_win_vol_db_x100[0] + m->params.chat_win_vol_db_x100[ch + 1u] + m->params.mic_send_db_x100;
        float cg = (c_muted || mic_user_muted) ? 0.0f : dsp_db_x100_to_linear(cdb);
        if (ch == 0u) m->chat.gain_l = cg;
        else m->chat.gain_r = cg;
    }
}

void dsp_mixer_init(dsp_mixer_t *m) {
    memset(m, 0, sizeof(*m));
    m->sw_low = DSP_RING_CAPACITY;
    m->pc_low = DSP_RING_CAPACITY;
    m->pc_step_q16 = 65536u;
    m->params.game_db_x100 = DSP_GAME_DB_DEFAULT_X100;
    m->params.master_db_x100 = DSP_MASTER_DB_DEFAULT_X100;
    m->params.pc_trim_db_x100 = DSP_PC_TRIM_DB_DEFAULT_X100;
    m->params.mic_send_db_x100 = DSP_MIC_SEND_DB_DEFAULT_X100;
    m->params.eq_enabled = false;
    m->params.eq_target = DSP_EQ_TARGET_ALL;
    dsp_eq_init_flat(&m->eq, false);
    recompute_gains_unlocked(m);
    m->cur_game_gain = m->target_game_gain;
    m->cur_pc_gain_l = m->target_pc_gain_l;
    m->cur_pc_gain_r = m->target_pc_gain_r;
    m->cur_master_gain = m->target_master_gain;
    m->cur_game_out = m->target_game_out;
    m->cur_pc_out_l = m->target_pc_out_l;
    m->cur_pc_out_r = m->target_pc_out_r;
    m->cur_pc_eq_split = 1.0f;
    m->cur_pc_eq_out_l = m->target_pc_out_l;
    m->cur_pc_eq_out_r = m->target_pc_out_r;
    m->cur_pc_bypass_out_l = 0.0f;
    m->cur_pc_bypass_out_r = 0.0f;
    m->meter_master_env = m->target_master_gain;
    m->eq.prev_game_muted = (m->target_game_out == 0.0f);
    m->eq.mute_gate_armed = false;
}

void dsp_mixer_recompute_gains(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_params_and_preamp(dsp_mixer_t *m, const dsp_params_t *p, int32_t preamp_db_x100) {
    float lin = clamp_preamp_linear(&preamp_db_x100);
    dsp_eq_band_def_t defs_copy[DSP_EQ_BANDS];
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    memcpy(defs_copy, m->eq.defs, sizeof(defs_copy));
    dsp_unlock_irq(irq);

    dsp_eq_bank_cfg_t next_cfg;
    build_eq_bank_cfg(p->eq_enabled, p->eq_target, lin, defs_copy, &next_cfg);

    dsp_lock_irq(&irq);
    m->params = *p;
    m->eq.enabled = p->eq_enabled;
    m->eq.preamp_db_x100 = (int16_t)preamp_db_x100;
    m->eq.preamp_linear = lin;
    if (!bank_cfg_equal(&m->eq.staged_cfg, &next_cfg)) {
        m->eq.staged_cfg = next_cfg;
        m->eq.staged_gen++;
    }
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_params(dsp_mixer_t *m, const dsp_params_t *p) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    int32_t pre_db = m->eq.preamp_db_x100;
    dsp_unlock_irq(irq);
    dsp_mixer_set_params_and_preamp(m, p, pre_db);
}

void dsp_mixer_apply_profile_atomic(dsp_mixer_t *m, const dsp_params_t *p,
                                    int32_t preamp_db_x100, const dsp_eq_band_def_t defs[DSP_EQ_BANDS],
                                    bool instant_gains) {
    float lin = clamp_preamp_linear(&preamp_db_x100);
    dsp_eq_band_def_t clean_defs[DSP_EQ_BANDS];
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        clean_defs[b] = defs[b];
        dsp_svf_coeff_t tmp;
        if (!dsp_eq_band_def_sanitize(&clean_defs[b]) ||
            !dsp_compute_svf(&clean_defs[b], &tmp)) {
            clean_defs[b] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 0u, 0u, 1000.0f, 0.0f, 1.41f };
        }
    }

    dsp_eq_bank_cfg_t next_cfg;
    build_eq_bank_cfg(p->eq_enabled, p->eq_target, lin, clean_defs, &next_cfg);

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->params = *p;
    m->eq.enabled = p->eq_enabled;
    m->eq.preamp_db_x100 = (int16_t)preamp_db_x100;
    m->eq.preamp_linear = lin;
    memcpy(m->eq.defs, clean_defs, sizeof(m->eq.defs));
    if (instant_gains || !bank_cfg_equal(&m->eq.staged_cfg, &next_cfg)) {
        m->eq.staged_cfg = next_cfg;
        m->eq.staged_gen++;
    }
    if (instant_gains) {
        m->eq.snap_immediate = true;
    }
    recompute_gains_unlocked(m);
    if (instant_gains) {
        float init_split = (p->eq_target == DSP_EQ_TARGET_GAME_ONLY) ? 0.0f : 1.0f;
        m->cur_game_gain = m->target_game_gain;
        m->cur_pc_gain_l = m->target_pc_gain_l;
        m->cur_pc_gain_r = m->target_pc_gain_r;
        m->cur_master_gain = m->target_master_gain;
        m->cur_game_out = m->target_game_out;
        m->cur_pc_out_l = m->target_pc_out_l;
        m->cur_pc_out_r = m->target_pc_out_r;
        m->cur_pc_eq_split = init_split;
        m->cur_pc_eq_out_l = m->target_pc_out_l * init_split;
        m->cur_pc_eq_out_r = m->target_pc_out_r * init_split;
        m->cur_pc_bypass_out_l = m->target_pc_out_l * (1.0f - init_split);
        m->cur_pc_bypass_out_r = m->target_pc_out_r * (1.0f - init_split);
        m->meter_master_env = m->target_master_gain;
        m->eq.prev_game_muted = (m->target_game_out == 0.0f);
        m->eq.mute_gate_armed = false;
    }
    dsp_unlock_irq(irq);
}

static void dsp_pc_flush_unlocked(dsp_mixer_t *m) {
    m->pc_read = m->pc_write;
    m->pc_primed = false;
    m->pc_stale_blocks = 0u;
    m->pc_fade_in = 0u;
    m->pc_phase_q16 = 0;
    m->pc_step_q16 = 65536u;
    m->pc_err_lp = 0.0f;
    m->pc_low = DSP_RING_CAPACITY;
}

static void dsp_chat_flush_unlocked(dsp_chat_tx_t *c) {
    c->read = c->write;
    c->primed = false;
    c->prime_ticks = 0;
}

// Atomically stop/flush USB PC & Chat streams BEFORE clearing Windows mutes so Core 1 never
// reads residual muted PCM with unmuted gains during a USB bus reset or disconnect (A-07).
void dsp_mixer_reset_usb_host_state(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->pc_active = false;
    dsp_pc_flush_unlocked(m);
    m->pc_tail_l = 0.0f;
    m->pc_tail_r = 0.0f;
    m->pc_nonzero_hold = 0u;
    m->chat.usb_active = false;
    dsp_chat_flush_unlocked(&m->chat);
    m->chat.peak_hold = 0u;
    m->test_tone_enabled = false;
    m->tone_reset_pending = true;
    for (unsigned ch = 0; ch <= 2u; ch++) {
        m->params.win_vol_db_x100[ch] = 0;
        m->params.chat_win_vol_db_x100[ch] = 0;
    }
    m->params.win_mute_mask = 0u;
    m->params.chat_win_mute_mask = 0u;
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_win_mute(dsp_mixer_t *m, uint8_t ch, bool muted) {
    if (ch > 2u) return;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (muted) m->params.win_mute_mask |= (uint8_t)(1u << ch);
    else m->params.win_mute_mask &= (uint8_t)~(1u << ch);
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_win_vol_q8(dsp_mixer_t *m, uint8_t ch, int16_t vol_q8) {
    if (ch > 2u) return;
    if (vol_q8 < DSP_WIN_VOL_Q8_MIN) vol_q8 = DSP_WIN_VOL_Q8_MIN;
    if (vol_q8 > DSP_WIN_VOL_Q8_MAX) vol_q8 = DSP_WIN_VOL_Q8_MAX;
    int32_t db_x100 = ((int32_t)vol_q8 * 100) / 256;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->params.win_vol_db_x100[ch] = db_x100;
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_chat_win_mute(dsp_mixer_t *m, uint8_t ch, bool muted) {
    if (ch > 2u) return;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (muted) m->params.chat_win_mute_mask |= (uint8_t)(1u << ch);
    else m->params.chat_win_mute_mask &= (uint8_t)~(1u << ch);
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_chat_win_vol_q8(dsp_mixer_t *m, uint8_t ch, int16_t vol_q8) {
    if (ch > 2u) return;
    if (vol_q8 < DSP_WIN_VOL_Q8_MIN) vol_q8 = DSP_WIN_VOL_Q8_MIN;
    if (vol_q8 > DSP_WIN_VOL_Q8_MAX) vol_q8 = DSP_WIN_VOL_Q8_MAX;
    int32_t db_x100 = ((int32_t)vol_q8 * 100) / 256;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->params.chat_win_vol_db_x100[ch] = db_x100;
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_eq_enabled(dsp_mixer_t *m, bool enabled) {
    dsp_eq_band_def_t defs_copy[DSP_EQ_BANDS];
    float pre_lin;
    uint8_t tgt_now;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    pre_lin = m->eq.preamp_linear;
    tgt_now = m->params.eq_target;
    memcpy(defs_copy, m->eq.defs, sizeof(defs_copy));
    dsp_unlock_irq(irq);

    dsp_eq_bank_cfg_t next_cfg;
    build_eq_bank_cfg(enabled, tgt_now, pre_lin, defs_copy, &next_cfg);

    dsp_lock_irq(&irq);
    m->eq.enabled = enabled;
    m->params.eq_enabled = enabled;
    if (!bank_cfg_equal(&m->eq.staged_cfg, &next_cfg)) {
        m->eq.staged_cfg = next_cfg;
        m->eq.staged_gen++;
    }
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_test_tone(dsp_mixer_t *m, bool enabled) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->test_tone_enabled = enabled;
    m->tone_reset_pending = true; // Core 1 owns the phase accumulators
    dsp_unlock_irq(irq);
}

void dsp_mixer_read_and_clear_meters(dsp_mixer_t *m, dsp_meters_t *out_meters) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    dsp_meters_t snap = m->meters;
    snap.chat_in = m->chat.peak_hold;
    m->meters.sw_l = 0;
    m->meters.sw_r = 0;
    m->meters.pc_l = 0;
    m->meters.pc_r = 0;
    m->meters.chat_in = 0;
    m->meters.out_l = 0;
    m->meters.out_r = 0;
    m->chat.peak_hold = 0;
    dsp_unlock_irq(irq);
    if (out_meters) *out_meters = snap;
}

uint32_t dsp_sw_level(const dsp_mixer_t *m) { return m->sw_write - m->sw_read; }
uint32_t dsp_pc_level(const dsp_mixer_t *m) { return m->pc_write - m->pc_read; }
uint32_t dsp_chat_level(const dsp_mixer_t *m) { return m->chat.write - m->chat.read; }

static void dsp_sw_flush_unlocked(dsp_mixer_t *m) {
    m->sw_read = m->sw_write;
    m->sw_primed = false;
    m->sw_ended = false;
    m->sw_prime_blocks = 0u;
    m->sw_fade_in = 0;
    m->sw_low = DSP_RING_CAPACITY;
}

void dsp_sw_flush(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    dsp_sw_flush_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_sw_mark_ended(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->sw_ended = true;
    dsp_unlock_irq(irq);
}

void dsp_sw_set_active(dsp_mixer_t *m, bool on) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->sw_active = on;
    if (!on) {
        dsp_sw_flush_unlocked(m);
    }
    dsp_unlock_irq(irq);
}

void dsp_sw_push_s16le(dsp_mixer_t *m, const uint8_t *pcm, unsigned frames) {
    if (!frames || frames > 64u) return;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (!m->sw_active) {
        dsp_unlock_irq(irq);
        return;
    }
    m->sw_ended = false;
    uint32_t avail = m->sw_write - m->sw_read;
    if (avail + frames > DSP_SW_HARD_HIGH) {
        m->sw_overflows++;
        m->sw_read = m->sw_write;
        m->sw_primed = false;
        m->sw_prime_blocks = 0u;
        m->sw_fade_in = 0;
    }
    uint32_t w = m->sw_write;
    for (unsigned i = 0; i < frames; i++) {
        uint32_t idx = (w + i) & DSP_RING_MASK;
        m->sw_ring[idx][0] = read_s16le(pcm + i * 4u);
        m->sw_ring[idx][1] = read_s16le(pcm + i * 4u + 2u);
    }
    m->sw_write = w + frames;
    avail = m->sw_write - m->sw_read;
    if (avail > m->sw_high) m->sw_high = avail;
    dsp_unlock_irq(irq);
}

void dsp_pc_flush(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    dsp_pc_flush_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_pc_set_active(dsp_mixer_t *m, bool on) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->pc_active = on;
    dsp_pc_flush_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_pc_push_s16le(dsp_mixer_t *m, const uint8_t *pcm, unsigned frames) {
    if (!frames || frames > 64u) return;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (!m->pc_active) {
        dsp_unlock_irq(irq);
        return;
    }
    m->pc_stale_blocks = 0u;
    uint32_t avail = m->pc_write - m->pc_read;
    if (avail + frames > DSP_PC_HARD_HIGH) {
        m->pc_overflows++;
        dsp_pc_flush_unlocked(m);
    }
    uint32_t w = m->pc_write;
    for (unsigned i = 0; i < frames; i++) {
        uint32_t idx = (w + i) & DSP_RING_MASK;
        m->pc_ring[idx][0] = read_s16le(pcm + i * 4u);
        m->pc_ring[idx][1] = read_s16le(pcm + i * 4u + 2u);
    }
    m->pc_write = w + frames;
    avail = m->pc_write - m->pc_read;
    if (avail > m->pc_high) m->pc_high = avail;
    dsp_unlock_irq(irq);
}

void dsp_chat_flush(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    dsp_chat_flush_unlocked(&m->chat);
    dsp_unlock_irq(irq);
}

void dsp_chat_set_usb_active(dsp_mixer_t *m, bool on) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->chat.usb_active = on;
    dsp_chat_flush_unlocked(&m->chat);
    if (!on) m->chat.peak_hold = 0;
    dsp_unlock_irq(irq);
}

void dsp_chat_set_uart_stream_active(dsp_mixer_t *m, bool on) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (m->chat.uart_stream_active != on) {
        m->chat.uart_stream_active = on;
        dsp_chat_flush_unlocked(&m->chat);
    }
    dsp_unlock_irq(irq);
}

void dsp_chat_push_s16le(dsp_mixer_t *m, const uint8_t *pcm, unsigned frames) {
    if (!frames || frames > 64u) return;
    int16_t mono_buf[64];
    float max_abs = 0.0f;

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (!m->chat.usb_active) {
        dsp_unlock_irq(irq);
        return;
    }
    float gl = m->chat.gain_l;
    float gr = m->chat.gain_r;
    bool queue_on = m->chat.uart_stream_active;
    dsp_unlock_irq(irq);

    const float inv_s16 = 1.0f / 32768.0f;
    for (unsigned i = 0; i < frames; i++) {
        float l = (float)read_s16le(pcm + i * 4u) * inv_s16 * gl;
        float r = (float)read_s16le(pcm + i * 4u + 2u) * inv_s16 * gr;
        float mono = 0.5f * (l + r);
        float am = mono < 0.0f ? -mono : mono;
        if (am > max_abs) max_abs = am;
        if (mono > 0.9999695f) mono = 0.9999695f;
        else if (mono < -1.0f) mono = -1.0f;
        int32_t s = (int32_t)(mono * 32768.0f);
        if (s > 32767) s = 32767;
        else if (s < -32768) s = -32768;
        mono_buf[i] = (int16_t)s;
    }

    uint16_t pk = peak_u16_from_abs(max_abs);

    dsp_lock_irq(&irq);
    if (pk > m->chat.peak_hold) m->chat.peak_hold = pk;
    if (queue_on && m->chat.uart_stream_active) {
        m->chat.prime_ticks = 0u;
        uint32_t avail = m->chat.write - m->chat.read;
        if (avail + frames > DSP_CHAT_HARD_HIGH) {
            m->chat.overflows++;
            dsp_chat_flush_unlocked(&m->chat);
        }
        uint32_t w = m->chat.write;
        for (unsigned i = 0; i < frames; i++) {
            m->chat.ring[(w + i) & DSP_RING_MASK] = mono_buf[i];
        }
        m->chat.write = w + frames;
        m->chat.received += frames;
        avail = m->chat.write - m->chat.read;
        if (avail > m->chat.high) m->chat.high = avail;
    }
    dsp_unlock_irq(irq);
}

unsigned dsp_chat_pop_mono_packet(dsp_mixer_t *m, uint8_t out_pcm[DSP_S2MIC_MAX_PCM]) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    dsp_chat_tx_t *c = &m->chat;
    if (!c->usb_active || !c->uart_stream_active) {
        dsp_unlock_irq(irq);
        return 0u;
    }
    uint32_t avail = c->write - c->read;
    if (!c->primed) {
        if (avail >= DSP_CHAT_PRIME) {
            c->primed = true;
            c->prime_ticks = 0;
        } else {
            dsp_unlock_irq(irq);
            return 0u;
        }
    }
    unsigned want = (avail > DSP_CHAT_TARGET + 32u) ? 49u :
                    (avail < DSP_CHAT_TARGET - 32u) ? 47u : 48u;
    if (avail < want) {
        // Never emit a fragment: treat as underrun and re-prime.
        c->underflows++;
        dsp_chat_flush_unlocked(c);
        dsp_unlock_irq(irq);
        return 0u;
    }
    unsigned take = want;
    uint32_t r = c->read;
    for (unsigned i = 0; i < take; i++) {
        put_u16le(out_pcm + i * 2u, (uint16_t)c->ring[(r + i) & DSP_RING_MASK]);
    }
    c->read = r + take;
    c->consumed += take;
    dsp_unlock_irq(irq);
    return take * 2u;
}

unsigned dsp_s2mic_encode(uint8_t out[128], uint8_t type, uint16_t flags, uint16_t seq, const uint8_t *pcm, uint16_t size) {
    if (size > DSP_S2MIC_MAX_PCM) size = DSP_S2MIC_MAX_PCM;
    memcpy(out, "S2MIC001", 8);
    out[8] = 1u;
    out[9] = type;
    put_u16le(out + 10, flags);
    put_u16le(out + 12, seq);
    put_u16le(out + 14, size);
    if (size && pcm) {
        memcpy(out + DSP_S2MIC_HEADER, pcm, size);
    }
    uint32_t crc = dsp_crc32(out, DSP_S2MIC_HEADER + size);
    put_u32le(out + DSP_S2MIC_HEADER + size, crc);
    return DSP_S2MIC_HEADER + size + 4u;
}

// Fast triangle-smoothed L/R check tone: L = 440 Hz, R = 660 Hz @ -24 dBFS.
DSP_INLINE_CRITICAL float tone_sample(uint32_t *phase, uint32_t step) {
    uint32_t p = *phase;
    *phase = p + step;
    int32_t signed_p = (int32_t)p;
    float t = (float)signed_p * (1.0f / 2147483648.0f);
    float at = t < 0.0f ? -t : t;
    float s = 4.0f * t * (1.0f - at);
    float sa = s < 0.0f ? -s : s;
    float clean = 0.225f * (s * sa - s) + s;
    return clean * 0.0630957f; // -24 dBFS before master_gain
}

void DSP_TIME_CRITICAL(dsp_render_i2s_block)(dsp_mixer_t *m, int32_t *out_i2s, unsigned frames) {
    if (frames == 0 || frames > DSP_I2S_BLOCK_FRAMES) return;

    int16_t sw_tmp[DSP_I2S_BLOCK_FRAMES][2];
    int16_t pc_tmp[DSP_I2S_BLOCK_FRAMES + 4][2];
    unsigned sw_real = 0;
    unsigned sw_fade_start = 0;
    unsigned pc_pop = 0;
    unsigned pc_fade_start = 0;
    bool pc_running = false;
    bool tone_on = false;
    uint8_t eq_target_mode = DSP_EQ_TARGET_ALL;
    uint32_t pc_phase_start = 0;
    uint32_t pc_step = 65536u;
    float g_game, g_pc_l, g_pc_r, g_master;
    float g_game_out, g_pc_out_l, g_pc_out_r;

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->i2s_blocks++;
    g_game = m->target_game_gain;
    g_pc_l = m->target_pc_gain_l;
    g_pc_r = m->target_pc_gain_r;
    g_master = m->target_master_gain;
    g_game_out = m->target_game_out;
    g_pc_out_l = m->target_pc_out_l;
    g_pc_out_r = m->target_pc_out_r;
    eq_target_mode = m->params.eq_target;

    // Safely adopt staged EQ bank snapshot only when not mid-crossfade (or on boot snap_immediate).
    if (m->eq.snap_immediate) {
        copy_bank_cfg_inline(&m->eq.cur_cfg, &m->eq.staged_cfg);
        zero_svf_states_inline(m->eq.cur_st);
        zero_svf_states_inline(m->eq.next_st);
        m->eq.active_gen = m->eq.staged_gen;
        m->eq.next_gen = m->eq.staged_gen;
        m->eq.xfade_pos = 0u;
        m->eq.out_gate = 1.0f;
        m->eq.fault_mute = 1.0f;
        m->eq.mute_gate_armed = false;
        m->eq.prev_game_muted = (g_game_out == 0.0f);
        m->meter_master_env = g_master;
        m->eq.snap_immediate = false;
    } else if (m->eq.xfade_pos == 0u && m->eq.active_gen != m->eq.staged_gen) {
        if (!m->eq.cur_cfg.enabled && !m->eq.staged_cfg.enabled) {
            // Both old and new banks are disabled: adopt silently with zero audio effect (A-04).
            copy_bank_cfg_inline(&m->eq.cur_cfg, &m->eq.staged_cfg);
            m->eq.active_gen = m->eq.staged_gen;
            m->eq.next_gen = m->eq.staged_gen;
        } else {
            // #1 / P1-01: Freeze old & new effective EQ/bypass path gains paired with cur_cfg / next_cfg
            // across the 384-sample crossfade so equal-loudness switches (including same-coeff eq_target + Trim)
            // never experience transient amplification.
            copy_bank_cfg_inline(&m->eq.next_cfg, &m->eq.staged_cfg);
            zero_svf_states_inline(m->eq.next_st);
            m->eq.next_gen = m->eq.staged_gen;
            float new_split = (m->eq.next_cfg.eq_target == DSP_EQ_TARGET_GAME_ONLY) ? 0.0f : 1.0f;
            m->eq.xf_old_game_out       = m->cur_game_out;
            m->eq.xf_old_pc_out_l       = m->cur_pc_out_l;
            m->eq.xf_old_pc_out_r       = m->cur_pc_out_r;
            m->eq.xf_old_pc_split       = m->cur_pc_eq_split;
            m->eq.xf_old_pc_eq_out_l    = m->cur_pc_eq_out_l;
            m->eq.xf_old_pc_eq_out_r    = m->cur_pc_eq_out_r;
            m->eq.xf_old_pc_bypass_out_l = m->cur_pc_bypass_out_l;
            m->eq.xf_old_pc_bypass_out_r = m->cur_pc_bypass_out_r;
            m->eq.xf_old_master_gain    = m->cur_master_gain;
            m->eq.xf_old_game_gain      = m->cur_game_gain;
            m->eq.xf_old_pc_gain_l      = m->cur_pc_gain_l;
            m->eq.xf_old_pc_gain_r      = m->cur_pc_gain_r;
            m->eq.xf_new_game_out       = g_game_out;
            m->eq.xf_new_pc_out_l       = g_pc_out_l;
            m->eq.xf_new_pc_out_r       = g_pc_out_r;
            m->eq.xf_new_pc_split       = new_split;
            m->eq.xf_new_pc_eq_out_l    = g_pc_out_l * new_split;
            m->eq.xf_new_pc_eq_out_r    = g_pc_out_r * new_split;
            m->eq.xf_new_pc_bypass_out_l = g_pc_out_l * (1.0f - new_split);
            m->eq.xf_new_pc_bypass_out_r = g_pc_out_r * (1.0f - new_split);
            m->eq.xf_new_master_gain    = g_master;
            m->eq.xf_new_game_gain      = g_game;
            m->eq.xf_new_pc_gain_l      = g_pc_l;
            m->eq.xf_new_pc_gain_r      = g_pc_r;
            m->eq.xfade_pos = 1u;
        }
    }

    tone_on = m->test_tone_enabled;
    bool reset_tone = m->tone_reset_pending;
    m->tone_reset_pending = false;

    uint32_t sw_avail = m->sw_write - m->sw_read;
    if (!m->sw_primed) {
        if (m->sw_active && sw_avail > 0u) {
            m->sw_prime_blocks++;
            if (sw_avail >= DSP_SW_PRIME || m->sw_ended || m->sw_prime_blocks >= DSP_SW_PRIME_MAX_BLOCKS) {
                m->sw_primed = true;
                m->sw_prime_blocks = 0u;
                m->sw_fade_in = 0u;
            }
        } else {
            m->sw_prime_blocks = 0u;
        }
    }
    if (m->sw_primed) {
        sw_fade_start = m->sw_fade_in;
        uint32_t take = sw_avail < frames ? sw_avail : frames;
        uint32_t r = m->sw_read;
        for (unsigned i = 0; i < take; i++) {
            uint32_t idx = (r + i) & DSP_RING_MASK;
            sw_tmp[i][0] = m->sw_ring[idx][0];
            sw_tmp[i][1] = m->sw_ring[idx][1];
        }
        m->sw_read = r + take;
        sw_real = take;
        uint32_t left = m->sw_write - m->sw_read;
        if (left < m->sw_low) m->sw_low = left;
        if (take < frames) {
            if (!m->sw_ended) m->sw_underflows++;
            m->sw_primed = false;
            m->sw_ended = false;
            m->sw_prime_blocks = 0u;
            m->sw_fade_in = 0u;
        } else {
            m->sw_fade_in += take;
            if (m->sw_fade_in > DSP_SW_PRIME) m->sw_fade_in = DSP_SW_PRIME;
        }
    }

    uint32_t pc_avail = m->pc_write - m->pc_read;
    if (!m->pc_primed) {
        if (m->pc_active && pc_avail >= DSP_PC_PRIME) {
            uint32_t r = m->pc_read;
            m->pc_hist[0][0] = 0;
            m->pc_hist[0][1] = 0;
            m->pc_hist[1][0] = 0;
            m->pc_hist[1][1] = 0;
            m->pc_hist[2][0] = m->pc_ring[r & DSP_RING_MASK][0];
            m->pc_hist[2][1] = m->pc_ring[r & DSP_RING_MASK][1];
            m->pc_hist[3][0] = m->pc_ring[(r + 1u) & DSP_RING_MASK][0];
            m->pc_hist[3][1] = m->pc_ring[(r + 1u) & DSP_RING_MASK][1];
            m->pc_read = r + 2u;
            m->pc_phase_q16 = 0u;
            m->pc_stale_blocks = 0u;
            m->pc_fade_in = 0u;
            m->pc_primed = true;
            pc_avail = m->pc_write - m->pc_read;
        } else if (pc_avail > 0u) {
            // Expire sub-prime stale PCM so it never concatenates onto a much later burst (M-09).
            if (++m->pc_stale_blocks >= DSP_PC_STALE_MAX_BLOCKS) {
                m->pc_read = m->pc_write;
                m->pc_stale_blocks = 0u;
                m->pc_phase_q16 = 0u;
                m->pc_err_lp = 0.0f;
                pc_avail = 0u;
            }
        } else {
            m->pc_stale_blocks = 0u;
        }
    }
    if (m->pc_primed) {
        int32_t err = (int32_t)pc_avail - (int32_t)DSP_PC_TARGET;
        m->pc_err_lp += 0.02f * ((float)err - m->pc_err_lp);
        int32_t delta = (int32_t)(m->pc_err_lp);
        if (delta > 96) delta = 96;
        if (delta < -96) delta = -96;
        pc_step = (uint32_t)(65536 + delta);
        m->pc_step_q16 = pc_step;
        pc_phase_start = m->pc_phase_q16;

        uint32_t total_phase = pc_phase_start + frames * pc_step;
        uint32_t needed = total_phase >> 16;
        if (pc_avail >= needed) {
            pc_running = true;
            pc_pop = needed;
            pc_fade_start = m->pc_fade_in;
            uint32_t r = m->pc_read;
            for (unsigned i = 0; i < needed; i++) {
                uint32_t idx = (r + i) & DSP_RING_MASK;
                pc_tmp[i][0] = m->pc_ring[idx][0];
                pc_tmp[i][1] = m->pc_ring[idx][1];
            }
            m->pc_read = r + needed;
            uint32_t left = m->pc_write - m->pc_read;
            if (left < m->pc_low) m->pc_low = left;
            m->pc_fade_in += frames;
            if (m->pc_fade_in > DSP_SW_PRIME) m->pc_fade_in = DSP_SW_PRIME;
        } else {
            if (m->pc_active && pc_avail > 0u) m->pc_underflows++;
            m->pc_read = m->pc_write;
            m->pc_primed = false;
            m->pc_stale_blocks = 0u;
            m->pc_fade_in = 0u;
            m->pc_phase_q16 = 0u;
            m->pc_err_lp = 0.0f;
        }
    }
    dsp_unlock_irq(irq);

    if (reset_tone) {
        m->tone_phase_l = 0;
        m->tone_phase_r = 0;
    }

    const float inv_s16 = 1.0f / 32768.0f;
    const float out_scale = 2147483648.0f;
    const float target_pc_split = (eq_target_mode == DSP_EQ_TARGET_GAME_ONLY) ? 0.0f : 1.0f;
    uint32_t pc_phase = pc_phase_start;
    unsigned pc_pos = 0;
    float blk_sw_l = 0.0f, blk_sw_r = 0.0f;
    float blk_pc_l = 0.0f, blk_pc_r = 0.0f;
    float blk_out_l = 0.0f, blk_out_r = 0.0f;
    uint32_t blk_clips = 0;

    float eq_l[DSP_I2S_BLOCK_FRAMES];
    float eq_r[DSP_I2S_BLOCK_FRAMES];
    float xf_new_l[DSP_I2S_BLOCK_FRAMES];
    float xf_new_r[DSP_I2S_BLOCK_FRAMES];
    float bypass_l[DSP_I2S_BLOCK_FRAMES];
    float bypass_r[DSP_I2S_BLOCK_FRAMES];
    float master_g[DSP_I2S_BLOCK_FRAMES];
    uint8_t eq_gate_mode[DSP_I2S_BLOCK_FRAMES]; // 0 = open/ramp, 1 = close, 2 = instant open (PC onset while Game muted)

    const bool xfade_active = (m->eq.xfade_pos > 0u);
    const unsigned base_xfade_pos = m->eq.xfade_pos;
    unsigned xfade_n = 0u;
    if (xfade_active) {
        unsigned xfade_rem = (unsigned)(DSP_EQ_XFADE_SAMPLES - base_xfade_pos) + 1u;
        xfade_n = (frames <= xfade_rem) ? frames : xfade_rem;
    }
    const bool eq_active_now = xfade_active
        ? (m->eq.cur_cfg.enabled || m->eq.next_cfg.enabled)
        : m->eq.cur_cfg.enabled;
    const float inv_xfade = 1.0f / (float)DSP_EQ_XFADE_SAMPLES;

    bool any_gate_open = (!eq_active_now) || (m->eq.out_gate > 0.0f);

    for (unsigned i = 0; i < frames; i++) {
        float sw_l, sw_r;
        if (i < sw_real) {
            sw_l = (float)sw_tmp[i][0] * inv_s16;
            sw_r = (float)sw_tmp[i][1] * inv_s16;
            unsigned fidx = sw_fade_start + i;
            if (fidx < DSP_SW_PRIME) {
                float ramp = (float)(fidx + 1u) * (1.0f / (float)DSP_SW_PRIME);
                sw_l *= ramp;
                sw_r *= ramp;
            }
            m->sw_tail_l = sw_l;
            m->sw_tail_r = sw_r;
        } else {
            m->sw_tail_l = dsp_flush_tiny(m->sw_tail_l * 0.90f);
            m->sw_tail_r = dsp_flush_tiny(m->sw_tail_r * 0.90f);
            sw_l = m->sw_tail_l;
            sw_r = m->sw_tail_r;
        }

        // Resample PC audio with 4-point Catmull-Rom Hermite interpolation + smooth fade-in/underrun tail (D-04)
        float pc_l, pc_r;
        if (pc_running) {
            float mu = (float)(pc_phase & 0xffffu) * (1.0f / 65536.0f);
            float y0_l = (float)m->pc_hist[0][0] * inv_s16;
            float y1_l = (float)m->pc_hist[1][0] * inv_s16;
            float y2_l = (float)m->pc_hist[2][0] * inv_s16;
            float y3_l = (float)m->pc_hist[3][0] * inv_s16;
            float c1_l = 0.5f * (y2_l - y0_l);
            float c2_l = y0_l - 2.5f * y1_l + 2.0f * y2_l - 0.5f * y3_l;
            float c3_l = 0.5f * (y3_l - y0_l) + 1.5f * (y1_l - y2_l);
            pc_l = ((c3_l * mu + c2_l) * mu + c1_l) * mu + y1_l;

            float y0_r = (float)m->pc_hist[0][1] * inv_s16;
            float y1_r = (float)m->pc_hist[1][1] * inv_s16;
            float y2_r = (float)m->pc_hist[2][1] * inv_s16;
            float y3_r = (float)m->pc_hist[3][1] * inv_s16;
            float c1_r = 0.5f * (y2_r - y0_r);
            float c2_r = y0_r - 2.5f * y1_r + 2.0f * y2_r - 0.5f * y3_r;
            float c3_r = 0.5f * (y3_r - y0_r) + 1.5f * (y1_r - y2_r);
            pc_r = ((c3_r * mu + c2_r) * mu + c1_r) * mu + y1_r;

            unsigned pfidx = pc_fade_start + i;
            if (pfidx < DSP_SW_PRIME) {
                float pramp = (float)(pfidx + 1u) * (1.0f / (float)DSP_SW_PRIME);
                pc_l *= pramp;
                pc_r *= pramp;
            }
            m->pc_tail_l = pc_l;
            m->pc_tail_r = pc_r;

            pc_phase += pc_step;
            while (pc_phase >= 65536u) {
                pc_phase -= 65536u;
                m->pc_hist[0][0] = m->pc_hist[1][0];
                m->pc_hist[0][1] = m->pc_hist[1][1];
                m->pc_hist[1][0] = m->pc_hist[2][0];
                m->pc_hist[1][1] = m->pc_hist[2][1];
                m->pc_hist[2][0] = m->pc_hist[3][0];
                m->pc_hist[2][1] = m->pc_hist[3][1];
                if (pc_pos < pc_pop) {
                    m->pc_hist[3][0] = pc_tmp[pc_pos][0];
                    m->pc_hist[3][1] = pc_tmp[pc_pos][1];
                    pc_pos++;
                } else {
                    m->pc_hist[3][0] = 0;
                    m->pc_hist[3][1] = 0;
                }
            }
        } else {
            m->pc_tail_l = dsp_flush_tiny(m->pc_tail_l * 0.90f);
            m->pc_tail_r = dsp_flush_tiny(m->pc_tail_r * 0.90f);
            pc_l = m->pc_tail_l;
            pc_r = m->pc_tail_r;
        }

        // Track whether PC stream has non-zero audio (Windows leaves alt=1 open with digital zeros when idle).
        bool pc_nonzero = (pc_l > 1.0e-5f || pc_l < -1.0e-5f || pc_r > 1.0e-5f || pc_r < -1.0e-5f);
        if (pc_nonzero) {
            m->pc_nonzero_hold = 2400u; // 50 ms hold
        } else if (m->pc_nonzero_hold > 0u) {
            m->pc_nonzero_hold--;
        }

        float eff_game_out, eff_pc_out_l, eff_pc_out_r, eff_split, eff_master;
        if (xfade_active && i < xfade_n) {
            // #1: Keep old & new paths paired with their frozen gains/splits throughout the 8 ms crossfade.
            float w = (float)(base_xfade_pos + i) * inv_xfade;
            float iw = 1.0f - w;
            float g_g_cur = m->eq.xf_old_game_gain + w * (m->eq.xf_new_game_gain - m->eq.xf_old_game_gain);
            float g_pl_cur = m->eq.xf_old_pc_gain_l + w * (m->eq.xf_new_pc_gain_l - m->eq.xf_old_pc_gain_l);
            float g_pr_cur = m->eq.xf_old_pc_gain_r + w * (m->eq.xf_new_pc_gain_r - m->eq.xf_old_pc_gain_r);

            float ag_l = sw_l * g_g_cur;
            float ag_r = sw_r * g_g_cur;
            float ap_l = pc_l * g_pl_cur;
            float ap_r = pc_r * g_pr_cur;
            if (ag_l < 0.0f) ag_l = -ag_l;
            if (ag_r < 0.0f) ag_r = -ag_r;
            if (ap_l < 0.0f) ap_l = -ap_l;
            if (ap_r < 0.0f) ap_r = -ap_r;
            if (ag_l > blk_sw_l) blk_sw_l = ag_l;
            if (ag_r > blk_sw_r) blk_sw_r = ag_r;
            if (ap_l > blk_pc_l) blk_pc_l = ap_l;
            if (ap_r > blk_pc_r) blk_pc_r = ap_r;

            eq_l[i] = sw_l * m->eq.xf_old_game_out + pc_l * m->eq.xf_old_pc_eq_out_l;
            eq_r[i] = sw_r * m->eq.xf_old_game_out + pc_r * m->eq.xf_old_pc_eq_out_r;
            xf_new_l[i] = sw_l * m->eq.xf_new_game_out + pc_l * m->eq.xf_new_pc_eq_out_l;
            xf_new_r[i] = sw_r * m->eq.xf_new_game_out + pc_r * m->eq.xf_new_pc_eq_out_r;

            float cur_eq_l = iw * m->eq.xf_old_pc_eq_out_l + w * m->eq.xf_new_pc_eq_out_l;
            float cur_eq_r = iw * m->eq.xf_old_pc_eq_out_r + w * m->eq.xf_new_pc_eq_out_r;
            float cur_byp_l = iw * m->eq.xf_old_pc_bypass_out_l + w * m->eq.xf_new_pc_bypass_out_l;
            float cur_byp_r = iw * m->eq.xf_old_pc_bypass_out_r + w * m->eq.xf_new_pc_bypass_out_r;
            bypass_l[i] = pc_l * cur_byp_l;
            bypass_r[i] = pc_r * cur_byp_r;

            eff_master = m->eq.xf_old_master_gain + w * (m->eq.xf_new_master_gain - m->eq.xf_old_master_gain);
            master_g[i] = eff_master;
            eff_game_out = m->eq.xf_old_game_out + w * (m->eq.xf_new_game_out - m->eq.xf_old_game_out);
            eff_pc_out_l = m->eq.xf_old_pc_out_l + w * (m->eq.xf_new_pc_out_l - m->eq.xf_old_pc_out_l);
            eff_pc_out_r = m->eq.xf_old_pc_out_r + w * (m->eq.xf_new_pc_out_r - m->eq.xf_old_pc_out_r);
            eff_split = (m->eq.xf_old_pc_split > m->eq.xf_new_pc_split) ? m->eq.xf_old_pc_split : m->eq.xf_new_pc_split;

            m->cur_game_out = eff_game_out;
            m->cur_pc_out_l = eff_pc_out_l;
            m->cur_pc_out_r = eff_pc_out_r;
            m->cur_pc_eq_out_l = cur_eq_l;
            m->cur_pc_eq_out_r = cur_eq_r;
            m->cur_pc_bypass_out_l = cur_byp_l;
            m->cur_pc_bypass_out_r = cur_byp_r;
            m->cur_master_gain = eff_master;
            m->cur_pc_eq_split = m->eq.xf_old_pc_split + w * (m->eq.xf_new_pc_split - m->eq.xf_old_pc_split);
            m->cur_game_gain = g_g_cur;
            m->cur_pc_gain_l = g_pl_cur;
            m->cur_pc_gain_r = g_pr_cur;
        } else {
            // Smooth effective per-route output gains directly (A-01 / P1-01: never multiply two independently-smoothed gains)
            float tgt_pc_eq_l = g_pc_out_l * target_pc_split;
            float tgt_pc_eq_r = g_pc_out_r * target_pc_split;
            float tgt_pc_byp_l = g_pc_out_l * (1.0f - target_pc_split);
            float tgt_pc_byp_r = g_pc_out_r * (1.0f - target_pc_split);

            m->cur_game_out = dsp_smooth_step(m->cur_game_out, g_game_out, 0.004f);
            m->cur_pc_out_l = dsp_smooth_step(m->cur_pc_out_l, g_pc_out_l, 0.004f);
            m->cur_pc_out_r = dsp_smooth_step(m->cur_pc_out_r, g_pc_out_r, 0.004f);
            m->cur_pc_eq_out_l = dsp_smooth_step(m->cur_pc_eq_out_l, tgt_pc_eq_l, 0.004f);
            m->cur_pc_eq_out_r = dsp_smooth_step(m->cur_pc_eq_out_r, tgt_pc_eq_r, 0.004f);
            m->cur_pc_bypass_out_l = dsp_smooth_step(m->cur_pc_bypass_out_l, tgt_pc_byp_l, 0.004f);
            m->cur_pc_bypass_out_r = dsp_smooth_step(m->cur_pc_bypass_out_r, tgt_pc_byp_r, 0.004f);
            m->cur_master_gain = dsp_smooth_step(m->cur_master_gain, g_master, 0.004f);
            m->cur_pc_eq_split = dsp_smooth_step(m->cur_pc_eq_split, target_pc_split, 0.004f);

            // Separate pre-master input gains strictly for input-bus metering (never used in audio gain path)
            m->cur_game_gain = dsp_smooth_step(m->cur_game_gain, g_game, 0.004f);
            m->cur_pc_gain_l = dsp_smooth_step(m->cur_pc_gain_l, g_pc_l, 0.004f);
            m->cur_pc_gain_r = dsp_smooth_step(m->cur_pc_gain_r, g_pc_r, 0.004f);

            float ag_l = sw_l * m->cur_game_gain;
            float ag_r = sw_r * m->cur_game_gain;
            float ap_l = pc_l * m->cur_pc_gain_l;
            float ap_r = pc_r * m->cur_pc_gain_r;
            if (ag_l < 0.0f) ag_l = -ag_l;
            if (ag_r < 0.0f) ag_r = -ag_r;
            if (ap_l < 0.0f) ap_l = -ap_l;
            if (ap_r < 0.0f) ap_r = -ap_r;
            if (ag_l > blk_sw_l) blk_sw_l = ag_l;
            if (ag_r > blk_sw_r) blk_sw_r = ag_r;
            if (ap_l > blk_pc_l) blk_pc_l = ap_l;
            if (ap_r > blk_pc_r) blk_pc_r = ap_r;

            float game_bus_l = sw_l * m->cur_game_out;
            float game_bus_r = sw_r * m->cur_game_out;

            eq_l[i] = game_bus_l + pc_l * m->cur_pc_eq_out_l;
            eq_r[i] = game_bus_r + pc_r * m->cur_pc_eq_out_r;
            bypass_l[i] = pc_l * m->cur_pc_bypass_out_l;
            bypass_r[i] = pc_r * m->cur_pc_bypass_out_r;
            master_g[i] = m->cur_master_gain;
            eff_game_out = m->cur_game_out;
            eff_pc_out_l = m->cur_pc_out_l;
            eff_pc_out_r = m->cur_pc_out_r;
            eff_split = (m->cur_pc_eq_out_l > 1.0e-5f || m->cur_pc_eq_out_r > 1.0e-5f) ? 1.0f : m->cur_pc_eq_split;
            eff_master = m->cur_master_gain;
        }

        // #3: Refine EQ resonance gate so EQ OFF is never attenuated, ALL->GAME_ONLY waits for split convergence,
        // PC onset does not clip attack, PC natural decay is not truncated, and closed gate never re-excites SVF.
        if (!eq_active_now) {
            m->eq.mute_gate_armed = false;
            m->eq.prev_game_muted = (g_game_out == 0.0f);
            eq_gate_mode[i] = 0u;
            any_gate_open = true;
        } else {
            bool master_muted = (g_master == 0.0f);
            bool game_muted = (g_game_out == 0.0f);
            bool pc_routed_to_eq = (eff_split > 1.0e-5f) && ((g_pc_out_l > 0.0f || g_pc_out_r > 0.0f) ||
                                                              (eff_pc_out_l > 1.0e-5f || eff_pc_out_r > 1.0e-5f));
            if (game_muted && !m->eq.prev_game_muted) {
                m->eq.mute_gate_armed = true;
            } else if (!game_muted) {
                m->eq.mute_gate_armed = false;
            }
            if (pc_nonzero && pc_routed_to_eq && !master_muted) {
                m->eq.mute_gate_armed = false;
            }
            m->eq.prev_game_muted = game_muted;

            bool want_close = master_muted ||
                              (game_muted && !pc_routed_to_eq) ||
                              (game_muted && m->eq.mute_gate_armed && m->pc_nonzero_hold == 0u);
            if (want_close) {
                eq_gate_mode[i] = 1u;
            } else {
                // Instant gate reopen ONLY when Game is already settled silent and a fresh PC onset arrives
                // into zeroed SVF states (zero attack loss, zero pop).
                bool instant_pc_open = game_muted && (eff_game_out <= 1.0e-4f) && pc_nonzero;
                eq_gate_mode[i] = instant_pc_open ? 2u : 0u;
                any_gate_open = true;
            }
        }
        (void)eff_master;
    }

    // Dual-bank crossfade TPT SVF EQ (block-processed per stage for low Core 1 ISR latency)
    if (xfade_active) {
        if (any_gate_open) {
            bool ok_old = dsp_eq_run_bank_block(&m->eq.cur_cfg, m->eq.cur_st, eq_l, eq_r, xfade_n);
            bool ok_new = dsp_eq_run_bank_block(&m->eq.next_cfg, m->eq.next_st, xf_new_l, xf_new_r, xfade_n);
            if (!ok_old || !ok_new) {
                m->eq.fault_mute = 0.0f;
                m->eq.fault_count++;
            }
            for (unsigned i = 0; i < xfade_n; i++) {
                float w = (float)(base_xfade_pos + i) * inv_xfade;
                eq_l[i] += w * (xf_new_l[i] - eq_l[i]);
                eq_r[i] += w * (xf_new_r[i] - eq_r[i]);
            }
        } else {
            zero_f32_inline(eq_l, xfade_n);
            zero_f32_inline(eq_r, xfade_n);
        }

        if (base_xfade_pos + xfade_n > DSP_EQ_XFADE_SAMPLES) {
            copy_bank_cfg_inline(&m->eq.cur_cfg, &m->eq.next_cfg);
            copy_svf_states_inline(m->eq.cur_st, m->eq.next_st);
            zero_svf_states_inline(m->eq.next_st);
            m->eq.active_gen = m->eq.next_gen;
            m->eq.xfade_pos = 0u;
            m->cur_game_out       = m->eq.xf_new_game_out;
            m->cur_pc_out_l       = m->eq.xf_new_pc_out_l;
            m->cur_pc_out_r       = m->eq.xf_new_pc_out_r;
            m->cur_pc_eq_out_l    = m->eq.xf_new_pc_eq_out_l;
            m->cur_pc_eq_out_r    = m->eq.xf_new_pc_eq_out_r;
            m->cur_pc_bypass_out_l = m->eq.xf_new_pc_bypass_out_l;
            m->cur_pc_bypass_out_r = m->eq.xf_new_pc_bypass_out_r;
            m->cur_pc_eq_split    = m->eq.xf_new_pc_split;
            m->cur_master_gain    = m->eq.xf_new_master_gain;
            m->cur_game_gain      = m->eq.xf_new_game_gain;
            m->cur_pc_gain_l      = m->eq.xf_new_pc_gain_l;
            m->cur_pc_gain_r      = m->eq.xf_new_pc_gain_r;
            if (xfade_n < frames && m->eq.cur_cfg.enabled) {
                if (any_gate_open) {
                    if (!dsp_eq_run_bank_block(&m->eq.cur_cfg, m->eq.cur_st,
                                               eq_l + xfade_n, eq_r + xfade_n, frames - xfade_n)) {
                        m->eq.fault_mute = 0.0f;
                        m->eq.fault_count++;
                    }
                } else {
                    zero_f32_inline(eq_l + xfade_n, frames - xfade_n);
                    zero_f32_inline(eq_r + xfade_n, frames - xfade_n);
                }
            }
        } else {
            m->eq.xfade_pos = (uint16_t)(base_xfade_pos + xfade_n);
        }
    } else if (m->eq.cur_cfg.enabled) {
        if (any_gate_open) {
            if (!dsp_eq_run_bank_block(&m->eq.cur_cfg, m->eq.cur_st, eq_l, eq_r, frames)) {
                m->eq.fault_mute = 0.0f;
                m->eq.fault_count++;
            }
        } else {
            // #3: Gate is fully closed -> skip SVF completely so residual smoother tail cannot re-excite states.
            zero_f32_inline(eq_l, frames);
            zero_f32_inline(eq_r, frames);
        }
    }

    float cached_denom = -1.0f;
    float cached_inv_d = 1.0f;
    for (unsigned i = 0; i < frames; i++) {
        if (!eq_active_now) {
            m->eq.out_gate = 1.0f;
        } else if (eq_gate_mode[i] == 1u) {
            if (m->eq.out_gate > 0.0f) {
                m->eq.out_gate -= (1.0f / 512.0f);
                if (m->eq.out_gate <= 0.0f) {
                    m->eq.out_gate = 0.0f;
                    zero_svf_states_inline(m->eq.cur_st);
                    zero_svf_states_inline(m->eq.next_st);
                }
            }
        } else if (eq_gate_mode[i] == 2u && m->eq.out_gate <= 0.0f) {
            m->eq.out_gate = 1.0f;
        } else if (m->eq.out_gate < 1.0f) {
            m->eq.out_gate += (1.0f / 256.0f);
            if (m->eq.out_gate > 1.0f) m->eq.out_gate = 1.0f;
        }

        if (m->eq.fault_mute < 1.0f) {
            m->eq.fault_mute += (1.0f / 512.0f);
            if (m->eq.fault_mute > 1.0f) m->eq.fault_mute = 1.0f;
        }

        float eq_scale = m->eq.out_gate * m->eq.fault_mute;
        float mix_l = eq_l[i] * eq_scale + bypass_l[i];
        float mix_r = eq_r[i] * eq_scale + bypass_r[i];
        float mg = master_g[i];
        if (tone_on) {
            mix_l += tone_sample(&m->tone_phase_l, 39370534u) * mg;
            mix_r += tone_sample(&m->tone_phase_r, 59055800u) * mg;
        }

        // #4: Spike-free pre-Master headroom meter using a peak-following master gain envelope.
        if (mg > m->meter_master_env) {
            m->meter_master_env = mg;
        } else {
            m->meter_master_env = dsp_smooth_step(m->meter_master_env, mg, 0.0008f);
        }
        float mo_l = mix_l < 0.0f ? -mix_l : mix_l;
        float mo_r = mix_r < 0.0f ? -mix_r : mix_r;
        float m_denom = (mg > m->meter_master_env) ? mg : m->meter_master_env;
        if (g_master == 0.0f && mg <= 1.0e-4f) {
            mo_l = 0.0f;
            mo_r = 0.0f;
        } else if (m_denom < 1.0f) {
            if (m_denom < 1.0e-4f) m_denom = 1.0e-4f;
            if (m_denom != cached_denom) {
                cached_denom = m_denom;
                cached_inv_d = 1.0f / m_denom;
            }
            mo_l *= cached_inv_d;
            mo_r *= cached_inv_d;
        }
        if (mo_l > blk_out_l) blk_out_l = mo_l;
        if (mo_r > blk_out_r) blk_out_r = mo_r;

        // Hard safety limiter + NaN guard for 32-bit signed I2S range
        if (!(mix_l == mix_l)) { mix_l = 0.0f; blk_clips++; }
        else if (mix_l > 0.9999999f) { mix_l = 0.9999999f; blk_clips++; }
        else if (mix_l < -1.0f) { mix_l = -1.0f; blk_clips++; }
        if (!(mix_r == mix_r)) { mix_r = 0.0f; blk_clips++; }
        else if (mix_r > 0.9999999f) { mix_r = 0.9999999f; blk_clips++; }
        else if (mix_r < -1.0f) { mix_r = -1.0f; blk_clips++; }

        float scaled_l = mix_l * out_scale;
        float scaled_r = mix_r * out_scale;
        int32_t s32_l = (scaled_l >= 2147483520.0f) ? 2147483647 :
                        (scaled_l <= -2147483648.0f) ? (-2147483647 - 1) : (int32_t)scaled_l;
        int32_t s32_r = (scaled_r >= 2147483520.0f) ? 2147483647 :
                        (scaled_r <= -2147483648.0f) ? (-2147483647 - 1) : (int32_t)scaled_r;
        out_i2s[i * 2u] = s32_l;
        out_i2s[i * 2u + 1u] = s32_r;
    }

    uint16_t p_sw_l = peak_u16_from_abs(blk_sw_l);
    uint16_t p_sw_r = peak_u16_from_abs(blk_sw_r);
    uint16_t p_pc_l = peak_u16_from_abs(blk_pc_l);
    uint16_t p_pc_r = peak_u16_from_abs(blk_pc_r);
    uint16_t p_out_l = peak_u16_from_abs(blk_out_l);
    uint16_t p_out_r = peak_u16_from_abs(blk_out_r);

    dsp_lock_irq(&irq);
    if (pc_running && m->pc_primed) {
        m->pc_phase_q16 = pc_phase & 0xffffu;
    }
    m->clip_count += blk_clips;
    if (p_sw_l > m->meters.sw_l) m->meters.sw_l = p_sw_l;
    if (p_sw_r > m->meters.sw_r) m->meters.sw_r = p_sw_r;
    if (p_pc_l > m->meters.pc_l) m->meters.pc_l = p_pc_l;
    if (p_pc_r > m->meters.pc_r) m->meters.pc_r = p_pc_r;
    if (p_out_l > m->meters.out_l) m->meters.out_l = p_out_l;
    if (p_out_r > m->meters.out_r) m->meters.out_r = p_out_r;
    dsp_unlock_irq(irq);
}
