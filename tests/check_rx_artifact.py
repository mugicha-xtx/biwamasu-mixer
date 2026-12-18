# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Verify linked ELF descriptors, Core 1 SRAM placement, RP2350 UF2 blocks, and zero PII leaks for rx-mixer."""
import bisect
import pathlib
import re
import struct
import sys

SRAM_LO, SRAM_HI = 0x20000000, 0x20082000
# #20: Cover the entire RP2350 XIP address space including cached, uncached, and untranslated aliases.
XIP_LO, XIP_HI = 0x10000000, 0x20000000


def in_sram(a: int) -> bool:
    return SRAM_LO <= a < SRAM_HI


def in_xip(a: int) -> bool:
    return XIP_LO <= a < XIP_HI


def base16(a: int) -> int:
    return (a + 4) & ~3


def decode_mov_imm16(hw1: int, hw2: int) -> tuple[int, int]:
    """Decode Thumb-2 MOVW / MOVT (T3/T1) into (rd, imm16)."""
    imm4 = hw1 & 0xf
    i_bit = (hw1 >> 10) & 1
    imm3 = (hw2 >> 12) & 0x7
    rd = (hw2 >> 8) & 0xf
    imm8 = hw2 & 0xff
    imm16 = (imm4 << 12) | (i_bit << 11) | (imm3 << 8) | imm8
    return rd, imm16


def scan_sram_function(fn, read_sram, func_at, is_data, queue: list) -> None:
    """Walk all Thumb/Thumb-2 instructions in an SRAM function and reject any XIP access or unknown branch."""
    fstart, fsize, fname = fn
    code = read_sram(fstart, fsize)
    assert code is not None, f'Cannot read SRAM image of {fname}'
    is_veneer = 'veneer' in fname

    def check_literal(pos: int, lit: int, check_value: bool) -> int:
        where = f'{fname}+0x{pos:x}'
        assert not in_xip(lit), f'XIP hazard: {where} loads a literal located in XIP Flash (0x{lit:08x})'
        word = read_sram(lit, 4)
        assert word is not None, f'XIP hazard: {where} loads a literal outside SRAM images (0x{lit:08x})'
        value = struct.unpack('<I', word)[0]
        if check_value:
            assert not in_xip(value), f'XIP hazard: {where} literal pool holds XIP address 0x{value:08x}'
        return value

    def follow(pos: int, target: int) -> None:
        where = f'{fname}+0x{pos:x}'
        target &= ~1
        assert not in_xip(target), f'XIP hazard: {where} branches to XIP address 0x{target:08x}'
        if fstart <= target < fstart + fsize:
            return
        callee = func_at(target)
        assert callee is not None, f'{where} branches to 0x{target:08x} which is not a known SRAM function'
        queue.append(callee)

    reg_movw = {}
    reg_full = {}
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
            where = f'{fname}+0x{pos:x}'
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
                    follow(pos, (a + 4 + imm) & 0xffffffff)
            elif (hw1 & 0xfbf0) == 0xf240 and (hw2 & 0x8000) == 0:  # MOVW Rd, #imm16
                rd, imm16 = decode_mov_imm16(hw1, hw2)
                reg_movw[rd] = imm16
                reg_full[rd] = imm16
            elif (hw1 & 0xfbf0) == 0xf2c0 and (hw2 & 0x8000) == 0:  # MOVT Rd, #imm16
                rd, imm16 = decode_mov_imm16(hw1, hw2)
                full = (imm16 << 16) | reg_movw.get(rd, 0)
                reg_full[rd] = full
                assert not in_xip(full), f'XIP hazard: {where} MOVW/MOVT constructs XIP address 0x{full:08x} in r{rd}'
            elif (hw1 & 0xfbff) in (0xf20f, 0xf2af) and (hw2 & 0x8000) == 0:  # ADR.W (T2/T3)
                i_bit = (hw1 >> 10) & 1
                imm3 = (hw2 >> 12) & 0x7
                imm8 = hw2 & 0xff
                imm12 = (i_bit << 11) | (imm3 << 8) | imm8
                is_sub = (hw1 & 0x00a0) == 0x00a0
                target = (base - imm12) & 0xffffffff if is_sub else (base + imm12) & 0xffffffff
                assert not in_xip(target), f'XIP hazard: {where} ADR.W references XIP address 0x{target:08x}'
            elif (hw1 & 0xff7f) == 0xe95f:  # LDRD Rt, Rt2, [PC, #+/-imm8*4]
                lit = base + (hw2 & 0xff) * 4 if (hw1 >> 7) & 1 else base - (hw2 & 0xff) * 4
                check_literal(pos, lit, True)
                check_literal(pos, lit + 4, True)
            elif (hw1 & 0xff7f) == 0xf85f:  # LDR.W Rt, [PC, #+/-imm12] (including veneer 'ldr.w pc, [pc]')
                lit = base + (hw2 & 0xfff) if (hw1 >> 7) & 1 else base - (hw2 & 0xfff)
                val = check_literal(pos, lit, True)
                rt = (hw2 >> 12) & 0xf
                if rt == 15:  # Direct PC load (e.g. linker veneer): follow destination into call graph
                    follow(pos, val)
            elif (hw1 & 0xff3f) == 0xed1f:  # VLDR Sd/Dd, [PC, #+/-imm8*4]
                lit = base + (hw2 & 0xff) * 4 if (hw1 >> 7) & 1 else base - (hw2 & 0xff) * 4
                check_literal(pos, lit, False)
            pos += 4
        else:
            where = f'{fname}+0x{pos:x}'
            if (hw1 & 0xf800) == 0x4800:  # LDR Rt, [PC, #imm8*4]
                check_literal(pos, base16(a) + (hw1 & 0xff) * 4, True)
            elif (hw1 & 0xf800) == 0xa000:  # ADR Rd, [PC, #imm8*4]
                target = (base16(a) + ((hw1 & 0xff) << 2)) & 0xffffffff
                assert not in_xip(target), f'XIP hazard: {where} ADR references XIP address 0x{target:08x}'
            elif (hw1 & 0xf800) == 0xe000:  # 16-bit B.N (T2)
                imm = (hw1 & 0x7ff) << 1
                if imm & 0x800:
                    imm -= 0x1000
                follow(pos, (a + 4 + imm) & 0xffffffff)
            elif (hw1 & 0xf000) == 0xd000 and ((hw1 >> 8) & 0xf) < 0xe:  # 16-bit B<cond>.N (T1)
                imm = (hw1 & 0xff) << 1
                if imm & 0x100:
                    imm -= 0x200
                follow(pos, (a + 4 + imm) & 0xffffffff)
            elif (hw1 & 0xf500) == 0xb100:  # 16-bit CBZ / CBNZ
                imm = (((hw1 >> 9) & 1) << 6) | (((hw1 >> 3) & 0x1f) << 1)
                follow(pos, (a + 4 + imm) & 0xffffffff)
            elif (hw1 & 0xff80) == 0x4780:
                raise AssertionError(f'Indirect call (BLX Rm) in real-time path: {where}')
            elif (hw1 & 0xff87) == 0x4700 and hw1 != 0x4770:
                rm = (hw1 >> 3) & 0xf
                if is_veneer and rm in reg_full:
                    follow(pos, reg_full[rm])
                else:
                    raise AssertionError(f'Indirect branch (BX r{rm}) in real-time path: {where}')
            pos += 2


def _import_unicorn():
    import os
    here = pathlib.Path(__file__).resolve()
    candidates = []
    if os.environ.get('BRIDGE_DEPS_DIR'):
        candidates.append(pathlib.Path(os.environ['BRIDGE_DEPS_DIR']) / 'boundary-test')
    for parent in here.parents:
        candidates.append(parent / '.deps' / 'boundary-test')
    for cand in candidates:
        if cand.is_dir() and str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
    import unicorn
    return unicorn


def verify_xip_unmapped_rejects_code(code_bytes: bytes) -> None:
    """Self-test helper: verify that dynamic XIP reads (e.g. movs+lsls+ldr) fault when XIP is unmapped."""
    unicorn = _import_unicorn()
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UcError
    from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_CPU_ARM_CORTEX_M33

    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
    cpu.mem_map(SRAM_LO, 0x82000)
    cpu.mem_map(0xE000E000, 0x2000)
    entry = 0x20001000
    trap = 0x20081FF0
    cpu.mem_write(entry, code_bytes)
    cpu.reg_write(UC_ARM_REG_SP, 0x20081F00)
    cpu.reg_write(UC_ARM_REG_LR, trap | 1)
    try:
        cpu.emu_start(entry | 1, trap, timeout=2000000, count=10000)
    except UcError:
        return
    raise AssertionError('Unicorn XIP-unmapped check failed to fault on dynamic XIP read')


def verify_elf_sram_rt_no_xip_unicorn(elf: bytes, symbol_addrs: dict) -> int:
    """Execute linked rx-mixer real-time renderer in Unicorn with XIP (0x10000000..0x1FFFFFFF) completely unmapped."""
    unicorn = _import_unicorn()
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
    from unicorn.arm_const import (
        UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
        UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_CPU_ARM_CORTEX_M33
    )

    phoff = struct.unpack_from('<I', elf, 28)[0]
    phentsize, phnum = struct.unpack_from('<HH', elf, 42)
    phdrs = [struct.unpack_from('<8I', elf, phoff + i * phentsize) for i in range(phnum)]

    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
    # Phase 1: map Flash + SRAM to initialize real `mixer` state via linked Flash setup functions.
    cpu.mem_map(0x10000000, 0x80000)
    cpu.mem_map(SRAM_LO, 0x82000)
    cpu.mem_map(0xE000E000, 0x2000)
    # Enable FPU CP10/CP11 (CPACR at 0xE000ED88)
    cpu.mem_write(0xE000ED88, struct.pack('<I', 0x00F00000))

    for p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, _, _ in phdrs:
        if p_type != 1 or p_filesz == 0:
            continue
        if in_xip(p_vaddr):
            cpu.mem_write(p_vaddr, elf[p_offset:p_offset + p_filesz])
        elif in_sram(p_vaddr):
            cpu.mem_write(p_vaddr, elf[p_offset:p_offset + p_filesz])
            if in_xip(p_paddr):
                cpu.mem_write(p_paddr, elf[p_offset:p_offset + p_filesz])

    trap = 0x20081FF0
    sp_top = 0x20081E00
    out_buf = 0x20081C00
    pcm_buf = 0x20081A00

    # Prepare 48 stereo frames of non-zero sine-like PCM in SRAM
    pcm_bytes = bytearray(192)
    for k in range(48):
        v = int(6000 * ((k % 12) - 6) / 6)
        struct.pack_into('<hh', pcm_bytes, k * 4, v, -v)
    cpu.mem_write(pcm_buf, bytes(pcm_bytes))

    def call_fn(name: str, r0: int = 0, r1: int = 0, r2: int = 0, max_steps: int = 2000000) -> None:
        assert name in symbol_addrs, f'Missing symbol {name} for Unicorn XIP-isolation test'
        cpu.reg_write(UC_ARM_REG_SP, sp_top)
        cpu.reg_write(UC_ARM_REG_LR, trap | 1)
        cpu.reg_write(UC_ARM_REG_R0, r0)
        cpu.reg_write(UC_ARM_REG_R1, r1)
        cpu.reg_write(UC_ARM_REG_R2, r2)
        try:
            cpu.emu_start(symbol_addrs[name] | 1, trap, timeout=10000000, count=max_steps)
        except Exception as exc:
            pc = cpu.reg_read(UC_ARM_REG_PC)
            raise AssertionError(f'Unicorn fault in {name} at PC=0x{pc:08x}: {exc}') from exc
        assert cpu.reg_read(UC_ARM_REG_PC) == trap, f'{name} did not return cleanly in Unicorn'

    # Avoid Flash functions that invoke RP2350 double coprocessor (DCP CP4) instructions not modeled in Unicorn;
    # BSS zero-initialized `mixer` + float-only setup exercises crossfade, SW/PC paths, test tone, meters & limiter.
    mixer_addr = symbol_addrs['mixer']
    call_fn('dsp_sw_set_active', mixer_addr, 1)
    call_fn('dsp_pc_set_active', mixer_addr, 1)
    for _ in range(4):
        call_fn('dsp_sw_push_s16le', mixer_addr, pcm_buf, 48)
        call_fn('dsp_pc_push_s16le', mixer_addr, pcm_buf, 48)
    call_fn('dsp_mixer_set_test_tone', mixer_addr, 1)
    # Trigger EQ bank crossfade (cur_cfg.enabled=0 -> staged_cfg.enabled=1) so crossfade + steady EQ paths run.
    call_fn('dsp_mixer_set_eq_enabled', mixer_addr, 1)

    # Phase 2: UNMAP ALL XIP Flash so ANY fetch or data load from 0x10000000..0x1FFFFFFF faults immediately.
    cpu.mem_unmap(0x10000000, 0x80000)
    blocks_run = 16  # 16 * 32 = 512 samples (> 384-sample crossfade + steady EQ blocks)
    for _ in range(blocks_run):
        call_fn('dsp_render_i2s_block', mixer_addr, out_buf, 32)
    return blocks_run


def main() -> None:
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
    symbol_sizes = {}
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
            symbol_sizes[label] = n
            sec = sections[ndx]
            if sec[1] == 8:  # SHT_NOBITS (.bss): no file bytes, rely on st_size
                symbols[label] = b''
            else:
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
    assert symbol_sizes.get('uart_ring', 0) == 8192 and 'pack_selftest_run' in symbols

    # Core 1 runs the DSP from SRAM while Core 0 erases Flash with XIP detached. Verify (a) the entry points live in
    # SRAM and (b) everything reachable from the real-time path (IRQ handler -> renderer -> lock helpers, following
    # calls, tail branches, linker veneers and literal pools) never touches any XIP alias and has no indirect calls.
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
        idx = bisect.bisect_right(func_starts, addr) - 1
        if idx >= 0 and funcs[idx][0] <= addr < funcs[idx][0] + funcs[idx][1]:
            return funcs[idx]
        return None

    def is_data(addr: int) -> bool:
        idx = bisect.bisect_right(map_addrs, addr) - 1
        return idx >= 0 and maps[idx][1] == 'd'

    for sram_fn in ('core1_entry', 'i2s_dma_irq0_handler', 'dsp_render_i2s_block', 'dsp_lock_irq', 'dsp_unlock_irq'):
        assert sram_fn in symbol_addrs, f'Missing symbol {sram_fn}'
        addr = symbol_addrs[sram_fn]
        assert in_sram(addr), f'{sram_fn} must reside in SRAM, found at 0x{addr:08x}'
        assert symbol_sizes.get(sram_fn, 0) > 0, f'Empty code body for {sram_fn}'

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
        scan_sram_function(cur, read_sram, func_at, is_data, rt_queue)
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

    bad_patterns = ('users\\', 'users/', ':\\users', ':/users', '/home/', 'desktop-', 'laptop-', 'c:/', 'c:\\', 's:/', 'r:/', 't:/')
    for s in re.findall(rb'[ -~]{4,}', payload):
        low = s.decode('ascii', 'ignore').lower()
        for bad in bad_patterns:
            assert bad not in low, f'Unexpected string leak in UF2 payload: {s!r}'
    for s in re.findall(rb'(?:[ -~]\x00){4,}', payload):
        low = s.decode('utf-16le', 'ignore').lower()
        for bad in bad_patterns:
            assert bad not in low, f'Unexpected UTF-16LE string leak in UF2 payload: {low!r}'

    # Dynamic XIP-unmapped Cortex-M33 execution check complements static Thumb-2 scanning (catches computed XIP loads)
    rt_blocks = verify_elf_sram_rt_no_xip_unicorn(elf, symbol_addrs)

    print(f'PASS: rx-mixer VID=0x{exp_vid:04x} PID=0x{exp_pid:04x}, Dual-UAC2+HID 416B, Core1 SRAM verified ({len(rt_seen)} real-time functions walked + {rt_blocks} Unicorn XIP-unmapped blocks, no Flash refs), {len(blocks)} RP2350 UF2 blocks, 0 leaks')


if __name__ == '__main__':
    main()
