# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Verify Peace float32 biquad math, compile rx-mixer DSP C tests, and run ARM emulation."""
import ctypes
import json
import math
import os
import pathlib
import re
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


def f32(x: float) -> float:
    return struct.unpack('<f', struct.pack('<f', x))[0]


def rbj_biquad_f64(kind: str, fc: float, gdb: float, q: float, fs: float = 48000.0):
    a_amp = 10.0 ** (gdb / 40.0)
    w0 = 2.0 * math.pi * fc / fs
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2.0 * q)
    if kind == 'PK':
        b0, b1, b2 = 1.0 + alpha * a_amp, -2.0 * cw, 1.0 - alpha * a_amp
        a0, a1, a2 = 1.0 + alpha / a_amp, -2.0 * cw, 1.0 - alpha / a_amp
    elif kind == 'LSC':
        sa = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cw + sa)
        b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cw)
        b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cw - sa)
        a0 = (a_amp + 1.0) + (a_amp - 1.0) * cw + sa
        a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cw)
        a2 = (a_amp + 1.0) + (a_amp - 1.0) * cw - sa
    elif kind == 'HSC':
        sa = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cw + sa)
        b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cw)
        b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cw - sa)
        a0 = (a_amp + 1.0) - (a_amp - 1.0) * cw + sa
        a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cw)
        a2 = (a_amp + 1.0) - (a_amp - 1.0) * cw - sa
    else:
        raise ValueError(f'Unsupported filter kind: {kind}')
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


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

peace_path = root / 'presets/sample-peace.txt'
peace_text = peace_path.read_text(encoding='utf-8')
assert 'Device:' not in peace_text and '{' not in peace_text, 'Sample preset must stay device-ID free'
preamp_m = re.search(r'Preamp:\s*([+-]?\d+(?:\.\d+)?)\s*dB', peace_text)
assert preamp_m, 'Missing Preamp in presets/sample-peace.txt'
preamp_db = float(preamp_m.group(1))
assert preamp_db == 0.0, f'Expected 0 dB sample Preamp, got {preamp_db}'
bands_f64 = []
for m in re.finditer(r'Filter\s+\d+:\s+ON\s+(LSC|PK|HSC)\s+Fc\s+([0-9.]+)\s+Hz\s+Gain\s+([+-]?[0-9.]+)\s*dB\s+Q\s+([0-9.]+)', peace_text):
    gain_db = float(m.group(3))
    assert gain_db == 0.0, f'Expected 0 dB sample Gain, got {gain_db}'
    bands_f64.append(rbj_biquad_f64(m.group(1), float(m.group(2)), gain_db, float(m.group(4))))
assert len(bands_f64) == 11, f'Expected 11 Peace filters, found {len(bands_f64)}'


def check_eq_response_err(pre_db: float, coeffs_f64, freqs) -> float:
    coeffs_f32 = [tuple(f32(v) for v in row) for row in coeffs_f64]
    pre_f64 = 10.0 ** (pre_db / 20.0)
    pre_f32 = f32(pre_f64)
    worst_err = 0.0
    for hz in freqs:
        w = 2.0 * math.pi * hz / 48000.0
        e1 = complex(math.cos(-w), math.sin(-w))
        e2 = e1 * e1
        h64 = pre_f64
        h32 = pre_f32
        for b0, b1, b2, a1, a2 in coeffs_f64:
            h64 *= (b0 + b1 * e1 + b2 * e2) / (1.0 + a1 * e1 + a2 * e2)
        for b0, b1, b2, a1, a2 in coeffs_f32:
            h32 *= (b0 + b1 * e1 + b2 * e2) / (1.0 + a1 * e1 + a2 * e2)
        err = abs(20.0 * math.log10(abs(h32)) - 20.0 * math.log10(abs(h64)))
        if err > worst_err:
            worst_err = err
    return worst_err


sample_freqs = (20.0, 60.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 3000.0, 4000.0, 6000.0, 8000.0, 12000.0, 20000.0)
max_err_db = check_eq_response_err(preamp_db, bands_f64, sample_freqs)
synth_bands_f64 = [
    rbj_biquad_f64('LSC', 100.0, -6.0, 0.7071),
    rbj_biquad_f64('PK', 1000.0, 3.0, 1.4142),
    rbj_biquad_f64('HSC', 10000.0, -3.0, 0.7071),
]
synth_err_db = check_eq_response_err(-3.0, synth_bands_f64, sample_freqs)
max_err_db = max(max_err_db, synth_err_db)
assert max_err_db < 0.01, f'EQ float32 response drifted {max_err_db:.5f} dB'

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

void *memcpy(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;while(n--)*a++=*b++;return d;}
void *memset(void *d,int c,size_t n){unsigned char *a=d;while(n--)*a++=c;return d;}
void *memmove(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;if(a<b){for(size_t i=0;i<n;i++)a[i]=b[i];}else{while(n){--n;a[n]=b[n];}}return d;}
int memcmp(const void *a,const void *b,size_t n){const unsigned char *x=a,*y=b;while(n--){if(*x!=*y)return *x-*y;++x;++y;}return 0;}
size_t strlen(const char *s){size_t n=0;while(s[n])n++;return n;}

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

extern int pack_selftest(void);

int full_m33_suite(void) {
    // Enable Cortex-M33 VFP coprocessors CP10 & CP11 before touching float registers
    volatile uint32_t *cpacr = (volatile uint32_t *)0xE000ED88u;
    *cpacr |= (0xFu << 20);
    __asm volatile ("dsb\\nisb" ::: "memory");

    int rc = pack_selftest();
    if (rc != 0) return rc;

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
    static dsp_mixer_t mx;
    dsp_mixer_init(&mx);
    flash_cfg_init_defaults(&st);
    mx.params.master_db_x100 = -2000;
    if (!flash_cfg_save_slot(&st, 0u, &mx)) return 9002; // Sector A, seq=1
    mx.params.master_db_x100 = -1500;
    st.mic_send_enabled = true;
    if (!flash_cfg_save_slot(&st, 1u, &mx)) return 9003; // Sector B, seq=2

    // Now perform Factory Reset All and save -> must write seq=3 to Sector A and win on reboot!
    flash_cfg_reset_all_keep_seq(&st);
    flash_cfg_apply_slot_to_mixer(&st, 0u, &mx, false);
    if (!flash_cfg_save_store(&st)) return 9004;

    static pack_profile_store_t booted;
    if (!flash_cfg_load_store(&booted, &mx)) return 9005;
    if (booted.active_slot != 0u || booted.mic_send_enabled != false || booted.seq != 3u) return 9006;
    if (mx.params.master_db_x100 != DSP_MASTER_DB_DEFAULT_X100) return 9007;

    // 3. Test transactional rollback when Flash readback verification fails
    mx.params.master_db_x100 = -1200;
    mock_corrupt_write = true;
    if (flash_cfg_save_slot(&booted, 0u, &mx)) return 9008;
    mock_corrupt_write = false;
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9009; // Must still report dirty!

    // 4. Test runtime slot switch preserves temporary user_mute_mask (clears only on boot)
    mx.params.user_mute_mask = DSP_MUTE_MASTER | DSP_MUTE_PC;
    flash_cfg_apply_slot_to_mixer(&booted, 2u, &mx, false);
    if (mx.params.user_mute_mask != (DSP_MUTE_MASTER | DSP_MUTE_PC)) return 9010;
    flash_cfg_apply_slot_to_mixer(&booted, 2u, &mx, true);
    if (mx.params.user_mute_mask != 0u) return 9011;

    // 5. P1-02: switching slot in RAM discards unsaved live edits on old slot and marks store dirty
    //    until explicitly persisted (flash_cfg_save_store), after which it is clean and survives reboot.
    flash_cfg_apply_slot_to_mixer(&booted, 0u, &mx, true);
    mx.params.master_db_x100 = -900; // Unsaved edit on Slot 0
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9012;
    flash_cfg_apply_slot_to_mixer(&booted, 3u, &mx, false); // Switch to Slot 3 in RAM (not yet persisted)
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9013; // Active slot differs from saved_active_slot -> dirty
    if (!flash_cfg_save_store(&booted)) return 9014;   // Explicitly persist active_slot = 3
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
    if (!flash_cfg_save_slot_named(&st2, 2u, &mx, NULL)) return 9030;
    if (memcmp(st2.slots[2].name, "Dest", 5) != 0 || st2.active_slot != 2u) return 9031;
    if (!flash_cfg_save_slot_named(&st2, 2u, &mx, "Renamed")) return 9032;
    if (memcmp(st2.slots[2].name, "Renamed", 8) != 0) return 9033;
    if (memcmp(st2.live_name, "Renamed", 8) != 0) return 9034;
    if (memcmp(st2.slots[0].name, "Profile 1", 10) != 0) return 9035;

    // 8. B-07: Invalid destination slot (>= 6, e.g. 6 or 255) must be rejected without touching active slot
    if (flash_cfg_save_slot_named(&st2, 6u, &mx, "BadSlot")) return 9040;
    if (flash_cfg_save_slot_named(&st2, 255u, &mx, "BadSlot2")) return 9041;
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
        float max_abs = 0.0f;
        for (unsigned n = 0; n < 2400u; n++) {
            // Simple 1 kHz square/triangle-ish excitation
            float x = ((n % 48u) < 24u) ? 0.25f : -0.25f;
            float l = x, r = x;
            dsp_eq_process_stereo(&mx.eq, &l, &r);
            float al = l < 0.0f ? -l : l;
            if (n > 1200u && al > max_abs) max_abs = al;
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
        dsp_mixer_set_params(&mx, &mp);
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
        dsp_mixer_set_params(&mx, &mp);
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
        dsp_mixer_set_params(&mx, &mp);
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
        dsp_mixer_set_params(&mx, &mp);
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
        '-Wall', '-Wextra', '-Werror', '-DSELFTEST_STANDALONE',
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
    'eq_max_err_db': round(max_err_db, 6),
    'engine': engine,
    'excludes': 'real USB, PIO/DMA hardware, physical QSPI XIP timing and physical I2S DAC'
}))
