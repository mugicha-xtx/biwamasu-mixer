# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Verify linked ELF descriptors, RP2350 UF2 blocks, and zero PII leaks for tx-bridge (UAC1 Headset + HID)."""
import pathlib
import re
import struct
import sys

elf, uf2 = [pathlib.Path(p).read_bytes() for p in sys.argv[1:3]]
exp_vid = int(sys.argv[3], 16)
exp_pid = int(sys.argv[4], 16)
assert exp_vid != 0 and exp_pid != 0, 'Expected VID/PID must be non-zero'

assert elf[:7] == b'\x7fELF\x01\x01\x01'
shoff = struct.unpack_from('<I', elf, 32)[0]
shentsize, shnum = struct.unpack_from('<HH', elf, 46)
sections = [struct.unpack_from('<10I', elf, shoff + i * shentsize) for i in range(shnum)]
symbols = {}
symbol_addresses = {}
symbol_sizes = {}
for s in sections:
    if s[1] != 2:
        continue
    strings = sections[s[6]]
    names = elf[strings[4]:strings[4] + strings[5]]
    for off in range(s[4], s[4] + s[5], s[9]):
        name, addr, size, _, _, ndx = struct.unpack_from('<IIIBBH', elf, off)
        if ndx >= len(sections):
            continue
        label = names[name:names.find(b'\0', name)].decode(errors='replace')
        symbol_addresses[label] = addr
        symbol_sizes[label] = size
        section = sections[ndx]
        if section[1] == 8:  # SHT_NOBITS (.bss): no file bytes, rely on st_size
            symbols[label] = b''
        else:
            start = section[4] + addr - section[3]
            symbols[label] = elf[start:start + size]

assert 'cyw43_arch_init' not in symbols, 'Must target non-wireless Pico 2 H'
assert 'flash_range_erase' not in symbols, 'tx-bridge must remain Flash-write-free (no flash_range_erase)'
assert symbol_addresses['__flash_binary_end'] <= 0x103c0000

device = symbols['probe_device_descriptor']
assert len(device) == 18 and device[4:7] == bytes(3)
assert struct.unpack_from('<HH', device, 8) == (exp_vid, exp_pid), 'Unexpected VID:PID in tx-bridge ELF'

config = symbols['probe_configuration_descriptor']
assert struct.unpack_from('<H', config, 2)[0] == len(config)
assert config[4] == 4, f'Expected 4 interfaces (AC, AS_SPK, AS_MIC, HID), got {config[4]}'

spk_cfg = symbols['probe_config_spk_only']
assert struct.unpack_from('<H', spk_cfg, 2)[0] == len(spk_cfg)
assert spk_cfg[4] == 3, f'Expected 3 interfaces in speaker-only config (AC, AS_SPK, HID), got {spk_cfg[4]}'

descs = []
pos = 0
while pos < len(config):
    size = config[pos]
    assert size >= 2 and pos + size <= len(config)
    descs.append(config[pos:pos + size])
    pos += size
assert pos == len(config)
interfaces = [d for d in descs if d[1] == 4]
assert [tuple(d[2:5]) for d in interfaces] == [
    (0, 0, 0),
    (1, 0, 0),
    (1, 1, 1),
    (2, 0, 0),
    (2, 1, 1),
    (3, 0, 1),
], f'Unexpected interface layout: {[tuple(d[2:5]) for d in interfaces]}'
assert symbols['hid_report'][:5] == bytes((0x06, 0x42, 0xff, 0x09, 0x01)), 'Unexpected TX HID usage page/usage'

eps = [d for d in descs if d[1] == 5]
assert len(eps) == 3
assert eps[0][2] == 0x01 and struct.unpack_from('<H', eps[0], 4)[0] == 192
assert eps[1][2] == 0x81 and struct.unpack_from('<H', eps[1], 4)[0] == 100
assert eps[2][2] == 0x82 and eps[2][3] == 0x03

assert len(uf2) % 512 == 0
blocks = len(uf2) // 512
memory = {}
main_blocks = []
for i in range(blocks):
    block = uf2[i * 512:(i + 1) * 512]
    m0, m1, flags, addr, size, index, total, family = struct.unpack_from('<8I', block)
    assert (m0, m1) == (0x0a324655, 0x9e5d5157) and struct.unpack_from('<I', block, 508)[0] == 0x0ab16f30
    if flags == 0xa000:
        assert family == 0xe48bff57 and addr == 0x10ffff00
        continue
    assert flags == 0x2000 and family == 0xe48bff59 and size == 256
    assert 0x10000000 <= addr < 0x103fd000 and addr % 256 == 0 and addr not in memory
    memory[addr] = block[32:32 + size]
    main_blocks.append((index, total))

assert main_blocks == [(i, len(main_blocks)) for i in range(len(main_blocks))]
payload = b''.join(memory[k] for k in sorted(memory))
assert device in payload, 'Device descriptor (with expected VID:PID) missing from tx-bridge UF2'
assert config in payload, 'Configuration descriptor missing from tx-bridge UF2'
assert spk_cfg in payload, 'Speaker-only configuration descriptor missing from tx-bridge UF2'

assert symbol_sizes.get('rx_ring', 0) == 4096, f"Unexpected rx_ring size: {symbol_sizes.get('rx_ring')}"

bad_patterns = ('users\\', 'users/', ':\\users', ':/users', '/home/', 'desktop-', 'laptop-', 'c:/', 'c:\\', 's:/', 'r:/', 't:/')
for s in re.findall(rb'[ -~]{4,}', payload):
    low = s.decode('ascii', 'ignore').lower()
    for bad in bad_patterns:
        assert bad not in low, f'Unexpected string leak in UF2 payload: {s!r}'
for s in re.findall(rb'(?:[ -~]\x00){4,}', payload):
    low = s.decode('utf-16le', 'ignore').lower()
    for bad in bad_patterns:
        assert bad not in low, f'Unexpected UTF-16LE string leak in UF2 payload: {low!r}'

print(f'PASS: tx-bridge VID=0x{exp_vid:04x} PID=0x{exp_pid:04x}, UAC1 Headset+HID {len(config)}B, {blocks} RP2350 UF2 blocks, 0 leaks')
