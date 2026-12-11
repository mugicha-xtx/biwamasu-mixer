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

void *memcpy(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;while(n--)*a++=*b++;return d;}
void *memset(void *d,int c,size_t n){unsigned char *a=d;while(n--)*a++=c;return d;}
void *memmove(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;if(a<b){for(size_t i=0;i<n;i++)a[i]=b[i];}else{while(n){--n;a[n]=b[n];}}return d;}
int memcmp(const void *a,const void *b,size_t n){const unsigned char *x=a,*y=b;while(n--){if(*x!=*y)return *x-*y;++x;++y;}return 0;}
size_t strlen(const char *s){size_t n=0;while(s[n])n++;return n;}

uint8_t mock_xip_sectors[2][4096];
bool mock_corrupt_write = false;

uint32_t save_and_disable_interrupts(void){return 0;}
void restore_interrupts(uint32_t s){(void)s;}

static uint8_t *sector_ptr(uint32_t off) {
    if (off == (0x400000u - 3u * 4096u)) return mock_xip_sectors[0];
    if (off == (0x400000u - 2u * 4096u)) return mock_xip_sectors[1];
    return NULL;
}
void flash_range_erase(uint32_t off, size_t count) {
    uint8_t *p = sector_ptr(off);
    if (p && count == 4096u) memset(p, 0xff, 4096u);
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

    // 5. Test slot switch auto-persistence: switching slot discards unsaved live edits on old slot
    //    while persisting the newly selected active_slot across power cycle (flash_cfg_load_store)
    flash_cfg_apply_slot_to_mixer(&booted, 0u, &mx, true);
    mx.params.master_db_x100 = -900; // Unsaved edit on Slot 0
    if (!flash_cfg_is_dirty(&booted, &mx)) return 9012;
    flash_cfg_apply_slot_to_mixer(&booted, 3u, &mx, false); // Switch to Slot 3 (Profile 4)
    if (flash_cfg_is_dirty(&booted, &mx)) return 9013; // Must be clean after switching
    if (!flash_cfg_save_store(&booted)) return 9014;   // Persist active_slot = 3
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
