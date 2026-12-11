# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Verify linked ELF descriptors, Core 1 SRAM placement, RP2350 UF2 blocks, and zero PII leaks for rx-mixer."""
import bisect
import pathlib
import re
import struct
import sys

SRAM_LO, SRAM_HI = 0x20000000, 0x20082000
FLASH_LO, FLASH_HI = 0x10000000, 0x10400000


def in_sram(a: int) -> bool:
    return SRAM_LO <= a < SRAM_HI


def in_flash(a: int) -> bool:
    return FLASH_LO <= a < FLASH_HI


elf, uf2 = [pathlib.Path(p).read_bytes() for p in sys.argv[1:3]]
exp_vid = int(sys.argv[3], 16)
exp_pid = int(sys.argv[4], 16)
assert exp_vid != 0 and exp_pid != 0, 'Expected VID/PID must be non-zero'

assert elf[:7] == b'\x7fELF\x01\x01\x01'
off = struct.unpack_from('<I', elf, 32)[0]
width, count = struct.unpack_from('<HH', elf, 46)
sections = [struct.unpack_from('<10I', elf, off + i * width) for i in range(count)]
symbols = {}
symbol_addrs = {}
funcs = []  # (addr, size, name) of SRAM-resident functions
maps = []   # ARM mapping symbols: ($t = code, $d = literal pool / data)
for s in sections:
    if s[1] != 2:
        continue
    st = sections[s[6]]
    names = elf[st[4]:st[4] + st[5]]
    for p in range(s[4], s[4] + s[5], s[9]):
        name, addr, n, info, _, ndx = struct.unpack_from('<IIIBBH', elf, p)
        if ndx >= len(sections):
            continue
        label = names[name:names.find(b'\0', name)].decode(errors='replace')
        symbol_addrs[label] = addr & ~1
        sec = sections[ndx]
        start = sec[4] + addr - sec[3]
        symbols[label] = elf[start:start + n]
        if label.startswith('$') and len(label) >= 2 and label[1] in 'td':
            maps.append((addr & ~1, label[1]))
        elif (info & 0xf) == 2 and n and in_sram(addr):
            funcs.append((addr & ~1, n, label))

dev = symbols['pack_device_descriptor']
cfg = symbols['pack_configuration_descriptor']
assert struct.unpack_from('<HH', dev, 8) == (exp_vid, exp_pid), 'Unexpected VID:PID in rx-mixer ELF'
assert dev[4:7] == bytes((0xef, 2, 1)), 'Device must advertise IAD misc class'
assert len(cfg) == struct.unpack_from('<H', cfg, 2)[0] == 416 and cfg[4] == 6

desc = []
i = 0
while i < len(cfg):
    n = cfg[i]
    assert n >= 2 and i + n <= len(cfg)
    desc.append(cfg[i:i + n])
    i += n

interfaces = [x for x in desc if x[1] == 4]
assert [tuple(x[2:5]) for x in interfaces] == [
    (0, 0, 0),
    (1, 0, 0),
    (1, 1, 1),
    (2, 0, 0),
    (2, 1, 1),
    (3, 0, 0),
    (4, 0, 0),
    (4, 1, 1),
    (5, 0, 1),
], f'Unexpected RX interface layout: {[tuple(x[2:5]) for x in interfaces]}'
assert interfaces[-1][8] == 0, f'HID iInterface must be 0 so WebHID uses Device iProduct, got {interfaces[-1][8]}'
assert symbols['hid_report_desc'][:5] == bytes((0x06, 0x42, 0xff, 0x09, 0x02)), 'Unexpected RX HID usage page/usage'

cs = [x for x in desc if x[1] == 0x24]
clk_ids = [x[3] for x in cs if x[2] == 10]
fu_ids = [x[3] for x in cs if x[2] == 6]
assert clk_ids == [0x04, 0x14, 0x24]
assert fu_ids == [0x02, 0x13, 0x22]

eps = [x for x in desc if x[1] == 5]
assert len(eps) == 4
assert eps[0][:7] == bytes((7, 5, 0x01, 0x09, 196, 0, 1))
assert eps[1][:7] == bytes((7, 5, 0x81, 0x05, 196, 0, 1))
assert eps[2][:7] == bytes((7, 5, 0x02, 0x09, 196, 0, 1))
assert eps[3][2] == 0x82 and eps[3][3] == 0x03

assert 'cyw43_arch_init' not in symbols, 'Must target non-wireless Pico 2 H'
assert 'uart_init' in symbols and 'pio_sm_init' in symbols and 'flash_range_program' in symbols
assert len(symbols['uart_ring']) == 8192 and 'pack_selftest_run' in symbols

# Core 1 runs the DSP from SRAM while Core 0 erases Flash with XIP detached. Verify (a) the entry points live in
# SRAM and (b) everything reachable from the real-time path (IRQ handler -> renderer -> lock helpers, following
# calls, tail branches, linker veneers and literal pools) never touches Flash and has no indirect calls.
sram_secs = [(s[3], elf[s[4]:s[4] + s[5]]) for s in sections
             if s[1] == 1 and (s[2] & 2) and in_sram(s[3]) and s[5]]
funcs.sort()
maps.sort()
func_starts = [f[0] for f in funcs]
map_addrs = [m[0] for m in maps]
assert maps, 'ELF has no ARM mapping symbols ($t/$d); cannot separate literal pools from code'


def read_sram(addr: int, n: int):
    for base, data in sram_secs:
        if base <= addr and addr + n <= base + len(data):
            return data[addr - base:addr - base + n]
    return None


def func_at(addr: int):
    i = bisect.bisect_right(func_starts, addr) - 1
    if i >= 0 and funcs[i][0] <= addr < funcs[i][0] + funcs[i][1]:
        return funcs[i]
    return None


def is_data(addr: int) -> bool:
    i = bisect.bisect_right(map_addrs, addr) - 1
    return i >= 0 and maps[i][1] == 'd'


def check_literal(fname: str, pos: int, lit: int, check_value: bool) -> None:
    where = f'{fname}+0x{pos:x}'
    assert not in_flash(lit), f'XIP hazard: {where} loads a literal located in Flash (0x{lit:08x})'
    word = read_sram(lit, 4)
    assert word is not None, f'XIP hazard: {where} loads a literal outside SRAM images (0x{lit:08x})'
    if check_value:
        value = struct.unpack('<I', word)[0]
        assert not in_flash(value), f'XIP hazard: {where} literal pool holds Flash address 0x{value:08x}'


def follow(fname: str, pos: int, cur, target: int, queue: list) -> None:
    where = f'{fname}+0x{pos:x}'
    target &= ~1
    assert not in_flash(target), f'XIP hazard: {where} branches to Flash address 0x{target:08x}'
    if cur[0] <= target < cur[0] + cur[1]:
        return
    callee = func_at(target)
    assert callee is not None, f'{where} branches to 0x{target:08x} which is not a known SRAM function'
    queue.append(callee)


def scan_function(fn, queue: list) -> None:
    fstart, fsize, fname = fn
    code = read_sram(fstart, fsize)
    assert code is not None, f'Cannot read SRAM image of {fname}'
    is_veneer = 'veneer' in fname
    pos = 0
    while pos + 2 <= fsize:
        a = fstart + pos
        if is_data(a):
            pos += 2
            continue
        hw1 = struct.unpack_from('<H', code, pos)[0]
        if (hw1 >> 11) in (0x1d, 0x1e, 0x1f):
            if pos + 4 > fsize:
                break
            hw2 = struct.unpack_from('<H', code, pos + 2)[0]
            base = (a + 4) & ~3
            if (hw1 & 0xf800) == 0xf000 and (hw2 & 0x8000):
                s = (hw1 >> 10) & 1
                j1 = (hw2 >> 13) & 1
                j2 = (hw2 >> 11) & 1
                imm11 = hw2 & 0x7ff
                imm = None
                if (hw2 & 0x5000) == 0:  # B<cond>.W (T3); cond 0b111x encodes MSR/MRS/barriers, not a branch
                    if ((hw1 >> 6) & 0xf) < 0xe:
                        imm = (s << 20) | (j2 << 19) | (j1 << 18) | ((hw1 & 0x3f) << 12) | (imm11 << 1)
                        if imm & (1 << 20):
                            imm -= 1 << 21
                elif hw2 & 0x1000:  # BL (T1) or B.W (T4)
                    i1 = (~(j1 ^ s)) & 1
                    i2 = (~(j2 ^ s)) & 1
                    imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3ff) << 12) | (imm11 << 1)
                    if imm & (1 << 24):
                        imm -= 1 << 25
                if imm is not None:
                    follow(fname, pos, fn, (a + 4 + imm) & 0xffffffff, queue)
            elif (hw1 & 0xff7f) == 0xf85f:  # LDR.W Rt, [PC, #+/-imm12] (also veneer 'ldr.w pc, [pc]')
                lit = base + (hw2 & 0xfff) if (hw1 >> 7) & 1 else base - (hw2 & 0xfff)
                check_literal(fname, pos, lit, True)
            elif (hw1 & 0xff3f) == 0xed1f:  # VLDR Sd/Dd, [PC, #+/-imm8*4]
                lit = base + (hw2 & 0xff) * 4 if (hw1 >> 7) & 1 else base - (hw2 & 0xff) * 4
                check_literal(fname, pos, lit, False)
            pos += 4
        else:
            if (hw1 & 0xf800) == 0x4800:  # LDR Rt, [PC, #imm8*4]
                check_literal(fname, pos, base16(a) + (hw1 & 0xff) * 4, True)
            elif (hw1 & 0xff80) == 0x4780:
                raise AssertionError(f'Indirect call (BLX Rm) in real-time path: {fname}+0x{pos:x}')
            elif (hw1 & 0xff87) == 0x4700 and hw1 != 0x4770 and not is_veneer:
                raise AssertionError(f'Indirect branch (BX Rm) in real-time path: {fname}+0x{pos:x}')
            pos += 2


def base16(a: int) -> int:
    return (a + 4) & ~3


for sram_fn in ('core1_entry', 'i2s_dma_irq0_handler', 'dsp_render_i2s_block', 'dsp_lock_irq', 'dsp_unlock_irq'):
    assert sram_fn in symbol_addrs, f'Missing symbol {sram_fn}'
    addr = symbol_addrs[sram_fn]
    assert in_sram(addr), f'{sram_fn} must reside in SRAM, found at 0x{addr:08x}'
    assert len(symbols[sram_fn]) > 0, f'Empty code body for {sram_fn}'

rt_queue = []
for root in ('i2s_dma_irq0_handler', 'dsp_render_i2s_block', 'dsp_lock_irq', 'dsp_unlock_irq'):
    f = func_at(symbol_addrs[root])
    assert f is not None, f'No SRAM function symbol covers {root}'
    rt_queue.append(f)
rt_seen = {}
while rt_queue:
    cur = rt_queue.pop()
    if cur[0] in rt_seen:
        continue
    rt_seen[cur[0]] = cur[2]
    scan_function(cur, rt_queue)
assert len(rt_seen) >= 4, 'Real-time call graph walk visited too few functions'

# Verify binary stays well below the 0x3FD000 profile journal sectors
assert symbol_addrs['__flash_binary_end'] <= 0x103c0000

assert len(uf2) % 512 == 0
memory = {}
blocks = []
for p in range(0, len(uf2), 512):
    b = uf2[p:p + 512]
    m0, m1, flags, addr, n, idx, total, family = struct.unpack_from('<8I', b)
    assert (m0, m1) == (0x0a324655, 0x9e5d5157) and struct.unpack_from('<I', b, 508)[0] == 0x0ab16f30
    if flags == 0xa000:
        assert family == 0xe48bff57 and addr == 0x10ffff00
        continue
    assert flags == 0x2000 and family == 0xe48bff59 and n == 256
    assert 0x10000000 <= addr < 0x103fd000 and addr % 256 == 0 and addr not in memory
    memory[addr] = b[32:288]
    blocks.append((idx, total))

assert blocks == [(k, len(blocks)) for k in range(len(blocks))]
payload = b''.join(memory[k] for k in sorted(memory))
assert dev in payload, 'Device descriptor (with expected VID:PID) missing from rx-mixer UF2'
assert cfg in payload, 'Configuration descriptor missing from rx-mixer UF2'
assert b'Biwamasu Mixer HID' not in payload, 'Legacy Biwamasu Mixer HID string must not appear in rx-mixer UF2'

for s in re.findall(rb'[ -~]{4,}', payload):
    low = s.decode('ascii', 'ignore').lower()
    for bad in ('users\\', 'users/', ':\\users', ':/users', '/home/', 'desktop-', 'laptop-', 'c:/', 'c:\\', 's:/', 'r:/', 't:/'):
        assert bad not in low, f'Unexpected string leak in UF2 payload: {s!r}'

print(f'PASS: rx-mixer VID=0x{exp_vid:04x} PID=0x{exp_pid:04x}, Dual-UAC2+HID 416B, Core1 SRAM verified ({len(rt_seen)} real-time functions walked, no Flash refs), {len(blocks)} RP2350 UF2 blocks, 0 leaks')
