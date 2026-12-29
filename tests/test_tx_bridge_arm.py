# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Compile and run ARM unit tests for tx-bridge S2AUD002 + S2MIC001 bidirectional core."""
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

with tempfile.TemporaryDirectory(prefix='biwamasu-tx-core-') as tmp_dir:
    out = pathlib.Path(tmp_dir)
    harness_c = out / 'tx_harness.c'
    elf_path = out / 'tx_test.elf'
    harness_c.write_text('''
#include <stddef.h>
#include "bridge_core.h"
#include "dsp_core.h"

void *memcpy(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;while(n--)*a++=*b++;return d;}
void *memset(void *d,int c,size_t n){unsigned char *a=d;while(n--)*a++=(unsigned char)c;return d;}
void *memmove(void *d,const void *s,size_t n){unsigned char *a=d;const unsigned char *b=s;if(a<b){for(size_t i=0;i<n;i++)a[i]=b[i];}else{while(n){--n;a[n]=b[n];}}return d;}
int memcmp(const void *a,const void *b,size_t n){const unsigned char *x=a,*y=b;while(n--){if(*x!=*y)return *x-*y;++x;++y;}return 0;}
void dsp_lock_irq(uint32_t *s){*s=0;}
void dsp_unlock_irq(uint32_t s){(void)s;}

static bridge_mic_parser_t g_parser;
static bridge_mic_ring_t g_ring;

static void on_pkt(const bridge_mic_pkt_t *p, void *ctx) {
    unsigned *cnt = (unsigned *)ctx;
    (*cnt)++;
    if (p->type == 1u && p->size > 0u) {
        bridge_mic_ring_push_seq_unlocked(&g_ring, p->seq, p->pcm, p->size);
    } else if (p->type == 2u) {
        bridge_mic_ring_note_ctrl_seq_unlocked(&g_ring, p->seq, (p->flags & 2u) != 0u);
    }
    if (p->flags & 2u) {
        g_ring.ended = true;
    }
}

#define CHECK(cond) do { if (!(cond)) return (uint32_t)__LINE__; } while (0)

uint32_t tx_core_selftest(void) {
    volatile uint32_t *cpacr = (volatile uint32_t *)0xE000ED88u;
    *cpacr |= (0xFu << 20);
    __asm volatile ("dsb\\nisb" ::: "memory");

    // 1. IEEE CRC32 check
    const uint8_t vec[] = "123456789";
    CHECK(bridge_crc(vec, 9u) == 0xcbf43926u);

    // 2. Cross-MCU S2MIC001 heartbeat (RX dsp_s2mic_encode -> TX bridge_mic_feed)
    bridge_mic_parser_reset(&g_parser);
    bridge_mic_ring_init(&g_ring);
    g_ring.active = true;

    uint8_t wire[128];
    unsigned hb_len = dsp_s2mic_encode(wire, 2u, BRIDGE_MIC_FLAG_CFG_VALID | BRIDGE_MIC_FLAG_USB_ENABLE, 1u, NULL, 0u);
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
    unsigned a_len = dsp_s2mic_encode(wire, 1u, 1u, 2u, pcm, 96u);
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
        a_len = dsp_s2mic_encode(wire, 1u, 1u, (uint16_t)(10u + k), pcm, 96u);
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

    // 7. Ring drained by normal takes: next poll is a counted underflow (not a silent no-op)
    bridge_mic_ring_init(&g_ring);
    g_ring.active = true;
    for (unsigned k = 0; k < 3u; k++) {
        a_len = dsp_s2mic_encode(wire, 1u, 1u, (uint16_t)(30u + k), pcm, 96u);
        bridge_mic_feed(&g_parser, wire, a_len, on_pkt, &cb_count);
    }
    CHECK(bridge_mic_ring_level(&g_ring) == 144u);
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);   // 49
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);   // 48
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);   // 47 -> ring empty
    CHECK(real_s == 47u && g_ring.underflows == 0u);
    out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
    CHECK(real_s == 0u && out_s == 48u && g_ring.underflows == 1u);

    // 8. bridge_encode clamps an oversize payload to BRIDGE_PCM
    {
        static bridge_pcm_t big;
        memset(&big, 0, sizeof(big));
        big.size = 250u;
        uint8_t enc[256];
        unsigned n = bridge_encode(enc, &big, 1u, 1u, 0u, 0u);
        CHECK(n == (BRIDGE_HEADER + 4u) + BRIDGE_PCM);
    }

    // 9. M-02: Reverse-mic sequence gap concealment & duplicate rejection
    {
        bridge_mic_ring_init(&g_ring);
        g_ring.active = true;
        bridge_mic_ring_push_seq_unlocked(&g_ring, 100u, pcm, 96u);
        CHECK(bridge_mic_ring_level(&g_ring) == 48u && g_ring.seq_errors == 0u);
        // Duplicate/old seq 100 must be dropped
        bridge_mic_ring_push_seq_unlocked(&g_ring, 100u, pcm, 96u);
        CHECK(bridge_mic_ring_level(&g_ring) == 48u && g_ring.seq_errors == 1u);
        // Gap of 1 missing packet (101 dropped, 102 arrives): inserts 48 concealed samples + 48 new = 144 total
        bridge_mic_ring_push_seq_unlocked(&g_ring, 102u, pcm, 96u);
        CHECK(bridge_mic_ring_level(&g_ring) == 144u && g_ring.seq_errors == 2u);
        // Concealed sample at index 48 must decay smoothly toward 0 (not jump straight to 1000)
        CHECK(g_ring.samples[48] < g_ring.samples[47] && g_ring.samples[95] < 100);
    }

    // 10. #8: Stale / duplicate / far-future control packet seq must NOT corrupt active stream expected_seq
    {
        bridge_mic_ring_init(&g_ring);
        g_ring.active = true;
        bridge_mic_ring_push_seq_unlocked(&g_ring, 200u, pcm, 96u);
        CHECK(g_ring.have_seq && g_ring.expected_seq == 201u && bridge_mic_ring_level(&g_ring) == 48u);
        // Stale END control packet (seq 199) must be ignored
        bridge_mic_ring_note_ctrl_seq_unlocked(&g_ring, 199u, true);
        CHECK(g_ring.have_seq && !g_ring.ended && g_ring.expected_seq == 201u);
        // Duplicate control packet (seq 200) must not rewind or skip
        bridge_mic_ring_note_ctrl_seq_unlocked(&g_ring, 200u, false);
        CHECK(g_ring.expected_seq == 201u);
        // Far-ahead non-END control packet (seq 250) must not corrupt expected_seq
        bridge_mic_ring_note_ctrl_seq_unlocked(&g_ring, 250u, false);
        CHECK(g_ring.expected_seq == 201u);
        // Next legitimate audio packet (seq 201) arrives cleanly with zero seq_errors
        bridge_mic_ring_push_seq_unlocked(&g_ring, 201u, pcm, 96u);
        CHECK(g_ring.seq_errors == 0u && bridge_mic_ring_level(&g_ring) == 96u);
        // Legitimate in-window control packet (seq 202, non-END) advances expected_seq to 203
        bridge_mic_ring_note_ctrl_seq_unlocked(&g_ring, 202u, false);
        CHECK(g_ring.expected_seq == 203u);
    }

    // 11. Single-byte UART FE keeps mic_ring & PLC continuity; BE/OE flushes immediately
    {
        bridge_mic_parser_reset(&g_parser);
        bridge_mic_ring_init(&g_ring);
        g_ring.active = true;
        unsigned fe_cbs = 0;
        for (unsigned k = 0; k < 2u; k++) {
            unsigned n = dsp_s2mic_encode(wire, 1u, 1u, (uint16_t)(300u + k), pcm, 96u);
            bridge_mic_feed(&g_parser, wire, n, on_pkt, &fe_cbs);
        }
        CHECK(fe_cbs == 2u && g_parser.locked && bridge_mic_ring_level(&g_ring) == 96u);
        out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
        CHECK(out_s == 48u && real_s == 48u && g_ring.primed && bridge_mic_ring_level(&g_ring) == 48u);

        unsigned corrupted_len = dsp_s2mic_encode(wire, 1u, 1u, 302u, pcm, 96u);
        bridge_mic_feed(&g_parser, wire, 40u, on_pkt, &fe_cbs);
        CHECK(g_parser.used == 40u);
        bridge_mic_on_uart_error_unlocked(&g_parser, &g_ring, 0x0155u);
        CHECK(g_parser.used == 0u && g_parser.locked && g_ring.primed && bridge_mic_ring_level(&g_ring) == 48u);
        bridge_mic_feed(&g_parser, wire + 41u, corrupted_len - 41u, on_pkt, &fe_cbs);
        CHECK(fe_cbs == 2u && bridge_mic_ring_level(&g_ring) == 48u);

        out_s = bridge_mic_ring_packet_unlocked(&g_ring, usb_out, &real_s);
        CHECK(out_s == 47u && real_s == 47u && g_ring.underflows == 0u && bridge_mic_ring_level(&g_ring) == 1u);

        unsigned next_len = dsp_s2mic_encode(wire, 1u, 1u, 303u, pcm, 96u);
        bridge_mic_feed(&g_parser, wire, next_len, on_pkt, &fe_cbs);
        CHECK(fe_cbs == 3u && g_ring.seq_errors == 1u && g_ring.underflows == 0u);
        CHECK(bridge_mic_ring_level(&g_ring) == 97u);

        bridge_mic_on_uart_error_unlocked(&g_parser, &g_ring, 0x0400u);
        CHECK(!g_parser.locked && !g_ring.primed && !g_ring.have_seq && bridge_mic_ring_level(&g_ring) == 0u);

        unsigned p304 = dsp_s2mic_encode(wire, 1u, 1u, 304u, pcm, 96u);
        bridge_mic_feed(&g_parser, wire, p304, on_pkt, &fe_cbs);
        CHECK(g_parser.locked && bridge_mic_ring_level(&g_ring) == 48u);
        bridge_mic_on_uart_error_unlocked(&g_parser, &g_ring, 0x0800u);
        CHECK(!g_parser.locked && !g_ring.have_seq && bridge_mic_ring_level(&g_ring) == 0u);
    }

    return 0;
}
''', encoding='utf-8')

    subprocess.run([
        find_gcc(),
        '-mcpu=cortex-m33', '-mthumb', '-mfpu=fpv5-sp-d16', '-mfloat-abi=hard',
        '-Os', '-ffreestanding', '-fno-builtin', '-nostdlib',
        '-Wall', '-Wextra', '-Werror',
        '-Ifirmware/tx-bridge', '-Ifirmware/rx-mixer',
        '-Wl,-Ttext=0x10000000,-Tbss=0x20000000,-Tdata=0x20040000,-e,tx_core_selftest',
        'firmware/tx-bridge/bridge_core.c',
        'firmware/rx-mixer/dsp_core.c',
        str(harness_c),
        '-lgcc', '-o', str(elf_path)
    ], cwd=root, check=True)

    uc_path = deps / 'boundary-test'
    if uc_path.exists():
        sys.path.insert(0, str(uc_path))
    import unicorn
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
    from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_CPU_ARM_CORTEX_M33

    elf = elf_path.read_bytes()
    entry, phoff = struct.unpack_from('<II', elf, 24)
    phsize, phcount = struct.unpack_from('<HH', elf, 42)
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
    cpu.mem_map(0x10000000, 0x40000)
    cpu.mem_map(0x20000000, 0x80000)
    cpu.mem_map(0xE000E000, 0x2000)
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
