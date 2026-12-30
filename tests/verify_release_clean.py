# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Audit public-release/ for privacy hygiene, stripped image metadata, SPDX/license completeness, and clean working tree."""
import getpass
import json
import pathlib
import platform
import re
import struct
import sys

root = pathlib.Path(__file__).resolve().parents[1]
allow_build_dirs = '--allow-build-dirs' in sys.argv[1:]
allow_configured_usb_ids = '--allow-configured-usb-ids' in sys.argv[1:]

required_files = [
    '.gitignore',
    'LICENSE',
    'README.md',
    'SECURITY.md',
    'THIRD_PARTY_NOTICES.md',
    'include/usb_ids.h',
    'licenses/pico-sdk-BSD-3-Clause.txt',
    'licenses/tinyusb-MIT.txt',
    'licenses/cmsis-Apache-2.0.txt',
    'licenses/pico-printf-MIT.txt',
    'licenses/newlib-COPYING.txt',
    'presets/sample-peace.txt',
    'web/index.html',
    'scripts/Build-Release.ps1',
    'scripts/Control-BiwamasuMixer.ps1',
    'scripts/Setup-Toolchain.ps1',
    'hardware/README.md',
    'hardware/schematic.svg',
    'tests/check_tx_artifact.py',
    'tests/check_rx_artifact.py',
    '.github/workflows/deploy-pages.yml',
    '.github/workflows/ci-dev-build.yml',
    '.github/ISSUE_TEMPLATE/config.yml',
    '.github/ISSUE_TEMPLATE/01-bug-report.yml',
    '.github/ISSUE_TEMPLATE/02-feature-request.yml',
    'tests/test_tx_bridge_arm.py',
    'tests/test_rx_dsp_arm.py',
    'tests/test_web_tool.py',
    'tests/eq_import_cases.json',
    'images/audio-flow.svg',
    'images/logo.png',
    'images/overview.jpg',
    'images/wiring-2-omnibus.jpg',
    'images/wiring-2-pico1.jpg',
    'images/wiring-3-case.jpg',
    'images/setting-tool.png',
    'docs/USB_PID_APPLICATION.md',
    'tools/downloads.sha256.json',
]


def assert_image_metadata_free(path: pathlib.Path, rel: str) -> None:
    """Ensure images under images/ carry no Exif, XMP, ICC, IPTC, or encoder comment metadata."""
    data = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == '.jpg':
        assert data.startswith(b'\xff\xd8'), f'Invalid JPEG header in {rel}'
        pos = 2
        saw_sos = False
        while pos < len(data):
            assert data[pos] == 0xff, f'Unexpected non-marker byte at offset {pos} in {rel}'
            while pos < len(data) and data[pos] == 0xff:
                pos += 1
            assert pos < len(data), f'Truncated JPEG marker in {rel}'
            marker = data[pos]
            pos += 1
            if marker == 0xda:  # SOS: walk entropy-coded scan stream until next marker (supports progressive JPEG)
                saw_sos = True
                assert pos + 2 <= len(data), f'Truncated SOS header in {rel}'
                sos_len = struct.unpack('>H', data[pos:pos + 2])[0]
                assert sos_len >= 2 and pos + sos_len <= len(data), f'Invalid SOS header length in {rel}'
                pos += sos_len
                ended_scan = False
                while pos < len(data):
                    if data[pos] == 0xff:
                        assert pos + 1 < len(data), f'Truncated marker in JPEG scan data: {rel}'
                        nxt = data[pos + 1]
                        if nxt == 0x00 or (0xd0 <= nxt <= 0xd7):
                            pos += 2
                            continue
                        if nxt == 0xff:
                            pos += 1
                            continue
                        # Next JPEG marker reached (EOI 0xD9, or DHT/DQT/DRI/next SOS in progressive JPEGs):
                        # hand control back to the outer marker loop so metadata markers are still checked.
                        ended_scan = True
                        break
                    pos += 1
                assert ended_scan, f'Missing JPEG EOI/marker after SOS in {rel}'
            elif marker == 0x00 or (0xd0 <= marker <= 0xd7):
                continue
            elif marker == 0xd9:
                assert pos == len(data), f'Trailing bytes after JPEG EOI in {rel}'
                return
            else:
                assert pos + 2 <= len(data), f'Truncated segment header in {rel}'
                seg_len = struct.unpack('>H', data[pos:pos + 2])[0]
                assert seg_len >= 2 and pos + seg_len <= len(data), f'Invalid segment length in {rel}'
                assert not (0xe1 <= marker <= 0xef), f'Forbidden JPEG metadata marker 0xFF{marker:02X} found in {rel}'
                assert marker != 0xfe, f'Forbidden JPEG comment (COM) marker found in {rel}'
                if marker == 0xe0:
                    payload = data[pos + 2:pos + seg_len]
                    assert payload[:5] == b'JFIF\x00' and len(payload) == 14, f'Unexpected APP0 payload in {rel}'
                pos += seg_len
        assert saw_sos, f'Missing SOS in JPEG {rel}'
    elif suffix == '.png':
        assert data.startswith(b'\x89PNG\r\n\x1a\n'), f'Invalid PNG signature in {rel}'
        allowed_chunks = {b'IHDR', b'PLTE', b'tRNS', b'IDAT', b'IEND'}
        pos = 8
        saw_iend = False
        while pos < len(data):
            assert pos + 12 <= len(data), f'Truncated PNG chunk in {rel}'
            clen = struct.unpack('>I', data[pos:pos + 4])[0]
            ctype = data[pos + 4:pos + 8]
            assert ctype in allowed_chunks, f'Forbidden PNG metadata/ancillary chunk {ctype!r} in {rel}'
            pos += 12 + clen
            assert pos <= len(data), f'PNG chunk exceeds EOF in {rel}'
            if ctype == b'IEND':
                saw_iend = True
                assert pos == len(data), f'Trailing bytes after PNG IEND in {rel}'
        assert saw_iend, f'Missing PNG IEND in {rel}'
    else:
        raise AssertionError(f'Unsupported image format in {rel}')


if __name__ == '__main__':
    for rel in required_files:
        assert (root / rel).is_file(), f'Missing required release file: {rel}'

    license_txt = (root / 'LICENSE').read_text(encoding='utf-8')
    assert 'Copyright (c) 2026 mugicha_xtx' in license_txt, 'LICENSE copyright mismatch'

    usb_ids_txt = (root / 'include/usb_ids.h').read_text(encoding='utf-8')
    # Only the top-level default definitions (column 0); the indented ALLOW_DEV_USB_IDS block is ignored.
    usb_defaults = {}
    for macro in ('USB_VID', 'BRIDGE_USB_PID', 'MIXER_USB_PID'):
        m = re.search(rf'(?m)^#define\s+{macro}\s+0x([0-9a-fA-F]+)u?', usb_ids_txt)
        assert m, f'Missing {macro} default definition in include/usb_ids.h'
        usb_defaults[macro] = int(m.group(1), 16)
    if allow_configured_usb_ids:
        vid_v, bp_v, mp_v = usb_defaults['USB_VID'], usb_defaults['BRIDGE_USB_PID'], usb_defaults['MIXER_USB_PID']
        assert 0 < vid_v < 0xffff and vid_v != 0xcafe and 0 < bp_v < 0xffff and 0 < mp_v < 0xffff and bp_v != mp_v, (
            'Official release requires distinct USB IDs in 0x0001..0xFFFE (VID not 0xCAFE) in include/usb_ids.h'
        )
    else:
        for macro in ('USB_VID', 'BRIDGE_USB_PID', 'MIXER_USB_PID'):
            assert usb_defaults[macro] == 0, f'include/usb_ids.h must keep 0x0000u default before official allocation ({macro}=0x{usb_defaults[macro]:04x})'

    forbidden_dirs = {'dist', 'captures', 'raw_photos', '__pycache__', '.vs', '.vscode', '.idea', 'node_modules'}
    forbidden_binaries = {
        '.uf2', '.elf', '.bin', '.map', '.wav', '.zip', '.exe', '.dll', '.pdb',
        '.tmp', '.temp', '.bak', '.orig', '.rej', '.swp', '.swo', '.pyc', '.pyo', '.log', '.user', '.suo',
    }
    forbidden_names = {'Thumbs.db', 'Desktop.ini', '.DS_Store'}
    image_exts = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.tiff', '.heic', '.ico'}
    forbidden_patterns = [
        ('win_users_path', re.compile(r'[a-z]:[\\/]+users[\\/]', re.I)),
        ('unix_home_path', re.compile(r"""(?:^|[\s"'`(])/(?:Users|home)/[A-Za-z0-9._-]+""")),
        ('local_drive_path', re.compile(r'(?<![A-Za-z0-9])(?:[ABD-Z]:(?:\\+|/(?!/))[A-Za-z0-9_.]|C:(?:\\+|/(?!/))(?!Program Files\b|Windows\b)[A-Za-z0-9_.])', re.I)),
        ('win_endpoint_id', re.compile(r'\{0\.0\.[01]\.00000000\}', re.I)),
        ('guid', re.compile(r'\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}', re.I)),
        ('hostname', re.compile(r'DESKTOP-[A-Z0-9]+|LAPTOP-[A-Z0-9]+', re.I)),
    ]
    cur_user = getpass.getuser()
    if cur_user and len(cur_user) >= 3 and cur_user.lower() not in {'runner', 'root', 'admin', 'user'}:
        forbidden_patterns.append(('current_os_user', re.compile(rf'[\\/]{re.escape(cur_user)}(?:[\\/]|$)', re.I)))
    cur_host = platform.node()
    if cur_host and len(cur_host) >= 4:
        forbidden_patterns.append(('current_machine_unc', re.compile(rf'\\\\{re.escape(cur_host)}[\\/]', re.I)))
    email_rx = re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}')

    spdx_exts = {'.c', '.h', '.pio', '.ps1', '.py', '.html', '.svg'}
    checked_files = 0
    spdx_files = 0
    clean_images = 0

    for p in sorted(root.rglob('*')):
        parts = set(p.parts)
        if parts & {'.deps', '.git'}:
            continue
        rel = p.relative_to(root).as_posix()
        if allow_build_dirs and (rel == 'dist' or rel.startswith('dist/') or rel.startswith('build-') or rel.startswith('build/')):
            continue
        if p.is_dir():
            assert not rel.startswith('build') and p.name not in forbidden_dirs, f'Stray directory left in public-release: {rel}'
            continue

        checked_files += 1
        ext = p.suffix.lower()
        assert ext not in forbidden_binaries and p.name not in forbidden_names and not p.name.endswith('~'), (
            f'Temporary file or binary artifact must not sit in source repo: {rel}'
        )

        if ext in image_exts:
            assert rel.startswith('images/') and ext in {'.jpg', '.png'}, f'Image outside images/ or disallowed extension: {rel}'
            assert_image_metadata_free(p, rel)
            clean_images += 1
            continue

        if p.resolve() != pathlib.Path(__file__).resolve():
            txt = p.read_text(encoding='utf-8')
            for name, rx in forbidden_patterns:
                assert not rx.search(txt), f'Forbidden pattern ({name}) found in {rel}'

            if not rel.startswith('licenses/'):
                for m in email_rx.finditer(txt):
                    addr = m.group(0)
                    assert addr.endswith('@users.noreply.github.com'), f'Unexpected email in {rel}: {addr}'
        else:
            txt = p.read_text(encoding='utf-8')

        if ext in spdx_exts or ext == '.yml' or p.name == 'CMakeLists.txt':
            head = txt[:240]
            assert 'SPDX-License-Identifier: MIT' in head, f'Missing SPDX header in {rel}'
            assert 'Copyright (c) 2026 mugicha_xtx' in head, f'Missing copyright header in {rel}'
            spdx_files += 1

    print(json.dumps({
        'clean': True,
        'checked_files': checked_files,
        'clean_images_verified': clean_images,
        'spdx_verified_files': spdx_files,
        'copyright': 'mugicha_xtx',
        'usb_ids_placeholder_intact': not allow_configured_usb_ids
    }))
