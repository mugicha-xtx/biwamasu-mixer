# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Verify Peace float32 biquad math, compile rx-mixer DSP C tests, and run ARM emulation."""
import ctypes
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile


def ascii_path(p: pathlib.Path) -> pathlib.Path:
    # abspath (not resolve): resolve() on Windows expands a subst drive back to the non-ASCII real path.
    s = os.path.abspath(str(p))
    if os.name == 'nt' and not s.isascii():
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(s, buf, 1024):
            return pathlib.Path(buf.value)
    return pathlib.Path(s)


root = ascii_path(pathlib.Path(os.environ.get('BRIDGE_TEST_ROOT', str(pathlib.Path(__file__).resolve().parents[1]))))
deps = pathlib.Path(os.environ.get('BRIDGE_DEPS_DIR', str(root / '.deps')))
if not (deps / 'bin/arm-none-eabi-gcc.exe').exists():
    deps = root.parent / '.deps'
deps = ascii_path(deps)


def find_gcc() -> str:
    local = deps / 'bin/arm-none-eabi-gcc.exe'
    if local.exists():
        return str(local)
    found = shutil.which('arm-none-eabi-gcc')
    if found:
        return found
    raise RuntimeError('arm-none-eabi-gcc not found. Run .\\scripts\\Setup-Toolchain.ps1 or add it to PATH.')

with tempfile.TemporaryDirectory(prefix='biwamasu-rx-dsp-') as tmp_dir:
    out = pathlib.Path(tmp_dir)
    mem_c = out / 'memory_and_flash_mock.c'
    elf_m33 = out / 'test_m33.elf'
    mem_c.write_text('''
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include "flash_cfg.h"
#include "hid_queue.h"
#include "rx_usb.h"
#include "selftest_pack.h"

void *memcpy(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;while(n--)*a++=*b++;return d;}
void *memset(void *d,int c,size_t n){unsigned char *a=d;while(n--)*a++=c;return d;}
void *memmove(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;if(a<b){for(size_t i=0;i<n;i++)a[i]=b[i];}else{while(n){--n;a[n]=b[n];}}return d;}
int memcmp(const void *a,const void *b,size_t n){const unsigned char *x=a,*y=b;while(n--){if(*x!=*y)return *x-*y;++x;++y;}return 0;}
size_t strlen(const char *s){size_t n=0;while(s[n])n++;return n;}
void dsp_lock_irq(uint32_t *state_out){*state_out=0;}
void dsp_unlock_irq(uint32_t state){(void)state;}

uint8_t mock_xip_sectors[2][4096];
bool mock_corrupt_write = false;
uint32_t mock_erase_count = 0;

uint32_t save_and_disable_interrupts(void){return 0;}
void restore_interrupts(uint32_t s){(void)s;}

static uint8_t *sector_ptr(uint32_t off) {
    if (off == (0x400000u - 3u * 4096u)) return mock_xip_sectors[0];
    if (off == (0x400000u - 2u * 4096u)) return mock_xip_sectors[1];
    return NULL;
}
void flash_range_erase(uint32_t off, size_t count) {
    uint8_t *p = sector_ptr(off);
    if (p && count == 4096u) { memset(p, 0xff, 4096u); mock_erase_count++; }
}
void flash_range_program(uint32_t off, const uint8_t *data, size_t count) {
    uint32_t base = off & ~0xfffu;
    uint32_t sub = off & 0xfffu;
    uint8_t *p = sector_ptr(base);
    if (p && sub + count <= 4096u) {
        memcpy(p + sub, data, count);
        if (mock_corrupt_write) p[sub] ^= 0x55u;
    }
}

static void u16_le(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void u32_le(uint8_t *p, uint32_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24); }
static void u64_le(uint8_t *p, uint64_t v) { u32_le(p, (uint32_t)v); u32_le(p + 4, (uint32_t)(v >> 32)); }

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
} route_ctx_t;

static void route_cb(const rx_packet_t *p, void *ctx) {
    route_ctx_t *r = (route_ctx_t *)ctx;
    r->callbacks++;
    rx_route_packet(r->mic, r->mixer, p);
}

typedef struct {
    bool allow_write;
    unsigned calls;
    bool last_state_seen;
    const bool *state_ptr;
} jack_write_mock_t;

static bool jack_write_cb(void *ctx) {
    jack_write_mock_t *m = (jack_write_mock_t *)ctx;
    m->calls++;
    if (!m->allow_write) return false;
    if (m->state_ptr) m->last_state_seen = *m->state_ptr;
    return true;
}

#define CHECK_LINE(cond) do { if (!(cond)) return (int)__LINE__; } while (0)

static int run_core_routing_and_dsp_suite(dsp_mixer_t *m, rx_usb_audio_t *mic) {
    static rx_parser_t parser;
    static uint8_t wire[256];
    static uint8_t pcm[192];
    static uint8_t usb_out[196];
    static uint8_t mono_out[100];
    static int32_t i2s[DSP_I2S_BLOCK_FRAMES * 2];

    // Gain curve boundary points
    float g_m80 = dsp_db_x100_to_linear(-8000);
    CHECK_LINE(g_m80 > 0.000099f && g_m80 < 0.000101f);
    float g_m20 = dsp_db_x100_to_linear(-2000);
    CHECK_LINE(g_m20 > 0.0999f && g_m20 < 0.1001f);

    // Low-shelf SVF attenuation through the real Core 1 dsp_render_i2s_block path (LSC 100Hz -12dB + Preamp -6.02dB)
    {
        dsp_mixer_init(m);
        dsp_params_t p = m->params;
        p.master_db_x100 = 0;
        p.eq_enabled = true;
        dsp_eq_band_def_t defs[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs);
        defs[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_LSC, 1u, 0u, 100.0f, -12.0f, 0.70710678f };
        dsp_mixer_apply_profile_atomic(m, &p, -602, defs, true);
        dsp_sw_set_active(m, true);
        unsigned sample_n = 0;
        float peak_eq_low = 0.0f;
        for (unsigned blk = 0; blk < 36u; blk++) {
            while (dsp_sw_level(m) < 128u) {
                for (unsigned i = 0; i < 48u; i++, sample_n++) {
                    unsigned ph = sample_n % 480u;
                    float x = (ph < 120u) ? ((float)ph / 240.0f) :
                              (ph < 360u) ? (0.5f - (float)(ph - 120u) / 240.0f) :
                                            (-0.5f + (float)(ph - 360u) / 240.0f);
                    int16_t s = (int16_t)(x * 32767.0f);
                    u16_le(pcm + i * 4u, (uint16_t)s);
                    u16_le(pcm + i * 4u + 2u, (uint16_t)(-s));
                }
                dsp_sw_push_s16le(m, pcm, 48u);
            }
            dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
            if (blk >= 18u) {
                for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES; i++) {
                    float s = (float)i2s[i * 2u] * (1.0f / 2147483648.0f);
                    float al = s < 0.0f ? -s : s;
                    if (al > peak_eq_low) peak_eq_low = al;
                }
            }
        }
        CHECK_LINE(peak_eq_low > 0.02f && peak_eq_low < 0.22f);
    }

    // Dual-consumer UART routing + OBS independent bit-exact pre-EQ capture + Peak Meters
    dsp_mixer_init(m);
    dsp_params_t p = m->params;
    p.master_db_x100 = 0;
    dsp_mixer_set_params_and_preamp(m, &p, m->eq.preamp_db_x100);
    dsp_sw_set_active(m, true);
    rx_usb_init(mic);
    rx_usb_set_active(mic, false);
    memset(&parser, 0, sizeof(parser));
    rx_parser_reset(&parser);
    route_ctx_t rctx = { .mic = mic, .mixer = m, .callbacks = 0 };

    for (unsigned pkt = 0; pkt < 4u; pkt++) {
        for (unsigned i = 0; i < 48u; i++) {
            int16_t s = (int16_t)(4096 + (int)(pkt * 48u + i));
            u16_le(pcm + i * 4u, (uint16_t)s);
            u16_le(pcm + i * 4u + 2u, (uint16_t)(-s));
        }
        unsigned nbytes = build_v2_packet(wire, 1u, 1u, 100ull, pkt, (uint64_t)pkt * 48ull, 192u, 48u, pcm);
        rx_feed(&parser, wire, nbytes, route_cb, &rctx);
    }
    CHECK_LINE(rctx.callbacks == 4u && rx_usb_level(mic) == 0u && dsp_sw_level(m) == 192u);
    for (unsigned blk = 0; blk < 6u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK_LINE(dsp_sw_level(m) == 0u && i2s[62] > 0 && i2s[63] < 0);

    dsp_meters_t mtr, mtr_cleared;
    dsp_mixer_read_and_clear_meters(m, &mtr);
    CHECK_LINE(mtr.sw_l > 4000u && mtr.sw_r > 4000u && mtr.out_l > 4000u);
    dsp_mixer_read_and_clear_meters(m, &mtr_cleared);
    CHECK_LINE(mtr_cleared.sw_l == 0u && mtr_cleared.out_l == 0u);

    rx_usb_set_active(mic, true);
    for (unsigned pkt = 4u; pkt < 10u; pkt++) {
        for (unsigned i = 0; i < 48u; i++) {
            int16_t s = (int16_t)(500 + (int)(pkt * 48u + i));
            u16_le(pcm + i * 4u, (uint16_t)s);
            u16_le(pcm + i * 4u + 2u, (uint16_t)(s * 2));
        }
        unsigned nbytes = build_v2_packet(wire, 1u, 1u, 100ull, pkt, (uint64_t)pkt * 48ull, 192u, 48u, pcm);
        rx_feed(&parser, wire, nbytes, route_cb, &rctx);
    }
    unsigned real_f = 0;
    unsigned usb_n = rx_usb_packet(mic, usb_out, &real_f);
    CHECK_LINE(usb_n == 49u && real_f == 49u);
    CHECK_LINE((int16_t)(usb_out[0] | ((uint16_t)usb_out[1] << 8)) == 692);

    // EQ Target Switch: ALL vs GAME_ONLY (PC bypasses EQ when GAME_ONLY)
    dsp_mixer_init(m);
    p = m->params;
    p.master_db_x100 = 0;
    p.eq_enabled = true;
    p.eq_target = DSP_EQ_TARGET_ALL;
    dsp_mixer_apply_profile_atomic(m, &p, -1204, m->eq.defs, true);
    dsp_pc_set_active(m, true);
    for (unsigned pkt = 0; pkt < 10u; pkt++) {
        for (unsigned i = 0; i < 48u; i++) {
            u16_le(pcm + i * 4u, 4096u);
            u16_le(pcm + i * 4u + 2u, (uint16_t)(-4096));
        }
        dsp_pc_push_s16le(m, pcm, 48u);
    }
    for (unsigned blk = 0; blk < 8u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK_LINE(i2s[62] > 60000000 && i2s[62] < 75000000);

    p.eq_target = DSP_EQ_TARGET_GAME_ONLY;
    dsp_mixer_apply_profile_atomic(m, &p, -1204, m->eq.defs, true);
    for (unsigned pkt = 0; pkt < 4u; pkt++) dsp_pc_push_s16le(m, pcm, 48u);
    for (unsigned blk = 0; blk < 4u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK_LINE(i2s[62] > 250000000 && i2s[62] < 280000000);

    // GameChat Mic Send: idle suppression + active mono packetizer + S2MIC001 header
    dsp_chat_set_usb_active(m, true);
    dsp_chat_set_uart_stream_active(m, false);
    for (unsigned i = 0; i < 48u; i++) {
        u16_le(pcm + i * 4u, 8192u);
        u16_le(pcm + i * 4u + 2u, 4096u);
    }
    dsp_chat_push_s16le(m, pcm, 48u);
    CHECK_LINE(dsp_chat_level(m) == 0u);
    dsp_mixer_read_and_clear_meters(m, &mtr);
    CHECK_LINE(mtr.chat_in >= 6140u && mtr.chat_in <= 6148u);

    dsp_chat_set_uart_stream_active(m, true);
    for (unsigned k = 0; k < 3u; k++) dsp_chat_push_s16le(m, pcm, 48u);
    CHECK_LINE(dsp_chat_level(m) == 144u);
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 98u);
    CHECK_LINE((int16_t)((uint16_t)mono_out[0] | ((uint16_t)mono_out[1] << 8)) == 6144);
    uint8_t s2mic_pkt[128];
    CHECK_LINE(dsp_s2mic_encode(s2mic_pkt, 2u, 0u, 7u, NULL, 0u) == 20u && memcmp(s2mic_pkt, "S2MIC001", 8) == 0);

    // TPT SVF stability across all Gain/Fc/Q extremes (A-05)
    {
        static const float fcs[] = { 10.0f, 10.3f, 20000.0f, 23500.0f };
        static const float qs[] = { 0.1f, 20.0f };
        static const float gains[] = { 24.0f, -0.1f, -30.0f };
        for (unsigned t = 0; t <= DSP_EQ_FILT_HSC; t++) {
            for (unsigned fi = 0; fi < 4u; fi++) {
                for (unsigned qi = 0; qi < 2u; qi++) {
                    for (unsigned gi = 0; gi < 3u; gi++) {
                        dsp_eq_band_def_t d = { (uint8_t)t, 1u, 0u, fcs[fi], gains[gi], qs[qi] };
                        dsp_svf_coeff_t sc;
                        CHECK_LINE(dsp_compute_svf(&d, &sc) && dsp_svf_stable(&sc));
                    }
                }
            }
        }
    }

    // A-01: Opposite Game/Master simultaneous move (+25/-50 -> -25/0) zero overshoot
    {
        dsp_mixer_init(m);
        p = m->params;
        p.game_db_x100 = 2500;
        p.master_db_x100 = -5000;
        p.eq_enabled = false;
        dsp_mixer_apply_profile_atomic(m, &p, 0, m->eq.defs, true);
        dsp_sw_set_active(m, true);
        for (unsigned i = 0; i < 48u; i++) {
            u16_le(pcm + i * 4u, 16384u);
            u16_le(pcm + i * 4u + 2u, 16384u);
        }
        for (unsigned k = 0; k < 4u; k++) dsp_sw_push_s16le(m, pcm, 48u);
        for (unsigned b = 0; b < 4u; b++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
        p.game_db_x100 = -2500;
        p.master_db_x100 = 0;
        dsp_mixer_set_params_and_preamp(m, &p, m->eq.preamp_db_x100);
        int32_t max_out = 0;
        for (unsigned b = 0; b < 24u; b++) {
            if (dsp_sw_level(m) < 128u) dsp_sw_push_s16le(m, pcm, 48u);
            dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
            for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES * 2u; i++) {
                int32_t v = i2s[i] < 0 ? -i2s[i] : i2s[i];
                if (v > max_out) max_out = v;
            }
        }
        CHECK_LINE(max_out > 55000000 && max_out < 66000000);
    }

    // A-02: Rapidly toggling high-Q Fc with 0 input outputs exact zero
    {
        dsp_mixer_init(m);
        p = m->params;
        p.master_db_x100 = 0;
        p.eq_enabled = true;
        dsp_mixer_apply_profile_atomic(m, &p, 0, m->eq.defs, true);
        dsp_eq_band_def_t da = { DSP_EQ_FILT_PK, 1u, 0u, 31.25f, 18.0f, 20.0f };
        dsp_eq_band_def_t db = { DSP_EQ_FILT_PK, 1u, 0u, 46.875f, 18.0f, 20.0f };
        for (unsigned iter = 0; iter < 16u; iter++) {
            CHECK_LINE(dsp_eq_set_band_def(&m->eq, 0u, (iter & 1u) ? &db : &da));
            for (unsigned b = 0; b < 8u; b++) {
                dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
                for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES * 2u; i++) CHECK_LINE(i2s[i] == 0);
            }
        }
    }

    // A-03 / A-04: Atomic preamp+EQ commit and safe EQ OFF transition produce zero boost spikes
    {
        dsp_mixer_init(m);
        p = m->params;
        p.master_db_x100 = 0;
        p.eq_enabled = true;
        dsp_mixer_apply_profile_atomic(m, &p, 0, m->eq.defs, true);
        dsp_sw_set_active(m, true);
        for (unsigned i = 0; i < 48u; i++) {
            int16_t s = (i & 1u) ? 4096 : -4096;
            u16_le(pcm + i * 4u, (uint16_t)s);
            u16_le(pcm + i * 4u + 2u, (uint16_t)s);
        }
        for (unsigned k = 0; k < 4u; k++) dsp_sw_push_s16le(m, pcm, 48u);
        for (unsigned b = 0; b < 4u; b++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);

        dsp_eq_band_def_t hsc2[DSP_EQ_BANDS];
        dsp_eq_default_defs(hsc2);
        hsc2[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 1000.0f, 18.0f, 0.71f };
        hsc2[1] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 1000.0f, 18.0f, 0.71f };
        dsp_eq_commit_defs(&m->eq, -3600, hsc2);
        int32_t peak_a03 = 0;
        for (unsigned b = 0; b < 16u; b++) {
            if (dsp_sw_level(m) < 128u) dsp_sw_push_s16le(m, pcm, 48u);
            dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
            for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES * 2u; i++) {
                int32_t v = i2s[i] < 0 ? -i2s[i] : i2s[i];
                if (v > peak_a03) peak_a03 = v;
            }
        }
        CHECK_LINE(peak_a03 < 450000000);

        p.eq_enabled = false;
        dsp_mixer_set_params_and_preamp(m, &p, m->eq.preamp_db_x100);
        for (unsigned b = 0; b < 3u; b++) {
            if (dsp_sw_level(m) < 128u) dsp_sw_push_s16le(m, pcm, 48u);
            dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
        }
        dsp_eq_band_def_t hsc3[DSP_EQ_BANDS];
        dsp_eq_default_defs(hsc3);
        hsc3[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 1000.0f, 24.0f, 0.71f };
        hsc3[1] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 1000.0f, 24.0f, 0.71f };
        hsc3[2] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 1000.0f, 24.0f, 0.71f };
        dsp_eq_commit_defs(&m->eq, 0, hsc3);
        int32_t peak_a04 = 0;
        for (unsigned b = 0; b < 16u; b++) {
            if (dsp_sw_level(m) < 128u) dsp_sw_push_s16le(m, pcm, 48u);
            dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
            for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES * 2u; i++) {
                int32_t v = i2s[i] < 0 ? -i2s[i] : i2s[i];
                if (v > peak_a04) peak_a04 = v;
            }
        }
        CHECK_LINE(peak_a04 < 450000000);
    }

    // A-07: USB host reset stops/flushes muted PC audio BEFORE clearing Windows mute
    {
        dsp_mixer_init(m);
        p = m->params;
        p.master_db_x100 = 0;
        p.pc_trim_db_x100 = 2500;
        dsp_mixer_apply_profile_atomic(m, &p, 0, m->eq.defs, true);
        dsp_mixer_set_win_mute(m, 0u, true);
        dsp_pc_set_active(m, true);
        for (unsigned i = 0; i < 48u; i++) {
            u16_le(pcm + i * 4u, 16384u);
            u16_le(pcm + i * 4u + 2u, 16384u);
        }
        for (unsigned k = 0; k < 4u; k++) dsp_pc_push_s16le(m, pcm, 48u);
        dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
        dsp_mixer_reset_usb_host_state(m);
        for (unsigned b = 0; b < 4u; b++) {
            dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
            for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES * 2u; i++) CHECK_LINE(i2s[i] == 0);
        }
    }

    // M-08 & M-09: Switch short burst primes within 6 ms; sub-prime PC flushes after 20 ms
    {
        dsp_mixer_init(m);
        p = m->params;
        p.master_db_x100 = 0;
        dsp_mixer_apply_profile_atomic(m, &p, 0, m->eq.defs, true);
        dsp_sw_set_active(m, true);
        for (unsigned i = 0; i < 48u; i++) {
            u16_le(pcm + i * 4u, 4096u);
            u16_le(pcm + i * 4u + 2u, 4096u);
        }
        dsp_sw_push_s16le(m, pcm, 48u);
        for (unsigned b = 0; b < DSP_SW_PRIME_MAX_BLOCKS + 2u; b++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
        CHECK_LINE(dsp_sw_level(m) == 0u);

        dsp_pc_set_active(m, true);
        dsp_pc_push_s16le(m, pcm, 48u);
        for (unsigned b = 0; b < DSP_PC_STALE_MAX_BLOCKS; b++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
        CHECK_LINE(dsp_pc_level(m) == 0u);
    }

    // Gain smoothing lands exactly on target (no subnormal tail)
    dsp_mixer_init(m);
    p = m->params;
    p.eq_target = DSP_EQ_TARGET_GAME_ONLY;
    dsp_mixer_set_params_and_preamp(m, &p, m->eq.preamp_db_x100);
    for (unsigned blk = 0; blk < 300u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK_LINE(m->cur_pc_eq_split == 0.0f);
    p.eq_target = DSP_EQ_TARGET_ALL;
    dsp_mixer_set_params_and_preamp(m, &p, m->eq.preamp_db_x100);
    for (unsigned blk = 0; blk < 300u; blk++) dsp_render_i2s_block(m, i2s, DSP_I2S_BLOCK_FRAMES);
    CHECK_LINE(m->cur_pc_eq_split == 1.0f);

    // Chat mic packetizer 49/48/47 + underflow + no-fragment
    dsp_mixer_init(m);
    dsp_chat_set_usb_active(m, true);
    dsp_chat_set_uart_stream_active(m, true);
    for (unsigned k = 0; k < 3u; k++) dsp_chat_push_s16le(m, pcm, 48u);
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 98u);
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 96u);
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 94u);
    CHECK_LINE(m->chat.underflows == 0u);
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 0u);
    CHECK_LINE(m->chat.underflows == 1u && !m->chat.primed);
    for (unsigned k = 0; k < 3u; k++) dsp_chat_push_s16le(m, pcm, 48u);
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 98u);
    m->chat.read += 60u;
    CHECK_LINE(dsp_chat_pop_mono_packet(m, mono_out) == 0u && m->chat.underflows == 2u);

    // OBS capture ring underflow counting
    rx_usb_init(mic);
    rx_usb_set_active(mic, true);
    mic->primed = true;
    mic->write = 94u;
    CHECK_LINE(rx_usb_take(mic, usb_out) == 47u);
    CHECK_LINE(rx_usb_take(mic, usb_out) == 47u);
    CHECK_LINE(mic->underflow == 0u);
    CHECK_LINE(rx_usb_take(mic, usb_out) == 0u && mic->underflow == 1u);
    return 0;
}

int full_m33_suite(void) {
    // Enable Cortex-M33 VFP coprocessors CP10 & CP11 before touching float registers
    volatile uint32_t *cpacr = (volatile uint32_t *)0xE000ED88u;
    *cpacr |= (0xFu << 20);
    __asm volatile ("dsb\\nisb" ::: "memory");

    static dsp_mixer_t mx;
    static rx_usb_audio_t boot_mic;
    uint32_t boot_rc = pack_selftest_run(&mx, &boot_mic);
    if (boot_rc != 0u) return (int)boot_rc;

    int core_rc = run_core_routing_and_dsp_suite(&mx, &boot_mic);
    if (core_rc != 0) return core_rc;

    // 1. Test UTF-8 31-byte boundary truncation when byte 30 is a solitary 3-byte kanji lead (0xE3)
    char raw31[32];
    for (unsigned i = 0; i < 10u; i++) {
        raw31[i * 3u + 0u] = (char)0xe3;
        raw31[i * 3u + 1u] = (char)0x81;
        raw31[i * 3u + 2u] = (char)0x82;
    }
    raw31[30] = (char)0xe3; // Incomplete 11th kanji leading byte at index 30
    raw31[31] = '\\0';
    char clean_nm[DSP_PROFILE_NAME_LEN];
    flash_cfg_sanitize_name(clean_nm, raw31, 0u);
    if (strlen(clean_nm) != 30u || clean_nm[30] != '\\0') return 9001;

    // 2. Test Factory Reset generation preservation (must beat existing Sector B seq >= 2)
    memset(mock_xip_sectors, 0xff, sizeof(mock_xip_sectors));
    static pack_profile_store_t st;
    dsp_mixer_init(&mx);
    flash_cfg_init_defaults(&st);
    mx.params.master_db_x100 = -2000;
    if (!flash_cfg_save_slot_named_ex(&st, 0u, &mx, NULL, NULL)) return 9002; // Sector A, seq=1
    mx.params.master_db_x100 = -1500;
    st.mic_send_enabled = true;
    if (!flash_cfg_save_slot_named_ex(&st, 1u, &mx, NULL, NULL)) return 9003; // Sector B, seq=2

    // Now perform Factory Reset All and save -> must write seq=3 to Sector A and win on reboot!
    flash_cfg_reset_all_keep_seq(&st);
    flash_cfg_apply_slot_to_mixer(&st, 0u, &mx, false);
    if (!flash_cfg_save_store_ex(&st, NULL)) return 9004;

    static pack_profile_store_t booted;
    if (!flash_cfg_load_store(&booted, &mx)) return 9005;
    if (booted.active_slot != 0u || booted.mic_send_enabled != false || booted.seq != 3u) return 9006;
    if (mx.params.master_db_x100 != DSP_MASTER_DB_DEFAULT_X100) return 9007;

    // 3. Test transactional rollback when Flash readback verification fails
    mx.params.master_db_x100 = -1200;
    mock_corrupt_write = true;
    if (flash_cfg_save_slot_named_ex(&booted, 0u, &mx, NULL, NULL)) return 9008;
    mock_corrupt_write = false;
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9009; // Must still report dirty!

    // 4. Test runtime slot switch preserves temporary user_mute_mask (clears only on boot)
    mx.params.user_mute_mask = DSP_MUTE_MASTER | DSP_MUTE_PC;
    flash_cfg_apply_slot_to_mixer(&booted, 2u, &mx, false);
    if (mx.params.user_mute_mask != (DSP_MUTE_MASTER | DSP_MUTE_PC)) return 9010;
    flash_cfg_apply_slot_to_mixer(&booted, 2u, &mx, true);
    if (mx.params.user_mute_mask != 0u) return 9011;

    // 5. P1-02: switching slot in RAM discards unsaved live edits on old slot and marks store dirty
    //    until explicitly persisted (flash_cfg_save_store_ex), after which it is clean and survives reboot.
    flash_cfg_apply_slot_to_mixer(&booted, 0u, &mx, true);
    mx.params.master_db_x100 = -900; // Unsaved edit on Slot 0
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9012;
    flash_cfg_apply_slot_to_mixer(&booted, 3u, &mx, false); // Switch to Slot 3 in RAM (not yet persisted)
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9013; // Active slot differs from saved_active_slot -> dirty
    if (!flash_cfg_save_store_ex(&booted, NULL)) return 9014; // Explicitly persist active_slot = 3
    if (flash_cfg_is_dirty(&booted, &mx)) return 9018; // Must be clean after explicit save
    static pack_profile_store_t rebooted2;
    if (!flash_cfg_load_store(&rebooted2, &mx)) return 9015;
    if (rebooted2.active_slot != 3u) return 9016;      // Must boot into Slot 3
    if (rebooted2.slots[0].master_db_x100 == -900) return 9017; // Unsaved edit on Slot 0 must NOT overwrite Slot 0

    // 6. Name sanitizer drops stray continuation bytes / control characters and falls back to 'Profile N'
    char nm1[DSP_PROFILE_NAME_LEN];
    flash_cfg_sanitize_name(nm1, "A\\x80\\x80", 0u);
    if (strlen(nm1) != 1u || nm1[0] != 'A') return 9020;
    flash_cfg_sanitize_name(nm1, "A\\r\\nB", 0u);
    if (strlen(nm1) != 1u || nm1[0] != 'A') return 9021;
    flash_cfg_sanitize_name(nm1, "\\x80", 0u);
    if (strlen(nm1) != 9u || nm1[8] != '1') return 9022;

    // 7. Named save: copying to another slot keeps that slot's own name unless a name is given explicitly
    memset(mock_xip_sectors, 0xff, sizeof(mock_xip_sectors));
    static pack_profile_store_t st2;
    flash_cfg_init_defaults(&st2);
    dsp_mixer_init(&mx);
    memset(st2.slots[2].name, 0, DSP_PROFILE_NAME_LEN);
    memcpy(st2.slots[2].name, "Dest", 5);
    memset(st2.live_name, 0, DSP_PROFILE_NAME_LEN);
    memcpy(st2.live_name, "Src", 4);
    if (!flash_cfg_save_slot_named_ex(&st2, 2u, &mx, NULL, NULL)) return 9030;
    if (memcmp(st2.slots[2].name, "Dest", 5) != 0 || st2.active_slot != 2u) return 9031;
    if (!flash_cfg_save_slot_named_ex(&st2, 2u, &mx, "Renamed", NULL)) return 9032;
    if (memcmp(st2.slots[2].name, "Renamed", 8) != 0) return 9033;
    if (memcmp(st2.live_name, "Renamed", 8) != 0) return 9034;
    if (memcmp(st2.slots[0].name, "Profile 1", 10) != 0) return 9035;

    // 8. B-07: Invalid destination slot (>= 6, e.g. 6 or 255) must be rejected without touching active slot
    if (flash_cfg_save_slot_named_ex(&st2, 6u, &mx, "BadSlot", NULL)) return 9040;
    if (flash_cfg_save_slot_named_ex(&st2, 255u, &mx, "BadSlot2", NULL)) return 9041;
    if (memcmp(st2.slots[2].name, "Renamed", 8) != 0) return 9042;

    // 9. M-01: Saving identical store skips Flash erase/program completely
    {
        uint32_t erases_before = mock_erase_count;
        uint32_t seq_before = st2.seq;
        bool did_write = true;
        if (!flash_cfg_save_store_ex(&st2, &did_write)) return 9050;
        if (did_write || mock_erase_count != erases_before || st2.seq != seq_before) return 9051;
    }

    // 10. A-06: Multi-stage LSC +6 dB x3 + -6 dB x3 (Q=20) at 1 kHz must be auto-interleaved without +17.9 dB error
    {
        dsp_mixer_init(&mx);
        dsp_params_t mp = mx.params;
        mp.master_db_x100 = 0;
        mp.eq_enabled = true;
        dsp_eq_band_def_t defs[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs);
        for (unsigned i = 0; i < 3u; i++) defs[i] = (dsp_eq_band_def_t){ DSP_EQ_FILT_LSC, 1u, 0u, 1000.0f, 6.0f, 20.0f };
        for (unsigned i = 3; i < 6u; i++) defs[i] = (dsp_eq_band_def_t){ DSP_EQ_FILT_LSC, 1u, 0u, 1000.0f, -6.0f, 20.0f };
        dsp_mixer_apply_profile_atomic(&mx, &mp, 0, defs, true);
        dsp_sw_set_active(&mx, true);
        static uint8_t pcm_1k[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];
        for (unsigned i = 0; i < 48u; i++) {
            int16_t v = (i < 24u) ? 8192 : -8192; // 0.25 FS 1 kHz square wave
            u16_le(pcm_1k + i * 4u, (uint16_t)v);
            u16_le(pcm_1k + i * 4u + 2u, (uint16_t)v);
        }
        float max_abs = 0.0f;
        for (unsigned blk = 0; blk < 75u; blk++) {
            while (dsp_sw_level(&mx) < 128u) dsp_sw_push_s16le(&mx, pcm_1k, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
            if (blk >= 38u) {
                for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES; i++) {
                    float s = (float)out32[i * 2u] * (1.0f / 2147483648.0f);
                    float al = s < 0.0f ? -s : s;
                    if (al > max_abs) max_abs = al;
                }
            }
        }
        if (!(max_abs > 0.15f && max_abs < 0.60f)) return 9060;
    }

    // 11. D-03: Muting Game fades out and clears 40 Hz Q=20 3-band EQ resonance tail within ~25 ms
    {
        dsp_mixer_init(&mx);
        dsp_params_t mp = mx.params;
        mp.master_db_x100 = 0;
        mp.eq_enabled = true;
        dsp_eq_band_def_t defs[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs);
        for (unsigned i = 0; i < 3u; i++) defs[i] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 1u, 0u, 40.0f, 12.0f, 20.0f };
        dsp_mixer_apply_profile_atomic(&mx, &mp, -3600, defs, true);
        dsp_sw_set_active(&mx, true);
        static uint8_t pcm_40[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];
        for (unsigned i = 0; i < 48u; i++) {
            pcm_40[i * 4u + 0u] = 0x00; pcm_40[i * 4u + 1u] = 0x40; // +16384
            pcm_40[i * 4u + 2u] = 0x00; pcm_40[i * 4u + 3u] = 0x40;
        }
        for (unsigned k = 0; k < 6u; k++) dsp_sw_push_s16le(&mx, pcm_40, 48u);
        for (unsigned b = 0; b < 6u; b++) dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);

        mp.user_mute_mask = DSP_MUTE_GAME;
        dsp_mixer_set_params_and_preamp(&mx, &mp, mx.eq.preamp_db_x100);
        for (unsigned b = 0; b < 32u; b++) { // ~21 ms
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES * 2u; i++) {
            if (out32[i] != 0) return 9070;
        }
    }

    // 12. #1: Equal-loudness profile switch (low Master + high boost EQ -> high Master + EQ OFF)
    // and rapid back-to-back switches during crossfade must NEVER saturate or clip.
    {
        dsp_mixer_init(&mx);
        dsp_params_t p_lo = mx.params;
        p_lo.master_db_x100 = -2400; // -24 dB
        p_lo.game_db_x100 = 0;
        p_lo.eq_enabled = true;
        dsp_eq_band_def_t defs_boost[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs_boost);
        defs_boost[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_LSC, 1u, 0u, 2000.0f, 24.0f, 0.71f };
        dsp_mixer_apply_profile_atomic(&mx, &p_lo, 0, defs_boost, true);
        dsp_sw_set_active(&mx, true);

        static uint8_t pcm_dc[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];
        for (unsigned i = 0; i < 48u; i++) {
            int16_t v = 16384; // -6 dBFS DC/low-freq stimulus -> +18 dB net through LSC -24+24 = -6 dBFS
            pcm_dc[i * 4u + 0u] = (uint8_t)v; pcm_dc[i * 4u + 1u] = (uint8_t)((uint16_t)v >> 8);
            pcm_dc[i * 4u + 2u] = (uint8_t)v; pcm_dc[i * 4u + 3u] = (uint8_t)((uint16_t)v >> 8);
        }
        for (unsigned k = 0; k < 12u; k++) {
            dsp_sw_push_s16le(&mx, pcm_dc, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        mx.clip_count = 0u;

        // Switch immediately to high Master (0 dB) + EQ OFF (net -6 dBFS)
        dsp_params_t p_hi = p_lo;
        p_hi.master_db_x100 = 0;
        p_hi.eq_enabled = false;
        dsp_eq_band_def_t defs_flat[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs_flat);
        dsp_mixer_apply_profile_atomic(&mx, &p_hi, 0, defs_flat, false);

        for (unsigned b = 0; b < 20u; b++) {
            if (b == 3u) {
                // Mid-crossfade switch back to boost, then again to flat at b == 5
                dsp_mixer_apply_profile_atomic(&mx, &p_lo, 0, defs_boost, false);
            } else if (b == 5u) {
                dsp_mixer_apply_profile_atomic(&mx, &p_hi, 0, defs_flat, false);
            }
            if ((b & 1u) == 0u) dsp_sw_push_s16le(&mx, pcm_dc, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        if (mx.clip_count != 0u) return 9080;
    }

    // 13. #2: 1.0e30f SVF sanity threshold allows legal high-gain/high-Q cascades without false fault_mute,
    // while genuine NaN/runaway (> 1e30f) is still caught and clears filter state safely.
    {
        dsp_mixer_init(&mx);
        dsp_params_t mp = mx.params;
        mp.master_db_x100 = 0;
        mp.game_db_x100 = 2500; // +25 dB max trim
        mp.eq_enabled = true;
        dsp_eq_band_def_t defs[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs);
        defs[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 8000.0f, 24.0f, 20.0f };
        defs[1] = (dsp_eq_band_def_t){ DSP_EQ_FILT_HSC, 1u, 0u, 8000.0f, 24.0f, 20.0f };
        dsp_mixer_apply_profile_atomic(&mx, &mp, 1200, defs, true); // +12 dB preamp
        dsp_sw_set_active(&mx, true);
        static uint8_t pcm_hi[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];
        for (unsigned i = 0; i < 48u; i++) {
            int16_t v = ((i & 3u) < 2u) ? 20000 : -20000;
            pcm_hi[i * 4u + 0u] = (uint8_t)v; pcm_hi[i * 4u + 1u] = (uint8_t)((uint16_t)v >> 8);
            pcm_hi[i * 4u + 2u] = (uint8_t)v; pcm_hi[i * 4u + 3u] = (uint8_t)((uint16_t)v >> 8);
        }
        for (unsigned b = 0; b < 20u; b++) {
            if ((b & 1u) == 0u) dsp_sw_push_s16le(&mx, pcm_hi, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        if (mx.eq.fault_count != 0u) return 9090;

        // Inject genuine runaway (> 1e30f) into SVF state and confirm immediate catch + clear
        mx.eq.cur_st[0].ic1_l = 1.0e35f;
        dsp_sw_push_s16le(&mx, pcm_hi, 48u);
        dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        if (mx.eq.fault_count == 0u || mx.eq.cur_st[0].ic1_l != 0.0f) return 9091;
    }

    // 14. #3: out_gate 4 paths (EQ OFF attack intact, EQ ON PC tail intact, ALL->GAME_ONLY no dip, mute no re-excite/pop)
    {
        static uint8_t pcm_zero[192];
        static uint8_t pcm_pc[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];
        memset(pcm_zero, 0, sizeof(pcm_zero));
        for (unsigned i = 0; i < 48u; i++) {
            int16_t v = 16000;
            pcm_pc[i * 4u + 0u] = (uint8_t)v; pcm_pc[i * 4u + 1u] = (uint8_t)((uint16_t)v >> 8);
            pcm_pc[i * 4u + 2u] = (uint8_t)v; pcm_pc[i * 4u + 3u] = (uint8_t)((uint16_t)v >> 8);
        }

        // (a) Game muted + EQ OFF + ALL: 60 ms PC silence must NOT close out_gate or clip next PC attack
        dsp_mixer_init(&mx);
        dsp_params_t mp = mx.params;
        mp.master_db_x100 = 0;
        mp.user_mute_mask = DSP_MUTE_GAME;
        mp.eq_enabled = false;
        mp.eq_target = DSP_EQ_TARGET_ALL;
        dsp_eq_band_def_t defs_f[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs_f);
        dsp_mixer_apply_profile_atomic(&mx, &mp, 0, defs_f, true);
        dsp_pc_set_active(&mx, true);
        for (unsigned b = 0; b < 90u; b++) { // ~60 ms silence
            dsp_pc_push_s16le(&mx, pcm_zero, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        if (mx.eq.out_gate < 0.999f) return 9100;

        // (b) Game muted + EQ ON + ALL: PC audio followed by 60 ms silence must NOT close out_gate (preserve decay)
        mp.eq_enabled = true;
        defs_f[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 1u, 0u, 60.0f, 6.0f, 8.0f };
        dsp_mixer_apply_profile_atomic(&mx, &mp, -600, defs_f, true);
        for (unsigned b = 0; b < 10u; b++) {
            dsp_pc_push_s16le(&mx, pcm_pc, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        for (unsigned b = 0; b < 90u; b++) { // 60 ms silence after PC stopped
            dsp_pc_push_s16le(&mx, pcm_zero, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        if (mx.eq.out_gate < 0.999f) return 9101;

        // (c) Game muted + EQ ON: ALL -> GAME_ONLY switch must keep out_gate == 1.0 while cur_pc_eq_split > 1e-5
        mp.eq_target = DSP_EQ_TARGET_GAME_ONLY;
        dsp_mixer_set_params_and_preamp(&mx, &mp, mx.eq.preamp_db_x100);
        dsp_pc_push_s16le(&mx, pcm_pc, 48u);
        dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        if (mx.cur_pc_eq_split > 0.1f && mx.eq.out_gate < 0.999f) return 9102;

        // (d) Game mute: once out_gate hits 0, residual cur_game_out must NOT re-excite SVF states
        dsp_mixer_init(&mx);
        mp = mx.params;
        mp.master_db_x100 = 0;
        mp.eq_enabled = true;
        defs_f[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 1u, 0u, 40.0f, 18.0f, 20.0f };
        dsp_mixer_apply_profile_atomic(&mx, &mp, -1800, defs_f, true);
        dsp_sw_set_active(&mx, true);
        for (unsigned k = 0; k < 8u; k++) {
            dsp_sw_push_s16le(&mx, pcm_pc, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        mp.user_mute_mask = DSP_MUTE_GAME;
        dsp_mixer_set_params_and_preamp(&mx, &mp, mx.eq.preamp_db_x100);
        for (unsigned b = 0; b < 24u; b++) { // 768 samples: past 512 gate close while cur_game_out still decaying
            dsp_sw_push_s16le(&mx, pcm_pc, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        if (mx.eq.out_gate != 0.0f) return 9103;
        if (mx.eq.cur_st[0].ic1_l != 0.0f || mx.eq.cur_st[0].ic2_l != 0.0f) return 9104;
    }

    // 15. #4: Master rapid attenuation (0 dB -> -60 dB) with resonant EQ must NOT cause 1/mg meter spike
    {
        dsp_mixer_init(&mx);
        dsp_params_t mp = mx.params;
        mp.master_db_x100 = 0;
        mp.eq_enabled = true;
        dsp_eq_band_def_t defs[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs);
        defs[0] = (dsp_eq_band_def_t){ DSP_EQ_FILT_PK, 1u, 0u, 60.0f, 12.0f, 15.0f };
        dsp_mixer_apply_profile_atomic(&mx, &mp, -1200, defs, true);
        dsp_sw_set_active(&mx, true);
        static uint8_t pcm_low[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];
        for (unsigned i = 0; i < 48u; i++) {
            int16_t v = 4096; // -18 dBFS
            pcm_low[i * 4u + 0u] = (uint8_t)v; pcm_low[i * 4u + 1u] = (uint8_t)((uint16_t)v >> 8);
            pcm_low[i * 4u + 2u] = (uint8_t)v; pcm_low[i * 4u + 3u] = (uint8_t)((uint16_t)v >> 8);
        }
        for (unsigned b = 0; b < 12u; b++) {
            dsp_sw_push_s16le(&mx, pcm_low, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
        }
        dsp_meters_t mtr;
        dsp_mixer_read_and_clear_meters(&mx, &mtr);
        uint16_t base_out = mtr.out_l;

        mp.master_db_x100 = -6000;
        dsp_mixer_set_params_and_preamp(&mx, &mp, mx.eq.preamp_db_x100);
        uint16_t peak_during_drop = 0u;
        for (unsigned b = 0; b < 40u; b++) {
            if ((b & 1u) == 0u) dsp_sw_push_s16le(&mx, pcm_low, 48u);
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
            dsp_mixer_read_and_clear_meters(&mx, &mtr);
            if (mtr.out_l > peak_during_drop) peak_during_drop = mtr.out_l;
        }
        // Must stay near or below steady pre-drop level (old 1/mg spiked straight to 32768)
        if (peak_during_drop > (uint16_t)(base_out + 2048u) || peak_during_drop >= 30000u) return 9110;
    }

    // 16. #5: HID command FIFO preserves exact arrival order across immediate & Flash commands
    {
        memset(mock_xip_sectors, 0xff, sizeof(mock_xip_sectors));
        flash_cfg_init_defaults(&st2);
        dsp_mixer_init(&mx);
        st2.slots[0].master_db_x100 = -4500;
        st2.slots[1].master_db_x100 = -3000;
        flash_cfg_apply_slot_to_mixer(&st2, 0u, &mx, true);

        rx_hid_queue_t q;
        rx_hid_ctx_t ctx;
        uint32_t saves = 0;
        uint16_t last_op = 0;
        bool force_hb = false;
        uint32_t tone_ts = 0;
        rx_hid_queue_init(&q);
        memset(&ctx, 0, sizeof(ctx));
        ctx.mixer = &mx;
        ctx.store = &st2;
        ctx.flash_saves = &saves;
        ctx.last_save_op_id = &last_op;
        ctx.force_s2mic_hb_now = &force_hb;
        ctx.test_tone_last_keepalive_us = &tone_ts;

        // Burst: [0x51 Revert (sets -45 dB), then 0x40 Master = -20 dB] -> final must be -20 dB!
        uint8_t c_rev[56]; memset(c_rev, 0, sizeof(c_rev));
        c_rev[0] = 0x51u; c_rev[1] = 0xa5u;
        uint8_t c_par[56]; memset(c_par, 0, sizeof(c_par));
        c_par[0] = 0x40u; c_par[1] = 0x80u;
        int16_t m20 = -2000; c_par[2] = (uint8_t)m20; c_par[3] = (uint8_t)((uint16_t)m20 >> 8);
        if (!rx_hid_queue_push(&q, c_rev, 1u)) return 9120;
        if (!rx_hid_queue_push(&q, c_par, 2u)) return 9121;
        rx_hid_drain_queue(&q, &ctx);
        if (mx.params.master_db_x100 != -2000) return 9122;

        // Burst: [0x30 Switch Slot 2 (-30 dB), then 0x40 Master = -10 dB, then 0x50 Save Slot 2, then 0x51 Revert]
        // P1-02: 0x30 switches in RAM without Flash erase, so Flash save happens ONLY on explicit 0x50.
        uint8_t c_sw[56]; memset(c_sw, 0, sizeof(c_sw));
        c_sw[0] = 0x30u; c_sw[1] = 1u;
        int16_t m10 = -1000; c_par[2] = (uint8_t)m10; c_par[3] = (uint8_t)((uint16_t)m10 >> 8);
        uint8_t c_sv[56]; memset(c_sv, 0, sizeof(c_sv));
        c_sv[0] = 0x50u; c_sv[1] = 0xa5u; c_sv[2] = 1u; c_sv[3] = 0u;
        rx_hid_queue_push(&q, c_sw, 3u);
        rx_hid_queue_push(&q, c_par, 4u);
        rx_hid_queue_push(&q, c_sv, 5u);
        rx_hid_queue_push(&q, c_rev, 6u);
        rx_hid_drain_queue(&q, &ctx);
        if (st2.active_slot != 1u || mx.params.master_db_x100 != -1000 || st2.slots[1].master_db_x100 != -1000) return 9123;
        if (last_op != 5u || saves != 1u) return 9124;
    }

    // 17. #7 & #10: Readback failure still reports did_write=true; sanitized band writeback avoids permanent dirty
    {
        memset(mock_xip_sectors, 0xff, sizeof(mock_xip_sectors));
        flash_cfg_init_defaults(&st2);
        dsp_mixer_init(&mx);
        st2.slots[0].bands[0].enabled = 2u; // Valid CRC after recompute, but non-canonical enabled=2 -> sanitized to 1
        st2.slots[0].bands[0].reserved = 7u;
        bool dw = false;
        if (!flash_cfg_save_store_ex(&st2, &dw) || !dw) return 9130;

        static pack_profile_store_t st3;
        if (!flash_cfg_load_store(&st3, &mx)) return 9131;
        if (st3.slots[0].bands[0].enabled != 1u || st3.slots[0].bands[0].reserved != 0u) return 9132;
        if (flash_cfg_is_dirty(&st3, &mx)) return 9133;

        // Force readback failure and verify did_write is STILL set to true (#7)
        st3.active_slot = 1u;
        mock_corrupt_write = true;
        dw = false;
        bool ok_wr = flash_cfg_save_store_ex(&st3, &dw);
        mock_corrupt_write = false;
        if (ok_wr || !dw) return 9134;
    }

    // 18. Unified -25..+25 dB trim range: linear +25 dB > +24 dB, legacy Flash clamp without permanent dirty, HID 0x40 clamp
    {
        float lin24 = dsp_db_x100_to_linear(2400);
        float lin25 = dsp_db_x100_to_linear(2500);
        float lin26 = dsp_db_x100_to_linear(2600);
        float linm25 = dsp_db_x100_to_linear(-2500);
        if (!(lin25 > lin24 + 1.5f && lin25 > 17.77f && lin25 < 17.79f)) return 9140;
        if (lin26 != lin25) return 9141;
        if (!(linm25 > 0.0561f && linm25 < 0.0563f)) return 9142;

        // Legacy Flash profile with game=-45 dB and mic=-60 dB must load cleanly, clamp to -25 dB, and NOT stay dirty
        memset(mock_xip_sectors, 0xff, sizeof(mock_xip_sectors));
        flash_cfg_init_defaults(&st2);
        dsp_mixer_init(&mx);
        st2.slots[0].game_db_x100 = -4500;
        st2.slots[0].pc_trim_db_x100 = 2500;
        st2.slots[0].mic_send_db_x100 = -6000;
        bool dw = false;
        if (!flash_cfg_save_store_ex(&st2, &dw) || !dw) return 9143;

        static pack_profile_store_t st_leg;
        if (!flash_cfg_load_store(&st_leg, &mx)) return 9144;
        if (st_leg.slots[0].game_db_x100 != -2500 || st_leg.slots[0].pc_trim_db_x100 != 2500 || st_leg.slots[0].mic_send_db_x100 != -2500) return 9145;
        if (mx.params.game_db_x100 != -2500 || mx.params.pc_trim_db_x100 != 2500 || mx.params.mic_send_db_x100 != -2500) return 9146;
        if (flash_cfg_is_dirty(&st_leg, &mx)) return 9147;

        // HID 0x40 clamps Game/PC/Mic trims to [-2500, +2500]
        rx_hid_queue_t q;
        rx_hid_ctx_t ctx;
        rx_hid_queue_init(&q);
        memset(&ctx, 0, sizeof(ctx));
        ctx.mixer = &mx;
        ctx.store = &st_leg;
        uint8_t c_par[56]; memset(c_par, 0, sizeof(c_par));
        c_par[0] = 0x40u; c_par[1] = 0x80u;
        int16_t m0 = 0, g_lo = -6000, p_hi = 3000, c_hi = 2500;
        c_par[2] = (uint8_t)m0; c_par[3] = (uint8_t)((uint16_t)m0 >> 8);
        c_par[4] = (uint8_t)g_lo; c_par[5] = (uint8_t)((uint16_t)g_lo >> 8);
        c_par[6] = (uint8_t)p_hi; c_par[7] = (uint8_t)((uint16_t)p_hi >> 8);
        c_par[8] = (uint8_t)c_hi; c_par[9] = (uint8_t)((uint16_t)c_hi >> 8);
        rx_hid_queue_push(&q, c_par, 10u);
        rx_hid_drain_queue(&q, &ctx);
        if (mx.params.game_db_x100 != -2500 || mx.params.pc_trim_db_x100 != 2500 || mx.params.mic_send_db_x100 != 2500) return 9148;
    }

    // 19. P1-01 regression: same EQ filter coefficients + simultaneous eq_target & PC Trim switch
    // (State A: ALL, PC Trim +20 dB, Preamp -20 dB, Master -18 dB <-> State B: GAME_ONLY, PC Trim 0 dB, Preamp -20 dB, Master -18 dB)
    // Steady PC output is identical in A and B; 1 ms RMS must NEVER exhibit +10.69 dB transient amplification.
    {
        dsp_mixer_init(&mx);
        dsp_params_t p_a = mx.params;
        p_a.master_db_x100 = -1800;
        p_a.pc_trim_db_x100 = 2000;
        p_a.eq_enabled = true;
        p_a.eq_target = DSP_EQ_TARGET_ALL;
        dsp_params_t p_b = p_a;
        p_b.pc_trim_db_x100 = 0;
        p_b.eq_target = DSP_EQ_TARGET_GAME_ONLY;

        dsp_eq_band_def_t defs_same[DSP_EQ_BANDS];
        dsp_eq_default_defs(defs_same);
        dsp_mixer_apply_profile_atomic(&mx, &p_a, -2000, defs_same, true);
        dsp_pc_set_active(&mx, true);

        const float cw = 0.99149603f; // cos(2*pi*997/48000)
        const float sw = 0.13013693f; // sin(2*pi*997/48000)
        float sr = 1.0f, si = 0.0f;
        static uint8_t pcm_997[192];
        static int32_t out32[DSP_I2S_BLOCK_FRAMES * 2];

        float steady_ms_sum = 0.0f;
        unsigned steady_ms_cnt = 0u;
        float win_sum = 0.0f;
        unsigned win_n = 0u;
        float max_trans_ms_sq = 0.0f;

        for (unsigned blk = 0; blk < 60u; blk++) {
            if (dsp_pc_level(&mx) < 192u) {
                for (unsigned k = 0; k < 48u; k++) {
                    float nr = sr * cw - si * sw;
                    float ni = sr * sw + si * cw;
                    sr = nr; si = ni;
                    int16_t v = (int16_t)(si * 8192.0f);
                    pcm_997[k * 4u + 0u] = (uint8_t)v; pcm_997[k * 4u + 1u] = (uint8_t)((uint16_t)v >> 8);
                    pcm_997[k * 4u + 2u] = (uint8_t)v; pcm_997[k * 4u + 3u] = (uint8_t)((uint16_t)v >> 8);
                }
                dsp_pc_push_s16le(&mx, pcm_997, 48u);
            }
            dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
            for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES; i++) {
                float s = (float)out32[i * 2u] * (1.0f / 2147483648.0f);
                win_sum += s * s;
                win_n++;
                if (win_n == 48u) {
                    if (blk >= 30u) { steady_ms_sum += win_sum / 48.0f; steady_ms_cnt++; }
                    win_sum = 0.0f; win_n = 0u;
                }
            }
        }
        if (steady_ms_cnt == 0u) return 9150;
        float base_ms_sq = steady_ms_sum / (float)steady_ms_cnt;
        if (base_ms_sq <= 1.0e-7f) return 9151;

        for (unsigned toggle = 0; toggle < 6u; toggle++) {
            const dsp_params_t *next_p = ((toggle & 1u) == 0u) ? &p_b : &p_a;
            dsp_mixer_set_params_and_preamp(&mx, next_p, -2000);
            unsigned run_blks = (toggle == 4u) ? 4u : 45u;
            for (unsigned blk = 0; blk < run_blks; blk++) {
                if (dsp_pc_level(&mx) < 192u) {
                    for (unsigned k = 0; k < 48u; k++) {
                        float nr = sr * cw - si * sw;
                        float ni = sr * sw + si * cw;
                        sr = nr; si = ni;
                        int16_t v = (int16_t)(si * 8192.0f);
                        pcm_997[k * 4u + 0u] = (uint8_t)v; pcm_997[k * 4u + 1u] = (uint8_t)((uint16_t)v >> 8);
                        pcm_997[k * 4u + 2u] = (uint8_t)v; pcm_997[k * 4u + 3u] = (uint8_t)((uint16_t)v >> 8);
                    }
                    dsp_pc_push_s16le(&mx, pcm_997, 48u);
                }
                dsp_render_i2s_block(&mx, out32, DSP_I2S_BLOCK_FRAMES);
                for (unsigned i = 0; i < DSP_I2S_BLOCK_FRAMES; i++) {
                    float s = (float)out32[i * 2u] * (1.0f / 2147483648.0f);
                    win_sum += s * s;
                    win_n++;
                    if (win_n == 48u) {
                        float ms_sq = win_sum / 48.0f;
                        if (ms_sq > max_trans_ms_sq) max_trans_ms_sq = ms_sq;
                        win_sum = 0.0f; win_n = 0u;
                    }
                }
            }
        }
        // 1.122x mean-square power == +0.50 dB RMS (old bug reached ~11.7x == +10.69 dB)
        if (max_trans_ms_sq > base_ms_sq * 1.122f) return 9152;
    }

    // 20. P1-02 regression: 0x30 (profile switch) & 0x21 (mic-send toggle) stay strictly in RAM (0 Flash writes),
    // mark store dirty, and persist cleanly on explicit 0x50 Save.
    {
        memset(mock_xip_sectors, 0xff, sizeof(mock_xip_sectors));
        flash_cfg_init_defaults(&st2);
        dsp_mixer_init(&mx);
        bool dw = false;
        if (!flash_cfg_save_store_ex(&st2, &dw) || !dw) return 9160;
        if (flash_cfg_is_dirty(&st2, &mx)) return 9161;

        rx_hid_queue_t q;
        rx_hid_ctx_t ctx;
        uint32_t saves = 0u;
        uint16_t last_op = 0u;
        bool force_hb = false;
        uint32_t tone_ts = 0u;
        rx_hid_queue_init(&q);
        memset(&ctx, 0, sizeof(ctx));
        ctx.mixer = &mx;
        ctx.store = &st2;
        ctx.flash_saves = &saves;
        ctx.last_save_op_id = &last_op;
        ctx.force_s2mic_hb_now = &force_hb;
        ctx.test_tone_last_keepalive_us = &tone_ts;

        uint32_t seq_before = st2.seq;
        uint8_t c_sw[56]; memset(c_sw, 0, sizeof(c_sw));
        c_sw[0] = 0x30u; c_sw[1] = 2u;
        uint8_t c_mic[56]; memset(c_mic, 0, sizeof(c_mic));
        c_mic[0] = 0x21u; c_mic[1] = 1u;
        rx_hid_queue_push(&q, c_sw, 21u);
        rx_hid_queue_push(&q, c_mic, 22u);
        rx_hid_drain_queue(&q, &ctx);

        if (st2.active_slot != 2u || !st2.mic_send_enabled || !force_hb) return 9162;
        if (saves != 0u || st2.seq != seq_before) return 9163;
        if (!flash_cfg_is_dirty(&st2, &mx)) return 9164;

        uint8_t c_sv[56]; memset(c_sv, 0, sizeof(c_sv));
        c_sv[0] = 0x50u; c_sv[1] = 0xa5u; c_sv[2] = 2u; c_sv[3] = 0u;
        rx_hid_queue_push(&q, c_sv, 23u);
        rx_hid_drain_queue(&q, &ctx);

        if (saves != 1u || last_op != 23u || st2.seq != seq_before + 1u) return 9165;
        if (flash_cfg_is_dirty(&st2, &mx)) return 9166;

        static pack_profile_store_t st_rel;
        if (!flash_cfg_load_store(&st_rel, &mx)) return 9167;
        if (st_rel.active_slot != 2u || !st_rel.mic_send_enabled || flash_cfg_is_dirty(&st_rel, &mx)) return 9168;
        if (flash_cfg_is_slot_dirty(&st_rel, &mx) || flash_cfg_is_boot_cfg_dirty(&st_rel)) return 9169;

        // 21. High-1 regression: slot_dirty vs boot_cfg_dirty separation and 0x51 Revert behavior
        rx_hid_queue_init(&q);
        ctx.store = &st_rel;
        force_hb = false;

        // Switch 2 -> 0 and disable mic_send in RAM only (no slot param edit)
        c_sw[0] = 0x30u; c_sw[1] = 0u;
        c_mic[0] = 0x21u; c_mic[1] = 0u;
        dsp_chat_set_uart_stream_active(&mx, true);
        rx_hid_queue_push(&q, c_sw, 24u);
        rx_hid_queue_push(&q, c_mic, 25u);
        rx_hid_drain_queue(&q, &ctx);
        if (flash_cfg_is_slot_dirty(&st_rel, &mx)) return 9170;
        if (!flash_cfg_is_boot_cfg_dirty(&st_rel) || !flash_cfg_is_dirty(&st_rel, &mx)) return 9171;

        // Revert (0x51 0xa5) when !slot_dirty must restore saved_active_slot (2) and saved_mic_send_enabled (true)
        force_hb = false;
        uint8_t c_rev[56]; memset(c_rev, 0, sizeof(c_rev));
        c_rev[0] = 0x51u; c_rev[1] = 0xa5u;
        rx_hid_queue_push(&q, c_rev, 26u);
        rx_hid_drain_queue(&q, &ctx);
        if (st_rel.active_slot != 2u || !st_rel.mic_send_enabled || !force_hb) return 9172;
        if (flash_cfg_is_dirty(&st_rel, &mx) || flash_cfg_is_slot_dirty(&st_rel, &mx) || flash_cfg_is_boot_cfg_dirty(&st_rel)) return 9173;

        // Switch 2 -> 1 AND edit slot 1 Master volume + toggle mic_send OFF:
        // first Revert restores slot 1 saved params + saved mic_send (stays on slot 1), second Revert restores saved_active_slot (2).
        c_sw[0] = 0x30u; c_sw[1] = 1u;
        c_mic[0] = 0x21u; c_mic[1] = 0u;
        uint8_t c_par[56]; memset(c_par, 0, sizeof(c_par));
        c_par[0] = 0x40u;
        c_par[2] = (uint8_t)(-3000 & 0xff);
        c_par[3] = (uint8_t)((-3000 >> 8) & 0xff);
        rx_hid_queue_push(&q, c_sw, 27u);
        rx_hid_queue_push(&q, c_mic, 28u);
        rx_hid_queue_push(&q, c_par, 29u);
        rx_hid_drain_queue(&q, &ctx);
        if (!flash_cfg_is_slot_dirty(&st_rel, &mx) || !flash_cfg_is_boot_cfg_dirty(&st_rel)) return 9174;

        rx_hid_queue_push(&q, c_rev, 30u);
        rx_hid_drain_queue(&q, &ctx);
        if (st_rel.active_slot != 1u || mx.params.master_db_x100 != -4500 || !st_rel.mic_send_enabled) return 9175;
        if (flash_cfg_is_slot_dirty(&st_rel, &mx) || !flash_cfg_is_boot_cfg_dirty(&st_rel)) return 9176;

        rx_hid_queue_push(&q, c_rev, 31u);
        rx_hid_drain_queue(&q, &ctx);
        if (st_rel.active_slot != 2u || flash_cfg_is_dirty(&st_rel, &mx)) return 9177;

        // 22. 0x31 persistent slot rename must NOT commit unsaved boot_cfg_dirty (active_slot / mic_send_enabled)
        c_sw[0] = 0x30u; c_sw[1] = 0u;
        c_mic[0] = 0x21u; c_mic[1] = 0u;
        rx_hid_queue_push(&q, c_sw, 32u);
        rx_hid_queue_push(&q, c_mic, 33u);
        rx_hid_drain_queue(&q, &ctx);
        if (!flash_cfg_is_boot_cfg_dirty(&st_rel) || flash_cfg_is_slot_dirty(&st_rel, &mx)) return 9180;

        uint8_t c_ren[56]; memset(c_ren, 0, sizeof(c_ren));
        c_ren[0] = 0x31u; c_ren[1] = 4u;
        memcpy(c_ren + 2, "SlotFive", 8u);
        rx_hid_queue_push(&q, c_ren, 34u);
        rx_hid_drain_queue(&q, &ctx);
        if (memcmp(st_rel.slots[4].name, "SlotFive", 9u) != 0) return 9181;
        if (st_rel.active_slot != 0u || st_rel.mic_send_enabled) return 9182;
        if (st_rel.saved_active_slot != 2u || !st_rel.saved_mic_send_enabled) return 9183;
        if (!flash_cfg_is_boot_cfg_dirty(&st_rel)) return 9184;

        memset(c_ren, 0, sizeof(c_ren));
        c_ren[0] = 0x31u; c_ren[1] = 0u;
        memcpy(c_ren + 2, "SlotOne", 7u);
        rx_hid_queue_push(&q, c_ren, 35u);
        rx_hid_drain_queue(&q, &ctx);
        if (memcmp(st_rel.slots[0].name, "SlotOne", 8u) != 0 || memcmp(st_rel.live_name, "SlotOne", 8u) != 0) return 9185;
        if (st_rel.saved_active_slot != 2u || !st_rel.saved_mic_send_enabled || !flash_cfg_is_boot_cfg_dirty(&st_rel)) return 9186;

        static pack_profile_store_t st_ren_chk;
        static dsp_mixer_t mx_ren_chk;
        if (!flash_cfg_load_store(&st_ren_chk, &mx_ren_chk)) return 9187;
        if (st_ren_chk.active_slot != 2u || !st_ren_chk.mic_send_enabled) return 9188;
        if (memcmp(st_ren_chk.slots[4].name, "SlotFive", 9u) != 0 || memcmp(st_ren_chk.slots[0].name, "SlotOne", 8u) != 0) return 9189;

        rx_hid_queue_push(&q, c_rev, 36u);
        rx_hid_drain_queue(&q, &ctx);
        if (st_rel.active_slot != 2u || !st_rel.mic_send_enabled || flash_cfg_is_dirty(&st_rel, &mx)) return 9190;

        // 23. UAC2 Jack Detection state machine, Bus Reset ISR guard, rapid 0x21 toggles, Revert, and 0x52 0x01 reset
        uint8_t cl6[6];
        rx_uac2_jack_encode_cluster(false, cl6);
        if (cl6[0] != 0u || cl6[1] != 0u || cl6[2] != 0u || cl6[3] != 0u || cl6[4] != 0u || cl6[5] != 0u) return 9191;
        rx_uac2_jack_encode_cluster(true, cl6);
        if (cl6[0] != 2u || cl6[1] != 0x03u || cl6[2] != 0u || cl6[3] != 0u || cl6[4] != 0u || cl6[5] != 0u) return 9192;

        rx_uac2_jack_t jack;
        jack_write_mock_t jm;
        memset(&jm, 0, sizeof(jm));
        jm.allow_write = true;
        jm.state_ptr = &st_rel.mic_send_enabled;
        rx_uac2_jack_init(&jack, st_rel.mic_send_enabled);
        if (jack.ep_armed || jack.notify_pending) return 9193;

        // Pre-mount toggle queues pending state without touching Interrupt EP
        c_mic[0] = 0x21u; c_mic[1] = 0u;
        rx_hid_queue_push(&q, c_mic, 37u);
        rx_hid_drain_queue(&q, &ctx);
        if (rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm)) return 9194;
        if (jm.calls != 0u || !jack.notify_pending) return 9195;

        // Mount with bus_reset_pending=true must refuse to arm EP; clean mount arms EP with current state
        rx_uac2_jack_on_mount(&jack, st_rel.mic_send_enabled, true);
        if (jack.ep_armed) return 9196;
        rx_uac2_jack_on_mount(&jack, st_rel.mic_send_enabled, false);
        if (!jack.ep_armed || jack.notify_pending) return 9197;

        // Rapid 0x21 toggles while Interrupt EP is busy keep notify_pending and deliver final state once free
        jm.allow_write = false;
        c_mic[1] = 1u;
        rx_hid_queue_push(&q, c_mic, 38u);
        rx_hid_drain_queue(&q, &ctx);
        if (rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm)) return 9198;
        if (jm.calls != 1u || !jack.notify_pending) return 9199;
        c_mic[1] = 0u;
        rx_hid_queue_push(&q, c_mic, 39u);
        c_mic[1] = 1u;
        rx_hid_queue_push(&q, c_mic, 40u);
        rx_hid_drain_queue(&q, &ctx);
        jm.allow_write = true;
        if (!rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm)) return 9200;
        if (jm.calls != 2u || jack.notify_pending || !jm.last_state_seen) return 9201;

        // 0x51 Revert restoring saved_mic_send_enabled (true) after 0x21 OFF notifies host
        c_mic[1] = 0u;
        rx_hid_queue_push(&q, c_mic, 41u);
        rx_hid_drain_queue(&q, &ctx);
        if (!rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm) || jm.last_state_seen) return 9202;
        rx_hid_queue_push(&q, c_rev, 42u);
        rx_hid_drain_queue(&q, &ctx);
        if (!rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm) || !jm.last_state_seen) return 9203;

        // 0x52 0xa5 0x01 Factory Reset All clears mic_send_enabled AND mx.chat.uart_stream_active;
        // concurrent Bus Reset ISR disarms jack.ep_armed so poll never invokes write_fn on NULL DPRAM
        dsp_chat_set_uart_stream_active(&mx, true);
        force_hb = false;
        uint8_t c_fac[56]; memset(c_fac, 0, sizeof(c_fac));
        c_fac[0] = 0x52u; c_fac[1] = 0xa5u; c_fac[2] = 1u;
        rx_hid_queue_push(&q, c_fac, 43u);
        rx_hid_drain_queue(&q, &ctx);
        if (st_rel.mic_send_enabled || mx.chat.uart_stream_active || !force_hb) return 9204;

        unsigned calls_before_rst = jm.calls;
        rx_uac2_jack_on_bus_reset_isr(&jack);
        if (jack.ep_armed) return 9205;
        if (rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm)) return 9206;
        if (jm.calls != calls_before_rst || !jack.notify_pending) return 9207;

        // Re-mount + Suspend/Resume forces state re-notification
        rx_uac2_jack_on_mount(&jack, st_rel.mic_send_enabled, false);
        rx_uac2_jack_on_resume(&jack, st_rel.mic_send_enabled);
        if (!rx_uac2_jack_poll(&jack, st_rel.mic_send_enabled, true, jack_write_cb, &jm)) return 9208;
        if (jm.last_state_seen || jack.notify_pending) return 9209;
    }

    return 0;
}
''', encoding='utf-8')

    # Mock minimal SDK flash headers so flash_cfg.c compiles cleanly against mock_xip_sectors
    inc_dir = out / 'mock_sdk_inc'
    (inc_dir / 'hardware' / 'regs').mkdir(parents=True)
    (inc_dir / 'hardware' / 'flash.h').write_text('''
#pragma once
#include <stddef.h>
#include <stdint.h>
#define FLASH_PAGE_SIZE 256u
#define FLASH_SECTOR_SIZE 4096u
#define PICO_FLASH_SIZE_BYTES 0x400000u
void flash_range_erase(uint32_t flash_offs, size_t count);
void flash_range_program(uint32_t flash_offs, const uint8_t *data, size_t count);
''', encoding='utf-8')
    (inc_dir / 'hardware' / 'sync.h').write_text('''
#pragma once
#include <stdint.h>
uint32_t save_and_disable_interrupts(void);
void restore_interrupts(uint32_t status);
''', encoding='utf-8')
    (inc_dir / 'hardware' / 'regs' / 'addressmap.h').write_text('''
#pragma once
#include <stdint.h>
extern uint8_t mock_xip_sectors[2][4096];
#define XIP_BASE ((uintptr_t)&mock_xip_sectors[0][0] - (0x400000u - 3u * 4096u))
''', encoding='utf-8')
    (inc_dir / 'pico').mkdir(parents=True)
    (inc_dir / 'pico' / 'platform.h').write_text('''
#pragma once
#define __no_inline_not_in_flash_func(x) x
''', encoding='utf-8')
    (inc_dir / 'pico' / 'stdlib.h').write_text('''
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "pico/platform.h"
''', encoding='utf-8')

    subprocess.run([
        find_gcc(),
        '-mcpu=cortex-m33', '-mthumb', '-mfpu=fpv5-sp-d16', '-mfloat-abi=hard',
        '-O2', '-ffreestanding', '-nostdlib',
        '-Wall', '-Wextra', '-Werror',
        f'-I{inc_dir}', '-Ifirmware/rx-mixer',
        '-Wl,-Ttext=0x10000000,-Tbss=0x20000000,-Tdata=0x20040000,-e,full_m33_suite',
        'firmware/rx-mixer/dsp_core.c',
        'firmware/rx-mixer/rx_usb.c',
        'firmware/rx-mixer/flash_cfg.c',
        'firmware/rx-mixer/hid_queue.c',
        'firmware/rx-mixer/selftest_pack.c',
        str(mem_c),
        '-lgcc', '-o', str(elf_m33)
    ], cwd=root, check=True)

    uc_path = deps / 'boundary-test'
    if uc_path.exists():
        sys.path.insert(0, str(uc_path))

    try:
        import unicorn
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
        from unicorn.arm_const import (
            UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_CPU_ARM_CORTEX_M33
        )
    except ImportError as exc:
        raise RuntimeError(
            'Unicorn is required for Cortex-M33 unit tests. Run .\\scripts\\Setup-Toolchain.ps1 first.'
        ) from exc

    elf = elf_m33.read_bytes()
    entry, phoff = struct.unpack_from('<II', elf, 24)
    phsize, phcount = struct.unpack_from('<HH', elf, 42)
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
    cpu.mem_map(0x10000000, 0x80000)
    cpu.mem_map(0x20000000, 0x80000)
    cpu.mem_map(0xE000E000, 0x2000)
    for i in range(phcount):
        kind, offset, addr, _, size, _, _, _ = struct.unpack_from('<8I', elf, phoff + i * phsize)
        if kind == 1 and size:
            cpu.mem_write(addr, elf[offset:offset + size])
    cpu.reg_write(UC_ARM_REG_SP, 0x2007fff0)
    cpu.reg_write(UC_ARM_REG_LR, 0x1007fff1)
    cpu.emu_start(entry | 1, 0x1007fff0, timeout=30000000, count=100000000)
    assert cpu.reg_read(UC_ARM_REG_PC) == 0x1007fff0, 'Cortex-M33 suite did not return'
    line = cpu.reg_read(UC_ARM_REG_R0)
    assert line == 0, f'Cortex-M33 DSP + Flash suite failed with code {line}'
    uc_ver = getattr(unicorn, '__version__', 'installed')
    engine = f'Unicorn {uc_ver} ARM Cortex-M33 (fpv5-sp-d16 hard-float -O2)'

print(json.dumps({
    'passed': True,
    'arm_emulation_status': 'passed',
    'selftest_failure_line': line,
    'engine': engine,
    'excludes': 'real USB, PIO/DMA hardware, physical QSPI XIP timing and physical I2S DAC'
}))
