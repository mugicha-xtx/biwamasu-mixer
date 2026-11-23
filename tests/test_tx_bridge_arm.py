# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Compile and run ARM unit tests for tx-bridge S2AUD002 + S2MIC001 bidirectional core."""
import ctypes
import json
import os
import pathlib
import struct
import subprocess
import sys
import tempfile


def ascii_path(p: pathlib.Path) -> pathlib.Path:
    s = str(p.resolve())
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

with tempfile.TemporaryDirectory(prefix='biwamasu-tx-core-') as tmp_dir:
    out = pathlib.Path(tmp_dir)
    harness_c = out / 'tx_harness.c'
    elf_path = out / 'tx_test.elf'
    harness_c.write_text('''
#include <stddef.h>
#include "bridge_core.h"

void *memcpy(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;while(n--)*a++=*b++;return d;}
void *memset(void *d,int c,size_t n){unsigned char *a=d;while(n--)*a++=(unsigned char)c;return d;}
void *memmove(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;if(a<b){for(size_t i=0;i<n;i++)a[i]=b[i];}else{while(n){--n;a[n]=b[n];}}return d;}
int memcmp(const void *a,const void *b,size_t n){const unsigned char *x=a,*y=b;while(n--){if(*x!=*y)return *x-*y;++x;++y;}return 0;}

static bridge_mic_parser_t g_parser;
static bridge_mic_ring_t g_ring;

static void on_pkt(const bridge_mic_pkt_t *p, void *ctx) {
    unsigned *cnt = (unsigned *)ctx;
    (*cnt)++;
    if (p->type == 1u) {
        bridge_mic_ring_push_unlocked(&g_ring, p->pcm, p->size);
    }
    if (p->flags & 2u) {
        g_ring.ended = true;
    }
}

#define CHECK(cond) do { if (!(cond)) return (uint32_t)__LINE__; } while (0)

uint32_t tx_core_selftest(void) {
    // 1. IEEE CRC32 check
    const uint8_t vec[] = "123456789";
    CHECK(bridge_crc(vec, 9u) == 0xcbf43926u);

    // 2. Heartbeat packet (20 bytes total, zero PCM)
    bridge_mic_parser_reset(&g_parser);
    bridge_mic_ring_init(&g_ring);
    g_ring.active = true;

    uint8_t wire[128];
    unsigned hb_len = bridge_mic_encode(wire, 2u, BRIDGE_MIC_FLAG_CFG_VALID | BRIDGE_MIC_FLAG_USB_ENABLE, 1u, NULL, 0u);
    CHECK(hb_len == 20u);
    unsigned cb_count = 0;
    bridge_mic_feed(&g_parser, wire, hb_len, on_pkt, &cb_count);
    CHECK(cb_count == 1u && g_parser.heartbeats == 1u && g_parser.locked);
    CHECK(bridge_mic_ring_level(&g_ring) == 0u);

    // 3. Corrupted CRC must be rejected without pushing garbage samples
    uint8_t pcm[96];
    for (unsigned i = 0; i < 48u; i++) {
        int16_t s = (int16_t)(1000 + (int)i);
        pcm[i * 2u] = (uint8_t)s;
        pcm[i * 2u + 1u] = (uint8_t)((uint16_t)s >> 8);
    }
    unsigned a_len = bridge_mic_encode(wire, 1u, 1u, 2u, pcm, 96u);
    CHECK(a_len == 116u);
    wire[25] ^= 0x55u;
    bridge_mic_feed(&g_parser, wire, a_len, on_pkt, &cb_count);
    CHECK(cb_count == 1u && g_parser.crc_errors == 1u);
    CHECK(bridge_mic_ring_level(&g_ring) == 0u);

    // 4. Unprimed ring emits 48 samples of clean silence
    uint8_t usb_out[100];
    unsigned real_s = 99u;
    unsigned out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
    CHECK(out_s == 48u && real_s == 0u);
    for (unsigned i = 0; i < 96u; i++) CHECK(usb_out[i] == 0u);

    // 5. Feed 3 valid 48-sample mono packets (144 samples > 96 prime) -> adaptive 49-sample output
    for (unsigned k = 0; k < 3u; k++) {
        a_len = bridge_mic_encode(wire, 1u, 1u, (uint16_t)(10u + k), pcm, 96u);
        bridge_mic_feed(&g_parser, wire, a_len, on_pkt, &cb_count);
    }
    CHECK(g_parser.audio_pkts == 3u);
    CHECK(bridge_mic_ring_level(&g_ring) == 144u);
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
    CHECK(out_s == 49u && real_s == 49u);
    int16_t first = (int16_t)((uint16_t)usb_out[0] | ((uint16_t)usb_out[1] << 8));
    CHECK(first == 1000);

    // 6. UAC1 Feature Unit -6.0 dB attenuation and mute check
    bridge_mic_ring_set_vol_q8_unlocked(&g_ring, 0u, -1536);
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
    CHECK(out_s == 48u && real_s == 48u);
    int16_t att = (int16_t)((uint16_t)usb_out[0] | ((uint16_t)usb_out[1] << 8));
    CHECK(att >= 500 && att <= 503); // 1001 * 0.501187 ~= 502

    bridge_mic_ring_set_mute_unlocked(&g_ring, 0u, true);
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
    CHECK(out_s == 47u && real_s == 47u);
    for (unsigned i = 0; i < 94u; i++) CHECK(usb_out[i] == 0u);

    return 0;
}
''', encoding='utf-8')

    subprocess.run([
        str(deps / 'bin/arm-none-eabi-gcc.exe'),
        '-mcpu=cortex-m33', '-mfloat-abi=soft', '-mthumb', '-Os', '-ffreestanding', '-fno-builtin', '-nostdlib',
        '-Wall', '-Wextra', '-Werror',
        '-Ifirmware/tx-bridge',
        '-Wl,-Ttext=0x10000000,-Tbss=0x20000000,-Tdata=0x20040000,-e,tx_core_selftest',
        'firmware/tx-bridge/bridge_core.c',
        str(harness_c),
        '-lgcc', '-o', str(elf_path)
    ], cwd=root, check=True)

    uc_path = deps / 'boundary-test'
    if uc_path.exists():
        sys.path.insert(0, str(uc_path))
    import unicorn
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
    from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0

    elf = elf_path.read_bytes()
    entry, phoff = struct.unpack_from('<II', elf, 24)
    phsize, phcount = struct.unpack_from('<HH', elf, 42)
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.mem_map(0x10000000, 0x40000)
    cpu.mem_map(0x20000000, 0x80000)
    for i in range(phcount):
        kind, offset, addr, _, size, _, _, _ = struct.unpack_from('<8I', elf, phoff + i * phsize)
        if kind == 1 and size:
            cpu.mem_write(addr, elf[offset:offset + size])
    cpu.reg_write(UC_ARM_REG_SP, 0x2007fff0)
    cpu.reg_write(UC_ARM_REG_LR, 0x1003fff1)
    cpu.emu_start(entry | 1, 0x1003fff0, timeout=10000000, count=20000000)
    assert cpu.reg_read(UC_ARM_REG_PC) == 0x1003fff0
    line = cpu.reg_read(UC_ARM_REG_R0)
    assert line == 0, f'tx_core_selftest failed at line {line}'

print(json.dumps({'tx_core_arm_test': 'passed'}))
