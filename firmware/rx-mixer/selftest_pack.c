// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include "selftest_pack.h"
#include <string.h>

#ifdef SELFTEST_STANDALONE
void dsp_lock_irq(uint32_t *state_out) { *state_out = 0; }
void dsp_unlock_irq(uint32_t state) { (void)state; }
#endif

static void u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static void u64_le(uint8_t *p, uint64_t v) {
    u32_le(p, (uint32_t)v);
    u32_le(p + 4, (uint32_t)(v >> 32));
}

static void u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static float abs_f(float x) { return x < 0.0f ? -x : x; }

static unsigned build_v2_packet(uint8_t *out, uint8_t type, uint16_t flags,
                                uint64_t session, uint32_t seq, uint64_t index,
                                uint16_t size, uint16_t frames, const uint8_t *payload) {
    memset(out, 0, 52u + size);
    memcpy(out, "S2AUD002", 8);
    out[8] = 2u;
    out[9] = type;
    u16_le(out + 10, flags);
    u64_le(out + 12, session);
    u32_le(out + 20, seq);
    u64_le(out + 24, index);
    u16_le(out + 36, size);
    u16_le(out + 38, frames);
    if (size && payload) memcpy(out + 48, payload, size);
    u32_le(out + 48 + size, dsp_crc32(out, 48u + size));
    return 52u + size;
}

typedef struct {
    rx_usb_audio_t *mic;
    dsp_mixer_t *mixer;
    unsigned callbacks;
    uint32_t last_status_state_ver;
} route_ctx_t;

typedef struct {
    rx_parser_t parser;
    uint8_t wire[256];
    uint8_t pcm[192];
    uint8_t usb_out[196];
    uint8_t mono_out[100];
    int32_t i2s[DSP_I2S_BLOCK_FRAMES * 2];
} selftest_scratch_t;

// Static scratch avoids >1.4 KB of stack usage during boot selftest on RP2350.
static selftest_scratch_t g_selftest_scratch;

static void route_cb(const rx_packet_t *p, void *ctx) {
    route_ctx_t *r = (route_ctx_t *)ctx;
    r->callbacks++;
    if (p->type == 2u && p->size == 64u) {
        r->last_status_state_ver = (uint32_t)p->pcm[16] |
                                   ((uint32_t)p->pcm[17] << 8) |
                                   ((uint32_t)p->pcm[18] << 16) |
                                   ((uint32_t)p->pcm[19] << 24);
    }
    rx_route_packet(r->mic, r->mixer, p);
}

#define CHECK(cond) do { if (!(cond)) return (uint32_t)__LINE__; } while (0)

uint32_t pack_selftest_run(dsp_mixer_t *m, rx_usb_audio_t *mic) {
    // 1. Standard IEEE CRC32 check ("123456789" == 0xCBF43926)
    const uint8_t vec[] = "123456789";
    CHECK(dsp_crc32(vec, 9u) == 0xcbf43926u);

    // 2. dB -> linear checks
    CHECK(dsp_db_x100_to_linear(-12000) == 0.0f);
    float g_m80 = dsp_db_x100_to_linear(-8000);
    CHECK(g_m80 > 0.000099f && g_m80 < 0.000101f);
    float g_p24 = dsp_db_x100_to_linear(2400);
    CHECK(g_p24 > 15.84f && g_p24 < 15.86f);
    CHECK(dsp_db_x100_to_linear(0) == 1.0f);
    float g_m20 = dsp_db_x100_to_linear(-2000);
    CHECK(g_m20 > 0.0999f && g_m20 < 0.1001f);

    // 3. Onboard freestanding RBJ Biquad accuracy check (LSC 100Hz -12dB Q=0.70710678, PK 1kHz +3dB Q=1.4142, HSC 10kHz -3dB Q=0.7071)
    dsp_biquad_coeff_t c_lsc, c_pk, c_hsc;
    const dsp_eq_band_def_t def_lsc = { DSP_EQ_FILT_LSC, 1u, 0u, 100.0f, -12.0f, 0.70710678f };
    const dsp_eq_band_def_t def_pk  = { DSP_EQ_FILT_PK,  1u, 0u, 1000.0f, 3.0f,  1.41421356f };
    const dsp_eq_band_def_t def_hsc = { DSP_EQ_FILT_HSC, 1u, 0u, 10000.0f, -3.0f, 0.70710678f };
    CHECK(dsp_compute_rbj_biquad(&def_lsc, &c_lsc));
    CHECK(dsp_compute_rbj_biquad(&def_pk, &c_pk));
    CHECK(dsp_compute_rbj_biquad(&def_hsc, &c_hsc));
    // Exact RBJ reference for LSC 100Hz -12dB Q=0.70710678 @ 48kHz
    CHECK(abs_f(c_lsc.b0 - 0.99349973f) < 2.0e-5f);
    CHECK(abs_f(c_lsc.b1 - (-1.97397926f)) < 2.0e-5f);
    CHECK(abs_f(c_lsc.b2 - 0.98056424f) < 2.0e-5f);
    CHECK(abs_f(c_lsc.a1 - (-1.97385289f)) < 2.0e-5f);
    CHECK(abs_f(c_lsc.a2 - 0.97419037f) < 2.0e-5f);

    // 4. Default off/flat/safe -45dB verification + explicit biquad attenuation test
    dsp_mixer_init(m);
    dsp_eq_t *eq = &m->eq;
    CHECK(!m->params.eq_enabled && !eq->enabled);
    CHECK(m->params.master_db_x100 == DSP_MASTER_DB_DEFAULT_X100);
    CHECK(m->params.eq_target == DSP_EQ_TARGET_ALL);
    CHECK(eq->preamp_linear == 1.0f);

    dsp_mixer_set_eq_enabled(m, true);
    float ul = 0.25f, ur = -0.375f;
    dsp_eq_process_stereo(eq, &ul, &ur);
    CHECK(ul == 0.25f && ur == -0.375f);

    dsp_eq_set_preamp_db_x100(eq, -602);
    CHECK(dsp_eq_set_band_def(eq, 0u, &def_lsc));

    float peak_eq_low = 0.0f;
    for (unsigned n = 0; n < 960u; n++) {
        unsigned ph = n % 480u;
        float x = (ph < 120u) ? ((float)ph / 240.0f) :
                  (ph < 360u) ? (0.5f - (float)(ph - 120u) / 240.0f) :
                                (-0.5f + (float)(ph - 360u) / 240.0f);
        float l = x, r = -x;
        dsp_eq_process_stereo(eq, &l, &r);
        if (n >= 480u) {
            float al = abs_f(l);
            if (al > peak_eq_low) peak_eq_low = al;
        }
    }
    CHECK(peak_eq_low > 0.02f && peak_eq_low < 0.22f);

    // 5. Dual-consumer UART routing + OBS independent from I2S + Peak Meters
    dsp_mixer_init(m);
    dsp_params_t p = m->params;
    p.master_db_x100 = 0;
    dsp_mixer_set_params(m, &p);
    dsp_sw_set_active(m, true);

    rx_usb_init(mic);
    rx_usb_set_active(mic, false);

    memset(&g_selftest_scratch, 0, sizeof(g_selftest_scratch));
    rx_parser_t *parser = &g_selftest_scratch.parser;
    uint8_t *wire = g_selftest_scratch.wire;
    uint8_t *pcm = g_selftest_scratch.pcm;
    uint8_t *usb_out = g_selftest_scratch.usb_out;
    uint8_t *mono_out = g_selftest_scratch.mono_out;
    int32_t *i2s = g_selftest_scratch.i2s;

    rx_parser_reset(parser);
    route_ctx_t ctx = { .mic = mic, .mixer = m, .callbacks = 0 };

    for (unsigned pkt = 0; pkt < 4u; pkt++) {
        for (unsigned i = 0; i < 48u; i++) {
            int16_t s = (int16_t)(4096 + (int)(pkt * 48u + i));
            u16_le(pcm + i * 4u, (uint16_t)s);
            u16_le(pcm + i * 4u + 2u, (uint16_t)(-s));
        }
        unsigned nbytes = build_v2_packet(wire, 1u, 1u, 100ull, pkt, (uint64_t)pkt * 48ull, 192u, 48u, pcm);
        rx_feed(parser, wire, nbytes, route_cb, &ctx);
    }
    CHECK(ctx.callbacks == 4u);
    CHECK(rx_usb_level(mic) == 0u);
    CHECK(dsp_sw_level(m) == 192u);

    for (unsigned blk = 0; blk < 6u; blk++) {
        dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    }
    CHECK(dsp_sw_level(m) == 0u);
    CHECK(i2s[62] > 0 && i2s[63] < 0);

    dsp_meters_t mtr;
    dsp_mixer_read_and_clear_meters(m, &mtr);
    CHECK(mtr.sw_l > 4000u && mtr.sw_r > 4000u && mtr.out_l > 4000u);
    dsp_meters_t mtr_cleared;
    dsp_mixer_read_and_clear_meters(m, &mtr_cleared);
    CHECK(mtr_cleared.sw_l == 0u && mtr_cleared.out_l == 0u);

    // OBS raw capture verification (must stay bit-exact pre-EQ)
    rx_usb_set_active(mic, true);
    for (unsigned pkt = 4u; pkt < 10u; pkt++) {
        for (unsigned i = 0; i < 48u; i++) {
            int16_t s = (int16_t)(500 + (int)(pkt * 48u + i));
            u16_le(pcm + i * 4u, (uint16_t)s);
            u16_le(pcm + i * 4u + 2u, (uint16_t)(s * 2));
        }
        unsigned nbytes = build_v2_packet(wire, 1u, 1u, 100ull, pkt, (uint64_t)pkt * 48ull, 192u, 48u, pcm);
        rx_feed(parser, wire, nbytes, route_cb, &ctx);
    }
    unsigned real_f = 0;
    unsigned usb_n = rx_usb_packet(mic, usb_out, &real_f);
    CHECK(usb_n == 49u && real_f == 49u);
    CHECK((int16_t)(usb_out[0] | ((uint16_t)usb_out[1] << 8)) == 692);

    // 6. EQ Target Switch: ALL vs GAME_ONLY (PC bypasses EQ when GAME_ONLY)
    dsp_mixer_init(m);
    p = m->params;
    p.master_db_x100 = 0;
    p.eq_enabled = true;
    p.eq_target = DSP_EQ_TARGET_ALL;
    dsp_mixer_set_params(m, &p);
    dsp_eq_set_preamp_db_x100(&m->eq, -1204); // ~0.25x preamp so effect on DC/constant is unmistakable
    m->cur_master_gain = m->target_master_gain;
    m->eq.cur_preamp = m->eq.preamp_linear;
    m->eq.cur_mix = 1.0f;
    m->cur_pc_eq_split = 1.0f;
    dsp_pc_set_active(m, true);
    for (unsigned pkt = 0; pkt < 8u; pkt++) {
        for (unsigned i = 0; i < 48u; i++) {
            u16_le(pcm + i * 4u, 4096u);
            u16_le(pcm + i * 4u + 2u, (uint16_t)(-4096));
        }
        dsp_pc_push_s16le(m, pcm, 48u);
    }
    for (unsigned blk = 0; blk < 6u; blk++) {
        dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    }
    int32_t pc_with_eq = i2s[62];
    CHECK(pc_with_eq > 60000000 && pc_with_eq < 75000000); // 4096/32768 * 0.25 * 2^31 ~= 67.1M

    // Flip to GAME_ONLY -> PC must bypass the -12 dB EQ preamp and return to ~268.4M!
    p.eq_target = DSP_EQ_TARGET_GAME_ONLY;
    dsp_mixer_set_params(m, &p);
    m->cur_pc_eq_split = 0.0f;
    for (unsigned pkt = 0; pkt < 4u; pkt++) {
        dsp_pc_push_s16le(m, pcm, 48u);
    }
    for (unsigned blk = 0; blk < 4u; blk++) {
        dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    }
    int32_t pc_bypass_eq = i2s[62];
    CHECK(pc_bypass_eq > 250000000 && pc_bypass_eq < 280000000);

    // 7. GameChat Mic Send (Biwamasu Mic to Switch2): idle suppression + active mono packetizer
    dsp_chat_set_usb_active(m, true);
    dsp_chat_set_uart_stream_active(m, false); // Switch2 not in GameChat yet -> meter works, ring stays 0!
    for (unsigned i = 0; i < 48u; i++) {
        u16_le(pcm + i * 4u, 8192u);
        u16_le(pcm + i * 4u + 2u, 4096u); // Mono average = 6144
    }
    dsp_chat_push_s16le(m, pcm, 48u);
    CHECK(dsp_chat_level(m) == 0u);
    dsp_mixer_read_and_clear_meters(m, &mtr);
    CHECK(mtr.chat_in >= 6140u && mtr.chat_in <= 6148u);

    dsp_chat_set_uart_stream_active(m, true);
    for (unsigned k = 0; k < 3u; k++) dsp_chat_push_s16le(m, pcm, 48u);
    CHECK(dsp_chat_level(m) == 144u);
    unsigned mono_bytes = dsp_chat_pop_mono_packet(m, mono_out);
    CHECK(mono_bytes == 98u); // 49 adaptive samples
    int16_t mono_s0 = (int16_t)((uint16_t)mono_out[0] | ((uint16_t)mono_out[1] << 8));
    CHECK(mono_s0 == 6144);

    uint8_t s2mic_pkt[128];
    unsigned hb_sz = dsp_s2mic_encode(s2mic_pkt, 2u, 0u, 7u, NULL, 0u);
    CHECK(hb_sz == 20u && memcmp(s2mic_pkt, "S2MIC001", 8) == 0);

    // 8. Gain/Fc/Q extremes (+24 / -30 dB shelves reach |b1| ~ 31.7) must still produce valid, stable biquads,
    //    including the fc > 18 kHz branch of sin_cos_w0().
    {
        static const float fcs[] = { 10.0f, 20000.0f, 23500.0f };
        static const float qs[] = { 0.1f, 20.0f };
        static const float gains[] = { 24.0f, -30.0f };
        for (unsigned t = 0; t <= DSP_EQ_FILT_HSC; t++) {
            for (unsigned fi = 0; fi < 3u; fi++) {
                for (unsigned qi = 0; qi < 2u; qi++) {
                    for (unsigned gi = 0; gi < 2u; gi++) {
                        dsp_eq_band_def_t d = { (uint8_t)t, 1u, 0u, fcs[fi], gains[gi], qs[qi] };
                        dsp_biquad_coeff_t c;
                        CHECK(dsp_compute_rbj_biquad(&d, &c));
                        CHECK(dsp_biquad_stable(&c));
                    }
                }
            }
        }
        const dsp_eq_band_def_t hsc24 = { DSP_EQ_FILT_HSC, 1u, 0u, 1000.0f, 24.0f, 0.71f };
        dsp_biquad_coeff_t c24;
        CHECK(dsp_compute_rbj_biquad(&hsc24, &c24));
        CHECK(c24.b1 < -20.0f);
    }

    // 9. Per-band state reset on enable flip / type change / large Fc jump (no stale z1/z2 click).
    dsp_mixer_init(m);
    eq = &m->eq;
    {
        dsp_eq_band_def_t d3 = { DSP_EQ_FILT_PK, 1u, 0u, 1000.0f, 6.0f, 1.41f }; // default band 3 is PK 250 Hz
        CHECK(dsp_eq_set_band_def(eq, 3u, &d3));
        CHECK((eq->band_reset_mask & (1u << 3)) != 0u);
        eq->states[3].z1_l = 0.5f;
        eq->states[3].z2_r = -0.25f;
        float rl = 0.0f, rr = 0.0f;
        dsp_eq_process_stereo(eq, &rl, &rr);
        CHECK(eq->band_reset_mask == 0u && eq->states[3].z1_l == 0.0f && eq->states[3].z2_r == 0.0f);
        dsp_eq_band_def_t d3b = d3;
        d3b.fc_hz = 1100.0f; // small move: keep state
        CHECK(dsp_eq_set_band_def(eq, 3u, &d3b));
        CHECK((eq->band_reset_mask & (1u << 3)) == 0u);
        d3b.enabled = 0u;
        CHECK(dsp_eq_set_band_def(eq, 3u, &d3b));
        CHECK((eq->band_reset_mask & (1u << 3)) != 0u);
    }

    // 10. Gain smoothing must land exactly on its target (no 0.99999 stall / subnormal tail).
    dsp_mixer_init(m);
    p = m->params;
    p.eq_target = DSP_EQ_TARGET_GAME_ONLY;
    dsp_mixer_set_params(m, &p);
    for (unsigned blk = 0; blk < 300u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK(m->cur_pc_eq_split == 0.0f);
    p.eq_target = DSP_EQ_TARGET_ALL;
    dsp_mixer_set_params(m, &p);
    for (unsigned blk = 0; blk < 300u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK(m->cur_pc_eq_split == 1.0f);

    // 11. Chat mic packetizer never emits a fragment: a short ring is an underflow + re-prime, and a ring drained
    //     by normal 47..49 takes is counted as an underflow on the next poll.
    dsp_mixer_init(m);
    dsp_chat_set_usb_active(m, true);
    dsp_chat_set_uart_stream_active(m, true);
    for (unsigned k = 0; k < 3u; k++) dsp_chat_push_s16le(m, pcm, 48u);
    CHECK(dsp_chat_pop_mono_packet(m, mono_out) == 98u);  // 144 -> 49 samples
    CHECK(dsp_chat_pop_mono_packet(m, mono_out) == 96u);  // 95 -> 48 samples
    CHECK(dsp_chat_pop_mono_packet(m, mono_out) == 94u);  // 47 -> 47 samples, ring now empty
    CHECK(m->chat.underflows == 0u);
    CHECK(dsp_chat_pop_mono_packet(m, mono_out) == 0u);
    CHECK(m->chat.underflows == 1u && !m->chat.primed);
    for (unsigned k = 0; k < 3u; k++) dsp_chat_push_s16le(m, pcm, 48u);
    CHECK(dsp_chat_pop_mono_packet(m, mono_out) == 98u);
    m->chat.read += 60u; // leave 35 samples: must not be sent as a fragment
    CHECK(dsp_chat_pop_mono_packet(m, mono_out) == 0u);
    CHECK(m->chat.underflows == 2u);

    // 12. OBS capture ring: underflow is counted both for a partial take and for an empty ring after normal takes.
    rx_usb_init(mic);
    rx_usb_set_active(mic, true);
    mic->primed = true;
    mic->write = 94u;
    CHECK(rx_usb_take(mic, usb_out) == 47u);
    CHECK(rx_usb_take(mic, usb_out) == 47u);
    CHECK(mic->underflow == 0u);
    CHECK(rx_usb_take(mic, usb_out) == 0u);
    CHECK(mic->underflow == 1u);

    // Clean re-init so caller boots into untouched defaults (EQ off, -45 dB)
    dsp_mixer_init(m);
    rx_usb_init(mic);
    return 0;
}

#ifdef SELFTEST_STANDALONE
static dsp_mixer_t standalone_mixer;
static rx_usb_audio_t standalone_mic;

uint32_t pack_selftest(void) {
    return pack_selftest_run(&standalone_mixer, &standalone_mic);
}
#endif
