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

// Self-contained double-precision 10^e without <math.h>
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
    if (db_x100 > 2400) db_x100 = 2400;
    return (float)pow10_d((double)db_x100 * 0.0005);
}

// High-accuracy Taylor sin(t) and cos(t) for |t| <= pi/4 without <math.h>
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

// Snap to target once within 1e-5 so smoothing never stalls at 0.99999.. or lingers in subnormals.
DSP_INLINE_CRITICAL float dsp_smooth_step(float cur, float target, float alpha) {
    float diff = target - cur;
    if (diff > -1.0e-5f && diff < 1.0e-5f) return target;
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

static bool coeff_equal(const dsp_biquad_coeff_t *a, const dsp_biquad_coeff_t *b) {
    return a->b0 == b->b0 && a->b1 == b->b1 && a->b2 == b->b2 &&
           a->a1 == b->a1 && a->a2 == b->a2;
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

// volatile stores keep GCC from turning the clear into a Flash-resident memset() (Core 1 runs during Flash erase).
DSP_INLINE_CRITICAL void zero_eq_states_inline(dsp_eq_t *eq) {
    volatile float *p = (volatile float *)eq->states;
    for (unsigned i = 0; i < DSP_EQ_BANDS * 4u; i++) {
        p[i] = 0.0f;
    }
}

void dsp_eq_reset_states(dsp_eq_t *eq) {
    zero_eq_states_inline(eq);
}

DSP_INLINE_CRITICAL void dsp_eq_apply_pending_resets(dsp_eq_t *eq) {
    if (eq->reset_pending) {
        zero_eq_states_inline(eq);
        eq->reset_pending = false;
        eq->band_reset_mask = 0;
    } else if (eq->band_reset_mask != 0u) {
        uint16_t mask = eq->band_reset_mask;
        eq->band_reset_mask = 0;
        for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
            if (mask & (uint16_t)(1u << b)) {
                volatile float *p = (volatile float *)&eq->states[b];
                p[0] = 0.0f;
                p[1] = 0.0f;
                p[2] = 0.0f;
                p[3] = 0.0f;
            }
        }
    }
}

DSP_INLINE_CRITICAL void dsp_eq_run_biquads_snap(const dsp_biquad_coeff_t coeffs[DSP_EQ_BANDS],
                                                 dsp_biquad_state_t states[DSP_EQ_BANDS],
                                                 float preamp, float *l_io, float *r_io) {
    float xl = *l_io * preamp;
    float xr = *r_io * preamp;
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        const dsp_biquad_coeff_t *c = &coeffs[b];
        dsp_biquad_state_t *st = &states[b];

        float yl = c->b0 * xl + st->z1_l;
        st->z1_l = dsp_flush_tiny(c->b1 * xl - c->a1 * yl + st->z2_l);
        st->z2_l = dsp_flush_tiny(c->b2 * xl - c->a2 * yl);
        xl = yl;

        float yr = c->b0 * xr + st->z1_r;
        st->z1_r = dsp_flush_tiny(c->b1 * xr - c->a1 * yr + st->z2_r);
        st->z2_r = dsp_flush_tiny(c->b2 * xr - c->a2 * yr);
        xr = yr;
    }
    *l_io = xl;
    *r_io = xr;
}

void dsp_eq_init_flat(dsp_eq_t *eq, bool enabled) {
    eq->enabled = enabled;
    eq->reset_pending = false;
    eq->band_reset_mask = 0;
    eq->preamp_db_x100 = 0;
    eq->preamp_linear = 1.0f;
    eq->cur_preamp = 1.0f;
    eq->cur_mix = enabled ? 1.0f : 0.0f;
    eq->last_mix = eq->cur_mix;
    dsp_eq_default_defs(eq->defs);
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        eq->coeffs[b] = (dsp_biquad_coeff_t){ 1.0f, 0.0f, 0.0f, 0.0f, 0.0f };
    }
    zero_eq_states_inline(eq);
}

void dsp_eq_set_preamp_db_x100(dsp_eq_t *eq, int32_t preamp_db_x100) {
    if (preamp_db_x100 < DSP_PREAMP_DB_MIN_X100) preamp_db_x100 = DSP_PREAMP_DB_MIN_X100;
    if (preamp_db_x100 > DSP_PREAMP_DB_MAX_X100) preamp_db_x100 = DSP_PREAMP_DB_MAX_X100;
    float lin = dsp_db_x100_to_linear(preamp_db_x100);
    if (lin < DSP_EQ_PREAMP_MIN_LINEAR) lin = DSP_EQ_PREAMP_MIN_LINEAR;
    if (lin > DSP_EQ_PREAMP_MAX_LINEAR) lin = DSP_EQ_PREAMP_MAX_LINEAR;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    eq->preamp_db_x100 = (int16_t)preamp_db_x100;
    eq->preamp_linear = lin;
    dsp_unlock_irq(irq);
}

// Large jumps (enable flip, type change, Fc ratio > 1.5) would otherwise release stale z1/z2 as a click.
static bool band_needs_state_reset(const dsp_eq_band_def_t *o, const dsp_eq_band_def_t *n) {
    if (!o->enabled && !n->enabled) return false;
    if (o->enabled != n->enabled || o->type != n->type) return true;
    return n->fc_hz > o->fc_hz * 1.5f || o->fc_hz > n->fc_hz * 1.5f;
}

bool dsp_eq_set_band_def(dsp_eq_t *eq, unsigned band, const dsp_eq_band_def_t *def) {
    if (band >= DSP_EQ_BANDS || !def) return false;
    dsp_eq_band_def_t clean = *def;
    dsp_biquad_coeff_t coeff;
    if (!dsp_eq_band_def_sanitize(&clean)) return false;
    if (!dsp_compute_rbj_biquad(&clean, &coeff)) return false;

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (band_needs_state_reset(&eq->defs[band], &clean)) {
        eq->band_reset_mask |= (uint16_t)(1u << band);
    }
    eq->defs[band] = clean;
    if (!coeff_equal(&eq->coeffs[band], &coeff)) {
        eq->coeffs[band] = coeff;
    }
    dsp_unlock_irq(irq);
    return true;
}

void dsp_eq_commit_defs(dsp_eq_t *eq, int32_t preamp_db_x100, const dsp_eq_band_def_t defs[DSP_EQ_BANDS]) {
    if (preamp_db_x100 < DSP_PREAMP_DB_MIN_X100) preamp_db_x100 = DSP_PREAMP_DB_MIN_X100;
    if (preamp_db_x100 > DSP_PREAMP_DB_MAX_X100) preamp_db_x100 = DSP_PREAMP_DB_MAX_X100;
    float lin = dsp_db_x100_to_linear(preamp_db_x100);
    if (lin < DSP_EQ_PREAMP_MIN_LINEAR) lin = DSP_EQ_PREAMP_MIN_LINEAR;
    if (lin > DSP_EQ_PREAMP_MAX_LINEAR) lin = DSP_EQ_PREAMP_MAX_LINEAR;

    dsp_eq_band_def_t clean_defs[DSP_EQ_BANDS];
    dsp_biquad_coeff_t coeffs[DSP_EQ_BANDS];
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        clean_defs[b] = defs[b];
        if (!dsp_eq_band_def_sanitize(&clean_defs[b]) ||
            !dsp_compute_rbj_biquad(&clean_defs[b], &coeffs[b])) {
            clean_defs[b] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 0u, 0u, 1000.0f, 0.0f, 1.41f };
            coeffs[b] = (dsp_biquad_coeff_t){ 1.0f, 0.0f, 0.0f, 0.0f, 0.0f };
        }
    }

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    eq->preamp_db_x100 = (int16_t)preamp_db_x100;
    eq->preamp_linear = lin;
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        if (band_needs_state_reset(&eq->defs[b], &clean_defs[b])) {
            eq->band_reset_mask |= (uint16_t)(1u << b);
        }
        eq->defs[b] = clean_defs[b];
        if (!coeff_equal(&eq->coeffs[b], &coeffs[b])) {
            eq->coeffs[b] = coeffs[b];
        }
    }
    dsp_unlock_irq(irq);
}

void dsp_eq_process_stereo(dsp_eq_t *eq, float *l_io, float *r_io) {
    dsp_eq_apply_pending_resets(eq);
    if (!eq->enabled) return;
    dsp_eq_run_biquads_snap(eq->coeffs, eq->states, eq->preamp_linear, l_io, r_io);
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
    m->cur_pc_eq_split = 1.0f;
}

void dsp_mixer_recompute_gains(dsp_mixer_t *m) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    recompute_gains_unlocked(m);
    dsp_unlock_irq(irq);
}

void dsp_mixer_set_params(dsp_mixer_t *m, const dsp_params_t *p) {
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    bool turning_on = (!m->params.eq_enabled && p->eq_enabled);
    m->params = *p;
    m->eq.enabled = p->eq_enabled;
    if (turning_on && m->eq.last_mix <= 1.0e-4f) m->eq.reset_pending = true;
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
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    if (m->eq.enabled != enabled) {
        bool turning_on = (!m->eq.enabled && enabled);
        m->eq.enabled = enabled;
        m->params.eq_enabled = enabled;
        if (turning_on && m->eq.last_mix <= 1.0e-4f) m->eq.reset_pending = true;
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

static void dsp_pc_flush_unlocked(dsp_mixer_t *m) {
    m->pc_read = m->pc_write;
    m->pc_primed = false;
    m->pc_phase_q16 = 0;
    m->pc_step_q16 = 65536u;
    m->pc_err_lp = 0.0f;
    m->pc_low = DSP_RING_CAPACITY;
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

static void dsp_chat_flush_unlocked(dsp_chat_tx_t *c) {
    c->read = c->write;
    c->primed = false;
    c->prime_ticks = 0;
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
    dsp_biquad_coeff_t local_coeffs[DSP_EQ_BANDS];
    unsigned sw_real = 0;
    unsigned sw_fade_start = 0;
    unsigned pc_pop = 0;
    bool pc_running = false;
    bool tone_on = false;
    bool eq_target_on = false;
    uint8_t eq_target_mode = DSP_EQ_TARGET_ALL;
    uint32_t pc_phase_start = 0;
    uint32_t pc_step = 65536u;
    float g_game, g_pc_l, g_pc_r, g_master, g_preamp;

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    m->i2s_blocks++;
    g_game = m->target_game_gain;
    g_pc_l = m->target_pc_gain_l;
    g_pc_r = m->target_pc_gain_r;
    g_master = m->target_master_gain;
    g_preamp = m->eq.preamp_linear;
    eq_target_on = m->eq.enabled;
    eq_target_mode = m->params.eq_target;
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        local_coeffs[b].b0 = m->eq.coeffs[b].b0;
        local_coeffs[b].b1 = m->eq.coeffs[b].b1;
        local_coeffs[b].b2 = m->eq.coeffs[b].b2;
        local_coeffs[b].a1 = m->eq.coeffs[b].a1;
        local_coeffs[b].a2 = m->eq.coeffs[b].a2;
    }
    dsp_eq_apply_pending_resets(&m->eq);
    tone_on = m->test_tone_enabled;
    bool reset_tone = m->tone_reset_pending;
    m->tone_reset_pending = false;

    uint32_t sw_avail = m->sw_write - m->sw_read;
    if (!m->sw_primed) {
        if (m->sw_active && sw_avail > 0 && (sw_avail >= DSP_SW_PRIME || m->sw_ended)) {
            m->sw_primed = true;
            m->sw_fade_in = 0;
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
            m->sw_fade_in = 0;
        } else {
            m->sw_fade_in += take;
            if (m->sw_fade_in > DSP_SW_PRIME) m->sw_fade_in = DSP_SW_PRIME;
        }
    }

    uint32_t pc_avail = m->pc_write - m->pc_read;
    if (!m->pc_primed && m->pc_active && pc_avail >= DSP_PC_PRIME) {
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
        m->pc_phase_q16 = 0;
        m->pc_primed = true;
        pc_avail = m->pc_write - m->pc_read;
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
            uint32_t r = m->pc_read;
            for (unsigned i = 0; i < needed; i++) {
                uint32_t idx = (r + i) & DSP_RING_MASK;
                pc_tmp[i][0] = m->pc_ring[idx][0];
                pc_tmp[i][1] = m->pc_ring[idx][1];
            }
            m->pc_read = r + needed;
            uint32_t left = m->pc_write - m->pc_read;
            if (left < m->pc_low) m->pc_low = left;
        } else {
            if (m->pc_active && pc_avail > 0) m->pc_underflows++;
            m->pc_read = m->pc_write;
            m->pc_primed = false;
            m->pc_phase_q16 = 0;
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

        // Resample PC audio with 4-point Catmull-Rom Hermite interpolation
        float pc_l = 0.0f, pc_r = 0.0f;
        if (pc_running) {
            float mu = (float)(pc_phase & 0xffffu) * (1.0f / 65536.0f);
            for (unsigned ch = 0; ch < 2u; ch++) {
                float y0 = (float)m->pc_hist[0][ch] * inv_s16;
                float y1 = (float)m->pc_hist[1][ch] * inv_s16;
                float y2 = (float)m->pc_hist[2][ch] * inv_s16;
                float y3 = (float)m->pc_hist[3][ch] * inv_s16;
                float c0 = y1;
                float c1 = 0.5f * (y2 - y0);
                float c2 = y0 - 2.5f * y1 + 2.0f * y2 - 0.5f * y3;
                float c3 = 0.5f * (y3 - y0) + 1.5f * (y1 - y2);
                float v = ((c3 * mu + c2) * mu + c1) * mu + c0;
                if (ch == 0u) pc_l = v; else pc_r = v;
            }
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
        }

        // Smooth gains and EQ routing per sample
        m->cur_game_gain = dsp_smooth_step(m->cur_game_gain, g_game, 0.004f);
        m->cur_pc_gain_l = dsp_smooth_step(m->cur_pc_gain_l, g_pc_l, 0.004f);
        m->cur_pc_gain_r = dsp_smooth_step(m->cur_pc_gain_r, g_pc_r, 0.004f);
        m->cur_master_gain = dsp_smooth_step(m->cur_master_gain, g_master, 0.004f);
        m->cur_pc_eq_split = dsp_smooth_step(m->cur_pc_eq_split, target_pc_split, 0.005f);

        float game_bus_l = sw_l * m->cur_game_gain;
        float game_bus_r = sw_r * m->cur_game_gain;
        float pc_bus_l = pc_l * m->cur_pc_gain_l;
        float pc_bus_r = pc_r * m->cur_pc_gain_r;

        float ag_l = game_bus_l < 0.0f ? -game_bus_l : game_bus_l;
        float ag_r = game_bus_r < 0.0f ? -game_bus_r : game_bus_r;
        float ap_l = pc_bus_l < 0.0f ? -pc_bus_l : pc_bus_l;
        float ap_r = pc_bus_r < 0.0f ? -pc_bus_r : pc_bus_r;
        if (ag_l > blk_sw_l) blk_sw_l = ag_l;
        if (ag_r > blk_sw_r) blk_sw_r = ag_r;
        if (ap_l > blk_pc_l) blk_pc_l = ap_l;
        if (ap_r > blk_pc_r) blk_pc_r = ap_r;

        float split = m->cur_pc_eq_split;
        float eq_in_l = game_bus_l + pc_bus_l * split;
        float eq_in_r = game_bus_r + pc_bus_r * split;
        float bypass_l = pc_bus_l * (1.0f - split);
        float bypass_r = pc_bus_r * (1.0f - split);

        float target_mix = eq_target_on ? 1.0f : 0.0f;
        m->eq.cur_preamp = dsp_smooth_step(m->eq.cur_preamp, g_preamp, 0.010f);
        m->eq.cur_mix = dsp_smooth_step(m->eq.cur_mix, target_mix, 0.010f);
        if (eq_target_on || m->eq.cur_mix > 1.0e-4f) {
            float wet_l = eq_in_l;
            float wet_r = eq_in_r;
            dsp_eq_run_biquads_snap(local_coeffs, m->eq.states, m->eq.cur_preamp, &wet_l, &wet_r);
            float mix_w = m->eq.cur_mix;
            if (eq_target_on && mix_w > 0.9999f) {
                m->eq.cur_mix = 1.0f;
                eq_in_l = wet_l;
                eq_in_r = wet_r;
            } else {
                eq_in_l += mix_w * (wet_l - eq_in_l);
                eq_in_r += mix_w * (wet_r - eq_in_r);
            }
        } else if (m->eq.cur_mix != 0.0f) {
            m->eq.cur_mix = 0.0f;
            zero_eq_states_inline(&m->eq);
        }

        float mix_l = eq_in_l + bypass_l;
        float mix_r = eq_in_r + bypass_r;
        if (tone_on) {
            mix_l += tone_sample(&m->tone_phase_l, 39370534u);
            mix_r += tone_sample(&m->tone_phase_r, 59055800u);
        }

        // Pre-attenuation bus meter (reflects 0 dBFS clip headroom; drops to 0 when Master muted)
        float meter_scale = (m->cur_master_gain <= 1.0e-5f) ? 0.0f :
                            (m->cur_master_gain > 1.0f) ? m->cur_master_gain : 1.0f;
        float mo_l = mix_l * meter_scale;
        float mo_r = mix_r * meter_scale;
        if (mo_l < 0.0f) mo_l = -mo_l;
        if (mo_r < 0.0f) mo_r = -mo_r;
        if (mo_l > blk_out_l) blk_out_l = mo_l;
        if (mo_r > blk_out_r) blk_out_r = mo_r;

        mix_l *= m->cur_master_gain;
        mix_r *= m->cur_master_gain;

        // Hard safety limiter for 32-bit signed I2S range
        if (mix_l > 0.9999999f) { mix_l = 0.9999999f; blk_clips++; }
        else if (mix_l < -1.0f) { mix_l = -1.0f; blk_clips++; }
        if (mix_r > 0.9999999f) { mix_r = 0.9999999f; blk_clips++; }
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
    m->eq.last_mix = m->eq.cur_mix;
    if (p_sw_l > m->meters.sw_l) m->meters.sw_l = p_sw_l;
    if (p_sw_r > m->meters.sw_r) m->meters.sw_r = p_sw_r;
    if (p_pc_l > m->meters.pc_l) m->meters.pc_l = p_pc_l;
    if (p_pc_r > m->meters.pc_r) m->meters.pc_r = p_pc_r;
    if (p_out_l > m->meters.out_l) m->meters.out_l = p_out_l;
    if (p_out_r > m->meters.out_r) m->meters.out_r = p_out_r;
    dsp_unlock_irq(irq);
}
