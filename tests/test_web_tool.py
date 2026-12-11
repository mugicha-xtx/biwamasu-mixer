# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Automated security, DOM integrity, and JS protocol/math test for web/index.html."""

import html.parser
import json
import math
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB_HTML = ROOT / "web" / "index.html"
SAMPLE_PEACE = ROOT / "presets" / "sample-peace.txt"

EXPECTED_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self';"
)


class DomInspector(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.duplicate_ids = []
        self.csp = None
        self.external_attrs = []
        self.scripts = []
        self._in_script = False
        self._cur_script = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        el_id = attr_map.get("id")
        if el_id:
            if el_id in self.ids:
                self.duplicate_ids.append(el_id)
            self.ids.add(el_id)

        if tag == "meta" and attr_map.get("http-equiv", "").lower() == "content-security-policy":
            self.csp = attr_map.get("content", "")

        for attr_name in ("src", "href", "action", "poster", "data"):
            val = attr_map.get(attr_name)
            if val is None:
                continue
            v = val.strip()
            if re.match(r"^(https?:)?//", v, flags=re.IGNORECASE):
                self.external_attrs.append((tag, attr_name, v))
            if tag == "script" and attr_name == "src":
                self.external_attrs.append((tag, attr_name, v))
            if tag == "link" and attr_name == "href":
                self.external_attrs.append((tag, attr_name, v))

        if tag == "script":
            self._in_script = True
            self._cur_script = []

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self._in_script = False
            self.scripts.append("".join(self._cur_script))

    def handle_data(self, data):
        if self._in_script:
            self._cur_script.append(data)


def check_no_emojis(text: str) -> list:
    bad = []
    for idx, ch in enumerate(text):
        cp = ord(ch)
        if (
            0x1F300 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x26FF
            or 0xFE00 <= cp <= 0xFE0F
        ):
            bad.append((idx, hex(cp), ch))
    return bad


def rbj_peak_ref(fc, gain_db, q, fs=48000.0):
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * fc / fs
    cw = math.cos(w0)
    sw = math.sin(w0)
    alpha = sw / (2.0 * q)
    b0 = 1.0 + alpha * a
    b1 = -2.0 * cw
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cw
    a2 = 1.0 - alpha / a
    return [b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0]


def make_fake_uf2_block(
    addr: int,
    family: int,
    flags: int = 0x2000,
    fill_byte: int = 0x5A,
    block_idx: int = 0,
    total_blocks: int = 1,
    prefix: bytes = b"",
) -> bytes:
    body = (prefix + bytes([fill_byte]) * 256)[:256]
    payload = body + bytes(476 - 256)
    return struct.pack(
        "<IIIIIIII476sI",
        0x0A324655,
        0x9E5D5157,
        flags,
        addr,
        256,
        block_idx,
        total_blocks,
        family,
        payload,
        0x0AB16F30,
    )


def find_node_exe() -> str:
    found = shutil.which("node")
    if found:
        return found
    for cand in (
        ROOT / ".deps" / "node-v22.14.0-win-x64" / "node.exe",
        ROOT.parent / ".deps" / "node-v22.14.0-win-x64" / "node.exe",
    ):
        if cand.is_file():
            return str(cand)
    raise AssertionError("Node.js is required for WebHID JS unit tests. Run .\\scripts\\Setup-Toolchain.ps1 first.")


# Async regression suite (plain string, NOT an f-string, so JS braces stay literal). It drives the real page
# logic against a fake UAP2 mixer to catch lock/ordering bugs (self-deadlock, stale poll overwrite, lost edits).
HID_REGRESSION_JS = r"""
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
function withDeadline(p, ms, msg) {
  let t;
  return Promise.race([p, new Promise((_, rej) => { t = setTimeout(() => rej(new Error(msg)), ms); })])
    .finally(() => clearTimeout(t));
}
const decodeName = (arr, from) => {
  const out = [];
  for (let i = from; i < arr.length && arr[i] !== 0; i++) out.push(arr[i]);
  return new TextDecoder().decode(new Uint8Array(out));
};

function makeFakeMixer() {
  const fw = {
    slot: 0, saves: 100, master: -4500, liveName: 'xm6',
    names: ['xm6', 'paraII', 'Profile 3', 'Profile 4', 'Profile 5', 'Profile 6'],
    page: 0, cmds: [], failSwitch: false, delay: 3
  };
  const enc = (s) => Array.from(new TextEncoder().encode(s));
  function page(p) {
    const buf = new Uint8Array(63);
    const dv = new DataView(buf.buffer);
    buf.set([0x55, 0x41, 0x50, 0x32], 0);
    buf[4] = 2; buf[5] = p;
    if (p === 0) {
      buf[6] = 0x08 | 0x10; buf[7] = fw.slot;
      dv.setInt16(8, fw.master, true);
      dv.setUint32(48, fw.saves, true);
    } else if (p === 1) {
      buf.set(enc(fw.liveName), 8);
    } else if (p >= 2 && p <= 7) {
      dv.setInt16(10, -4500, true);
      buf.set(enc(fw.names[p - 2]), 24);
    } else if (p >= 8 && p <= 10) {
      const n = p === 10 ? 3 : 4;
      for (let k = 0; k < n; k++) {
        const o = 8 + k * 12;
        buf[o] = 0; buf[o + 1] = 1;
        dv.setInt16(o + 2, 0, true);
        dv.setFloat32(o + 4, 1000, true);
        dv.setFloat32(o + 8, 1.41, true);
      }
    }
    return new DataView(buf.buffer);
  }
  const dev = {
    opened: true,
    fw,
    sendFeatureReport: async (_id, data) => {
      await sleep(fw.delay);
      const b = Array.from(data);
      fw.cmds.push(b);
      if (b[0] === 0x10) fw.page = b[1];
      else if (b[0] === 0x30) {
        if (fw.failSwitch) throw new Error('boom');
        if (b[1] !== fw.slot) { fw.slot = b[1]; fw.liveName = fw.names[fw.slot]; fw.saves++; }
      } else if (b[0] === 0x31) {
        const name = decodeName(b, 2);
        if (b[1] === 0xff) fw.liveName = name;
        else { fw.names[b[1]] = name; if (b[1] === fw.slot) fw.liveName = name; fw.saves++; }
      } else if (b[0] === 0x40) {
        fw.master = ((b[2] | (b[3] << 8)) << 16) >> 16;
      } else if (b[0] === 0x50) {
        const slot = b[2] < 6 ? b[2] : fw.slot;
        if (b[3] === 1 && b[4]) fw.names[slot] = decodeName(b, 4);
        else if (slot === fw.slot) fw.names[slot] = fw.liveName;
        fw.slot = slot; fw.liveName = fw.names[slot]; fw.saves++;
      }
    },
    receiveFeatureReport: async () => { await sleep(fw.delay); return page(fw.page); }
  };
  return dev;
}

async function runHidRegression() {
  const alerts = [];
  globalThis.alert = (m) => { alerts.push(String(m)); };
  globalThis.confirm = () => true;
  const sel = elements.get('selSlotQuick');
  const idxOf = (cmds, op) => cmds.findIndex(c => c[0] === op);

  // --- Profile switch must finish (old code self-deadlocked in waitForSaveIncrement) and UI must follow the device
  let dev = makeFakeMixer();
  T.state.dev = dev;
  await withDeadline(T.syncFullDeviceState(), 4000, 'initial sync hung');
  assert.strictEqual(T.state.activeSlot, 0);
  assert.strictEqual(T.state.liveName, 'xm6');
  T.state.dirty = false;
  await withDeadline(T.switchSlot(1), 6000, 'switchSlot deadlocked');
  assert.strictEqual(T.state.activeSlot, 1);
  assert.strictEqual(T.state.liveName, 'paraII');
  assert.strictEqual(sel.value, '1');
  assert(dev.fw.cmds.some(c => c[0] === 0x30 && c[1] === 1), 'switchSlot must send 0x30');
  assert.strictEqual(T.state.slotBusy, false);
  assert.strictEqual(sel.disabled, false);

  // --- Failed switch rolls the dropdown back and reports the error
  dev.fw.failSwitch = true;
  alerts.length = 0;
  sel.value = '2';
  await withDeadline(T.switchSlot(2), 6000, 'failing switchSlot hung');
  dev.fw.failSwitch = false;
  assert.strictEqual(sel.value, String(T.state.activeSlot), 'dropdown must roll back after a failed switch');
  assert.strictEqual(T.state.slotBusy, false);
  assert.strictEqual(alerts.length, 1);

  // --- Save: pending debounced edits are flushed BEFORE the 0x50; name + slot travel atomically; no source-slot pollution
  dev.fw.cmds.length = 0;
  T.state.bands[2].gain = 3;
  T.scheduleBandSend(2);
  T.state.masterDb = -33;
  T.scheduleParamsSend();
  T.state.saveTargetSlot = 3;
  elements.get('inpSaveName').value = 'Other';
  await withDeadline(T.confirmSaveDialog(), 8000, 'confirmSaveDialog deadlocked');
  const iBand = idxOf(dev.fw.cmds, 0x41), iPar = idxOf(dev.fw.cmds, 0x40), iSave = idxOf(dev.fw.cmds, 0x50);
  assert(iBand >= 0 && iPar >= 0 && iSave >= 0, 'band, params and save commands must all be sent');
  assert(iBand < iSave && iPar < iSave, 'unsent edits must be flushed before saving');
  const saveCmd = dev.fw.cmds[iSave];
  assert.deepStrictEqual(saveCmd.slice(0, 4), [0x50, 0xa5, 3, 1]);
  assert.strictEqual(decodeName(saveCmd, 4), 'Other');
  assert.strictEqual(dev.fw.names[1], 'paraII', 'source slot name must not be overwritten by a copy-save');
  assert.strictEqual(T.state.activeSlot, 3);
  assert.strictEqual(T.state.liveName, 'Other');
  assert.strictEqual(T.state.saveBusy, false);
  assert.strictEqual(elements.get('btnConfirmSave').disabled, false);

  // --- Rename: active and inactive slots both complete and persist
  globalThis.prompt = () => 'Renamed';
  await withDeadline(T.promptRenameSlot(3), 6000, 'rename of active slot hung');
  assert.strictEqual(dev.fw.names[3], 'Renamed');
  assert.strictEqual(T.state.liveName, 'Renamed');
  globalThis.prompt = () => 'Zero';
  await withDeadline(T.promptRenameSlot(0), 6000, 'rename of inactive slot hung');
  assert.strictEqual(dev.fw.names[0], 'Zero');
  assert.strictEqual(T.state.saveBusy, false);

  // --- A poll that started before a user edit must not roll the edit back
  T.state.dirty = false;
  T.state.masterDb = -45;
  dev.fw.master = -4500;
  dev.fw.cmds.length = 0;
  const pollP = T.pollLoop();
  T.state.masterDb = -30;
  T.scheduleParamsSend();
  await withDeadline(pollP, 4000, 'pollLoop hung');
  assert.strictEqual(T.state.masterDb, -30, 'stale poll must not overwrite a pending edit');
  await sleep(120);
  const parCmd = dev.fw.cmds.find(c => c[0] === 0x40);
  assert(parCmd, 'edited params must be sent');
  assert.strictEqual(((parCmd[2] | (parCmd[3] << 8)) << 16) >> 16, -3000);
  await withDeadline(T.pollLoop(), 4000, 'second pollLoop hung');
  assert.strictEqual(T.state.masterDb, -30);

  // --- HID plumbing
  const tx = new Uint8Array(64);
  tx.set([0x00, 0x53, 0x32, 0x42, 0x35], 0);
  const txView = T.normalizeReportView(new DataView(tx.buffer));
  assert.strictEqual(String.fromCharCode(txView.getUint8(0), txView.getUint8(1), txView.getUint8(2)), 'S2B');
  assert.throws(() => T.normalizeReportView(new DataView(new ArrayBuffer(62))));
  T.state.dev = null;
  await assert.rejects(T.readHidPage(0));

  // --- EQ text import / export round trip and input validation
  const lsq = T.parseEqText('Preamp: -2.0 dB\nFilter 1: ON LSQ Fc 100 Hz Gain 3.0 dB Q 0.71\nFilter 2: OFF PK Fc 500 Hz Gain 0.0 dB Q 1.41\nFilter 3: ON HSQ Fc 8000 Hz Gain -2.0 dB Q 0.71\n', false);
  assert.strictEqual(lsq.bands[0].type, 1);
  assert.strictEqual(lsq.bands[1].enabled, false);
  assert.strictEqual(lsq.bands[1].fc, 500);
  assert.strictEqual(lsq.bands[2].type, 2);
  const mid = [];
  for (let i = 0; i < 11; i++) mid.push(`Filter ${i + 1}: ${i === 4 ? 'OFF' : 'ON'} PK Fc ${100 * (i + 1)} Hz Gain ${i === 4 ? '0.0' : '1.5'} dB Q 1.41`);
  const rt = T.parseEqText(mid.join('\r\n'), false);
  assert.strictEqual(rt.bands.length, 11);
  assert.strictEqual(rt.bands[4].enabled, false);
  assert.strictEqual(rt.bands[4].fc, 500);
  assert.strictEqual(rt.bands[5].fc, 600);
  const allOff = T.parseEqText('Filter 1: OFF PK Fc 1000 Hz Gain 0.0 dB Q 1.41\n', false);
  assert.strictEqual(allOff.bands[0].enabled, false);
  const comma = T.parseEqText('Filter 1: ON PK Fc 1,000 Hz Gain 2.0 dB Q 1.41\n', false);
  assert.strictEqual(comma.bands[0].fc, 1000);
  for (const bad of [
    'Filter 1: ON PK Fc 1000 Hz Gain abc dB Q 1.41',
    'Filter 1: ON PK Fc 1,5 Hz Gain 2.0 dB Q 1.41',
    'Filter 1: ON PK Fc 1000 Hz Gain 2.0 dB BW Oct 0',
    'Filter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q ...',
    'Filter 1: ON HP Fc 80 Hz',
    'Filter 1: ON PK Fc'
  ]) {
    assert.throws(() => T.parseEqText(bad, false), undefined, `must reject: ${bad}`);
  }

  // --- Peak search must not miss a narrow Q=20 peak near the band edges
  const savedBands = T.state.bands.map(b => Object.assign({}, b));
  const savedPre = T.state.preampDb;
  T.state.preampDb = 0;
  for (const fc of [15, 22000, 3333]) {
    T.state.bands = T.state.bands.map(b => Object.assign({}, b, { enabled: false, gain: 0 }));
    T.state.bands[5] = { type: 0, enabled: true, fc, gain: 12, q: 20 };
    const pk = T.computeEqPeaks();
    assert(pk.rawPeak > 11.9, `peak at ${fc} Hz underestimated: ${pk.rawPeak}`);
  }
  T.state.bands = savedBands;
  T.state.preampDb = savedPre;

  // --- A factory placeholder only counts for its own slot number
  T.applyLang('ja');
  assert.strictEqual(T.displaySlotName('Profile 3', 0), 'Profile 3');
  assert.strictEqual(T.displaySlotName('Profile 3', 2), 'プロファイル 3');

  T.state.dev = null;
}
"""


def run_node_js_tests(js_code: str, html_ids: set, i18n_keys=()) -> dict:
    node_exe = find_node_exe()

    # Instrument the IIFE right before its closing line so internal helpers can be unit-tested
    hook_target = "  // Initial render\n"
    if hook_target not in js_code:
        raise AssertionError("Could not find '// Initial render' hook in web/index.html script")

    export_snippet = """
  globalThis.__TEST_EXPORTS__ = {
    state, I18N, HID_USAGE_PAGE, RX_HID_USAGE, TX_HID_USAGE, isRxMixerHid, isTxBridgeHid,
    POLL_SLOW_MS, POLL_FAST_MS, displaySlotName, applyLang, syncMicRowEnabled, switchTab,
    openModal, closeModal, bindModalBackdrop, updateStatusUi, blockWheelValueChange,
    parseFiniteOr, truncateUtf8Bytes,
    formatBcd, formatFwVersionState, computeBiquad, magDbForCoeffs,
    encodeBand12, decodeBand12, parsePage0, buildParamsCmd,
    parseEqText, parseUf2Image, parseUf2ToSectors, makePicobootCmd,
    askFlashConfirmation, rebootPicobootDeviceNormal,
    withHidLock, readHidPage, syncFullDeviceState, normalizeReportView, computeEqPeaks,
    switchSlot, confirmSaveDialog, promptRenameSlot, pollLoop, scheduleParamsSend, scheduleBandSend,
    applyParsedEq, renderSaveSlotList, sldGame, sldPc, sldMic
  };
"""
    instrumented_js = js_code.replace(hook_target, export_snippet + hook_target, 1)

    sample_peace_str = json.dumps(SAMPLE_PEACE.read_text(encoding="utf-8"))
    ref_biquad = rbj_peak_ref(1000.0, 6.0, 1.41)

    # Build synthetic UF2 with 1 RP2350-E10 errata block (0x10FFFF00) + 2 sequential RP2350 blocks
    uf2_valid = (
        make_fake_uf2_block(0x10FFFF00, 0xE48BFF57, 0xA000, 0xEE, 0, 1)
        + make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x11, 0, 2, b"Biwamasu Mixer\x00")
        + make_fake_uf2_block(0x10000100, 0xE48BFF59, 0x2000, 0x22, 1, 2)
    )
    uf2_tx_role = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x44, 0, 1, b"Biwamasu Mixer TX\x00")
    uf2_truncated = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x11, 0, 2)
    uf2_overlap_cfg = make_fake_uf2_block(0x103FD000, 0xE48BFF59, 0x2000, 0x11, 0, 1)
    uf2_rp2040 = make_fake_uf2_block(0x10000000, 0xE48BFF56, 0x2000, 0x33, 0, 1)

    harness = f"""
'use strict';
const assert = require('assert');
const htmlIds = new Set({json.dumps(sorted(html_ids))});
const htmlI18nKeys = {json.dumps(sorted(i18n_keys))};

function makeMockEl(id) {{
  const classes = new Set();
  const listeners = new Map();
  return {{
    id,
    value: '',
    textContent: '',
    checked: false,
    disabled: false,
    width: 600,
    height: 230,
    dataset: {{ tab: 'tuning' }},
    style: {{}},
    className: '',
    classList: {{
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      toggle: (c, f) => {{
        if (f === undefined) {{ if (classes.has(c)) classes.delete(c); else classes.add(c); }}
        else if (f) classes.add(c); else classes.delete(c);
      }},
      contains: (c) => classes.has(c)
    }},
    parentElement: {{ getBoundingClientRect: () => ({{ width: 640, height: 230, left: 0, top: 0 }}) }},
    getBoundingClientRect: () => ({{ width: 640, height: 230, left: 0, top: 0 }}),
    addEventListener: (type, fn) => {{
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    }},
    dispatch: (type, ev) => {{
      for (const fn of (listeners.get(type) || [])) fn(ev);
    }},
    appendChild: () => {{}},
    append: () => {{}},
    click: () => {{}},
    focus: () => {{}},
    select: () => {{}},
    setPointerCapture: () => {{}},
    getContext: () => ({{
      setTransform: () => {{}}, clearRect: () => {{}}, fillRect: () => {{}}, strokeRect: () => {{}},
      beginPath: () => {{}}, moveTo: () => {{}}, lineTo: () => {{}}, stroke: () => {{}},
      fillText: () => {{}}, closePath: () => {{}}, fill: () => {{}}, rect: () => {{}}, arc: () => {{}}
    }})
  }};
}}

const elements = new Map();
for (const id of htmlIds) elements.set(id, makeMockEl(id));
const dynamicIdPattern = /^(eqRow|eqOn|eqType|eqFc|eqRng|eqGain|eqQ)\\d+$/;
const missingIds = [];

globalThis.window = {{
  isSecureContext: true,
  devicePixelRatio: 1,
  addEventListener: () => {{}}
}};
globalThis.window.self = globalThis.window;
globalThis.window.top = globalThis.window;
globalThis.document = {{
  documentElement: {{ lang: 'ja' }},
  activeElement: null,
  addEventListener: () => {{}},
  getElementById: (id) => {{
    if (elements.has(id)) return elements.get(id);
    if (dynamicIdPattern.test(id)) {{
      const el = makeMockEl(id);
      elements.set(id, el);
      return el;
    }}
    missingIds.push(id);
    return null;
  }},
  querySelectorAll: (sel) => {{
    if (sel === '.modal-backdrop') return ['modalAi', 'modalSave', 'modalFlashConfirm'].map(id => elements.get(id));
    return [];
  }},
  createElement: (tag) => makeMockEl(tag),
  createTextNode: (s) => ({{ textContent: s }})
}};
Object.defineProperty(globalThis, 'navigator', {{
  configurable: true,
  value: {{
    hid: {{ addEventListener: () => {{}}, getDevices: async () => [] }},
    usb: {{ getDevices: async () => [] }},
    clipboard: {{ writeText: async () => {{}} }}
  }}
}});
globalThis.URL = {{ createObjectURL: () => 'blob:mock', revokeObjectURL: () => {{}} }};
globalThis.Blob = class {{}};

{instrumented_js}

assert.deepStrictEqual(missingIds, [], 'Missing DOM IDs referenced in JS: ' + missingIds.join(', '));

const T = globalThis.__TEST_EXPORTS__;

// Both languages must define exactly the same keys, and every data-i18n key in the HTML must exist in both.
assert.deepStrictEqual(Object.keys(T.I18N.ja).sort(), Object.keys(T.I18N.en).sort(), 'I18N ja/en key sets differ');
for (const k of htmlI18nKeys) {{
  assert(k in T.I18N.ja, `Missing ja i18n key: ${{k}}`);
  assert(k in T.I18N.en, `Missing en i18n key: ${{k}}`);
}}
{HID_REGRESSION_JS}
// Balance sliders: all three share a symmetric -24..+24 dB scale (0 dB centered); -60 dB stays reachable without a jump
for (const s of [T.sldGame, T.sldPc, T.sldMic]) {{
  assert.strictEqual(s.minDb, -24);
  assert.strictEqual(s.maxDb, 24);
  assert.deepStrictEqual(s.ticks, [-24, -12, 0, 12, 24]);
  assert.strictEqual(s.dbToX(0, 12, 400), 212);
}}
assert.strictEqual(T.sldGame.valueMinDb, -60);
assert.strictEqual(T.sldMic.valueMinDb, -60);
{{
  T.sldGame.enabled = true;
  elements.get('numGame').value = '-45.0';
  elements.get('numGame').dispatch('change', {{}});
  assert.strictEqual(T.state.gameDb, -45);
  assert.strictEqual(T.sldGame.value, -45);
  elements.get('cvsGame').dispatch('pointerdown', {{ button: 0, clientX: 300, pointerId: 1 }});
  assert.strictEqual(T.state.gameDb, -42, 'track click below -24 dB must page-step, not jump');
  assert.strictEqual(T.sldGame.value, -42);
  T.sldGame.enabled = false;
  T.state.gameDb = 0;
  T.sldGame.value = 0;
  if (T.state.paramDebounce) {{ clearTimeout(T.state.paramDebounce); T.state.paramDebounce = null; }}
}}
assert.strictEqual(T.formatBcd(0x0100), 'v1.0.0');
assert.strictEqual(T.formatBcd(0x0090), 'v0.9.0');

// Firmware update tab version status & button state formatting
const fwDiscJa = T.formatFwVersionState(0, 0x0100, false, false, true);
assert.strictEqual(fwDiscJa.verText, '最新バージョン: v1.0.0 ／ 現在のバージョン: 未接続');
assert.strictEqual(fwDiscJa.btnText, '最新バージョンを書き込む');
assert.strictEqual(fwDiscJa.isPrimary, true);
assert.strictEqual(fwDiscJa.hasUpdate, false);

const fwWaitTxJa = T.formatFwVersionState(0, 0x0100, true, true, true);
assert.strictEqual(fwWaitTxJa.verText, '最新バージョン: v1.0.0 ／ 現在のバージョン: 確認待ち（Pico① 通電時に表示）');
assert.strictEqual(fwWaitTxJa.btnText, '最新バージョンを書き込む');
assert.strictEqual(fwWaitTxJa.isPrimary, true);

const fwOutdatedJa = T.formatFwVersionState(0x0100, 0x0110, true, false, true);
assert.strictEqual(fwOutdatedJa.verText, '最新バージョン: v1.1.0 ／ 現在のバージョン: v1.0.0（更新あり）');
assert.strictEqual(fwOutdatedJa.btnText, '最新バージョンに更新する');
assert.strictEqual(fwOutdatedJa.isPrimary, true);
assert.strictEqual(fwOutdatedJa.hasUpdate, true);

const fwLatestJa = T.formatFwVersionState(0x0100, 0x0100, true, false, true);
assert.strictEqual(fwLatestJa.verText, '最新バージョン: v1.0.0 ／ 現在のバージョン: v1.0.0（最新）');
assert.strictEqual(fwLatestJa.btnText, '再書き込み');
assert.strictEqual(fwLatestJa.isPrimary, false);
assert.strictEqual(fwLatestJa.hasUpdate, false);

const fwLatestEn = T.formatFwVersionState(0x0100, 0x0100, true, false, false);
assert.strictEqual(fwLatestEn.verText, 'Latest: v1.0.0  /  Current: v1.0.0 (Up to date)');
assert.strictEqual(fwLatestEn.btnText, 'Reinstall');

// RBJ Biquad accuracy vs Python double reference
const bq = T.computeBiquad({{ type: 0, enabled: true, fc: 1000, gain: 6.0, q: 1.41 }});
const ref = {json.dumps(ref_biquad)};
for (let i = 0; i < 5; i++) {{
  assert(Math.abs(bq[i] - ref[i]) < 1e-12, `Biquad coeff ${{i}} mismatch`);
}}
const mag1k = T.magDbForCoeffs([bq], 1000.0);
assert(Math.abs(mag1k - 6.0) < 0.002, `Expected +6.0 dB at 1 kHz, got ${{mag1k}}`);

// Band 12B roundtrip
const bEnc = T.encodeBand12({{ type: 2, enabled: true, fc: 12000.0, gain: -3.25, q: 0.71 }});
assert.strictEqual(bEnc.byteLength, 12);
const bDec = T.decodeBand12(new DataView(bEnc.buffer), 0);
assert.strictEqual(bDec.type, 2);
assert.strictEqual(bDec.enabled, true);
assert.strictEqual(bDec.gain, -3.25);
assert.strictEqual(bDec.fc, 12000.0);
assert.strictEqual(bDec.q, 0.71);

// UAP2 0x40 Params 13-byte layout check against rx-mixer/main.c
T.state.eqEnabled = true;
T.state.eqTarget = 1;
T.state.masterDb = -18.5;
T.state.gameDb = -3.0;
T.state.pcDb = 2.5;
T.state.micDb = 6.0;
T.state.preampDb = -4.2;
T.state.userMute = 0x0a;
const pCmd = T.buildParamsCmd();
assert.strictEqual(pCmd.byteLength, 13);
const pDv = new DataView(pCmd.buffer);
assert.strictEqual(pDv.getUint8(0), 0x40);
assert.strictEqual(pDv.getUint8(1), 1 | 2 | 0x80);
assert.strictEqual(pDv.getInt16(2, true), -1850);
assert.strictEqual(pDv.getInt16(4, true), -300);
assert.strictEqual(pDv.getInt16(6, true), 250);
assert.strictEqual(pDv.getInt16(8, true), 600);
assert.strictEqual(pDv.getInt16(10, true), -420);
assert.strictEqual(pDv.getUint8(12), 0x0a);

// Adaptive polling constants + Favorite name localization + AI translation badge + HID usage filter
assert.strictEqual(T.HID_USAGE_PAGE, 0xff42);
assert.strictEqual(T.RX_HID_USAGE, 0x02);
assert.strictEqual(T.TX_HID_USAGE, 0x01);
assert.strictEqual(T.isRxMixerHid({{ collections: [{{ usagePage: 0xff42, usage: 0x02 }}] }}), true);
assert.strictEqual(T.isRxMixerHid({{ collections: [{{ usagePage: 0xff42, usage: 0x01 }}] }}), false);
assert.strictEqual(T.isTxBridgeHid({{ collections: [{{ usagePage: 0xff42, usage: 0x01 }}] }}), true);
assert.strictEqual(T.POLL_SLOW_MS, 750);
assert.strictEqual(T.POLL_FAST_MS, 60);
assert.strictEqual(T.displaySlotName('Profile 1', 0), 'プロファイル 1');
T.applyLang('en');
assert.strictEqual(T.displaySlotName('Profile 1', 0), 'Profile 1');
assert.strictEqual(elements.get('aiTransBadge').style.display, 'inline-block');
T.applyLang('ja');
assert.strictEqual(elements.get('aiTransBadge').style.display, 'none');

// Mic Send ON/OFF toggle + Page 0 bitfield decode + row enable/disable state
assert.strictEqual(T.state.micSendEnabled, false);
assert.strictEqual(elements.get('numMic').disabled, true);
assert.strictEqual(elements.get('muteMic').disabled, true);
T.state.dev = {{ opened: true }};
const fakeP0 = new Uint8Array(64);
const fakeDv = new DataView(fakeP0.buffer);
fakeDv.setUint8(6, 0x08 | 0x10); // rxOk | txOk
fakeDv.setUint16(42, 0x0400, true); // BRIDGE_LINK_BIT_MIC_ENABLED
fakeDv.setUint8(62, 0x02); // micSendEnabled bit 1
T.parsePage0(fakeDv, false);
assert.strictEqual(T.state.micSendEnabled, true);
assert.strictEqual(T.state.links.txMicEn, true);
assert.strictEqual(elements.get('chkMicSendEn').checked, true);
assert.strictEqual(elements.get('numMic').disabled, false);
assert.strictEqual(elements.get('muteMic').disabled, false);
fakeDv.setUint16(42, 0x0000, true);
fakeDv.setUint8(62, 0x00);
T.parsePage0(fakeDv, false);
assert.strictEqual(T.state.micSendEnabled, false);
assert.strictEqual(T.state.links.txMicEn, false);
assert.strictEqual(elements.get('chkMicSendEn').checked, false);
assert.strictEqual(elements.get('numMic').disabled, true);
assert.strictEqual(elements.get('muteMic').disabled, true);
T.state.dev = null;

// Left-sidebar tab navigation switching check
assert.strictEqual(T.state.activeTab, 'mixer');
T.switchTab('eq');
assert.strictEqual(T.state.activeTab, 'eq');
assert.strictEqual(elements.get('tabBtnEq').classList.contains('active'), true);
assert.strictEqual(elements.get('pane-eq').classList.contains('active'), true);
assert.strictEqual(elements.get('pane-mixer').classList.contains('active'), false);
T.switchTab('diag');
assert.strictEqual(T.state.activeTab, 'diag');
T.switchTab('mixer');
assert.strictEqual(T.state.activeTab, 'mixer');
assert.strictEqual(elements.get('pane-mixer').classList.contains('active'), true);

// Peace sample-peace.txt + .peace INI + AI markdown parsing
const pSample = T.parseEqText({sample_peace_str}, false);
assert(pSample.bands.length === 11);
assert(pSample.preampDb <= 0);

const pIni = T.parseEqText('[General]\\nPreAmp=-2.5\\n[Frequencies]\\nFrequency1=100\\nFrequency2=2500\\n[Gains]\\nGain1=3.5\\nGain2=-2.0\\n[Qualities]\\nQuality1=0.71\\nQuality2=1.8\\n[Filters]\\nFilter1=4\\nFilter2=0\\n', true);
assert.strictEqual(pIni.preampDb, -2.5);
assert.strictEqual(pIni.bands[0].type, 1);
assert.strictEqual(pIni.bands[0].gain, 3.5);
assert.strictEqual(pIni.bands[1].type, 0);
assert.strictEqual(pIni.bands[1].fc, 2500);

const pBw = T.parseEqText('Preamp: -1.5 dB\\nFilter 1: ON PK Fc 1000 Hz Gain 2.0 dB BW Oct 1.0\\n', false);
assert(Math.abs(pBw.bands[0].q - 1.41421356) < 0.01);

// Numeric NaN/empty guard (must never jump from -45.0 dB to 0.0 dB) + UTF-8 codepoint-safe 31B truncation
assert.strictEqual(T.parseFiniteOr('', -45.0), -45.0);
assert.strictEqual(T.parseFiniteOr('-', -45.0), -45.0);
assert.strictEqual(T.parseFiniteOr('abc', -45.0), -45.0);
assert.strictEqual(T.parseFiniteOr('-32.5', -45.0), -32.5);
const jp11 = T.truncateUtf8Bytes('あいうえおかきくけこさ', 31);
assert.strictEqual(jp11.text, 'あいうえおかきくけこ');
assert.strictEqual(jp11.bytes.length, 30);

// UF2 sector parser (must skip 0x10FFFF00 E10 errata block, detect RX/TX role, reject truncated/overlapping/RP2040)
const validBytes = Uint8Array.from({json.dumps(list(uf2_valid))});
const parsedRx = T.parseUf2Image(validBytes.buffer);
assert.strictEqual(parsedRx.detectedRole, 'RX');
const secs = parsedRx.sectors;
assert.strictEqual(secs.length, 1);
assert.strictEqual(secs[0][0], 0x10000000);
assert.strictEqual(secs[0][1][256], 0x22);
assert.strictEqual(secs[0][1][512], 0xff);

const txRoleBytes = Uint8Array.from({json.dumps(list(uf2_tx_role))});
assert.strictEqual(T.parseUf2Image(txRoleBytes.buffer).detectedRole, 'TX');

const truncBytes = Uint8Array.from({json.dumps(list(uf2_truncated))});
assert.throws(() => T.parseUf2ToSectors(truncBytes.buffer));

const overlapBytes = Uint8Array.from({json.dumps(list(uf2_overlap_cfg))});
assert.throws(() => T.parseUf2ToSectors(overlapBytes.buffer));

const rp2040Bytes = Uint8Array.from({json.dumps(list(uf2_rp2040))});
assert.throws(() => T.parseUf2ToSectors(rp2040Bytes.buffer), /RP2040/);

// PICOBOOT 32-byte command layout check
const rebootCmd = T.makePicobootCmd(0x0a, 16, 0, dv => {{
  dv.setUint32(16, 0x14, true);
  dv.setUint32(20, 150, true);
  dv.setUint32(24, 0x10000000, true);
  dv.setUint32(28, 0, true);
}});
assert.strictEqual(rebootCmd.byteLength, 32);
const rDv = new DataView(rebootCmd);
assert.strictEqual(rDv.getUint32(0, true), 0x431fd10b);
assert.strictEqual(rDv.getUint8(8), 0x0a);
assert.strictEqual(rDv.getUint8(9), 16);
assert.strictEqual(rDv.getUint32(16, true), 0x14);
assert.strictEqual(rDv.getUint32(24, true), 0x10000000);

// Flash confirmation modal & non-destructive BOOTSEL exit (PC_REBOOT2 normal boot)
let confirmRan = false;
T.askFlashConfirmation({{
  title: 'Test Title',
  lead: 'Test Lead',
  notes: 'Test Notes',
  actionLabel: 'Go',
  onConfirm: () => {{ confirmRan = true; }}
}});
assert.strictEqual(elements.get('modalFlashConfirm').classList.contains('open'), true);
assert.strictEqual(elements.get('dlgFlashTitle').textContent, 'Test Title');
assert.strictEqual(elements.get('flashConfirmLead').textContent, 'Test Lead');
assert.strictEqual(confirmRan, false);

// Modal backdrop drag-out regression test (selecting text inside modalSave and releasing cursor on backdrop must NOT close it)
const bdSave = elements.get('modalSave');
const inpSave = elements.get('inpSaveName');
T.openModal('modalSave');
assert.strictEqual(bdSave.classList.contains('open'), true);
bdSave.dispatch('pointerdown', {{ target: inpSave, button: 0 }});
bdSave.dispatch('pointerup', {{ target: bdSave, button: 0 }});
bdSave.dispatch('click', {{ target: bdSave, button: 0 }});
assert.strictEqual(bdSave.classList.contains('open'), true, 'Dragging from inside modalSave to outside backdrop must not close modal');

// Reverse drag (pressing backdrop then releasing inside modalSave) must also NOT close modal
bdSave.dispatch('pointerdown', {{ target: bdSave, button: 0 }});
bdSave.dispatch('pointerup', {{ target: inpSave, button: 0 }});
bdSave.dispatch('click', {{ target: bdSave, button: 0 }});
assert.strictEqual(bdSave.classList.contains('open'), true, 'Dragging from backdrop into modalSave must not close modal');

// Right-click on backdrop must NOT close modal
bdSave.dispatch('pointerdown', {{ target: bdSave, button: 2 }});
bdSave.dispatch('pointerup', {{ target: bdSave, button: 2 }});
bdSave.dispatch('click', {{ target: bdSave, button: 2 }});
assert.strictEqual(bdSave.classList.contains('open'), true, 'Right-click on backdrop must not close modal');

// Clean primary click directly on backdrop (both pointerdown and pointerup on backdrop) MUST close modal
bdSave.dispatch('pointerdown', {{ target: bdSave, button: 0 }});
bdSave.dispatch('pointerup', {{ target: bdSave, button: 0 }});
bdSave.dispatch('click', {{ target: bdSave, button: 0 }});
assert.strictEqual(bdSave.classList.contains('open'), false, 'Direct primary click on backdrop must close modal');

// Save button blue border (wf-btn-primary) must appear ONLY when connected AND state.dirty is true
const btnSaveEl = elements.get('btnSave');
assert.strictEqual(btnSaveEl.classList.contains('wf-btn-primary'), false);
T.state.dev = {{ opened: true }};
T.state.dirty = false;
T.updateStatusUi();
assert.strictEqual(btnSaveEl.classList.contains('wf-btn-primary'), false, 'Clean/switched slot state must not highlight Save button');
assert.strictEqual(btnSaveEl.textContent, '本体に保存...');
T.state.dirty = true;
T.updateStatusUi();
assert.strictEqual(btnSaveEl.classList.contains('wf-btn-primary'), true, 'Dirty state must highlight Save button with blue border');
assert.strictEqual(btnSaveEl.textContent, '本体に保存... *');
T.state.dirty = false;
T.updateStatusUi();
assert.strictEqual(btnSaveEl.classList.contains('wf-btn-primary'), false);
T.state.dev = null;
T.updateStatusUi();

// EQ graph canvas must be removed; mouse-wheel value increment/decrement must be disabled on focused controls
assert.strictEqual(htmlIds.has('eqCanvas'), false, 'eqCanvas must be completely removed');
assert.strictEqual(elements.has('lblModalPeak'), true, 'Peak headroom readout must remain');

const mockNumInput = {{ tagName: 'INPUT', type: 'number' }};
let wheelPrevented = false;
globalThis.document.activeElement = mockNumInput;
T.blockWheelValueChange({{ target: mockNumInput, preventDefault: () => {{ wheelPrevented = true; }} }});
assert.strictEqual(wheelPrevented, true, 'Wheel on focused number input must be prevented');
let unfocusedPrevented = false;
globalThis.document.activeElement = null;
T.blockWheelValueChange({{ target: mockNumInput, preventDefault: () => {{ unfocusedPrevented = true; }} }});
assert.strictEqual(unfocusedPrevented, false, 'Wheel on unfocused number input must allow normal page scroll');

// Mock WebUSB PICOBOOT device to verify rebootPicobootDeviceNormal sends 0x01 (EXCLUSIVE) + 0x0a (PC_REBOOT2 dFlags=0) and zero erase/write
(async () => {{
  const sentCmds = [];
  const mockUsb = {{
    productId: 0x000f,
    configuration: {{
      interfaces: [{{
        interfaceNumber: 1,
        alternates: [{{
          interfaceClass: 0xff,
          endpoints: [{{ direction: 'out', endpointNumber: 2 }}, {{ direction: 'in', endpointNumber: 3 }}]
        }}]
      }}]
    }},
    open: async () => {{}},
    selectConfiguration: async () => {{}},
    claimInterface: async () => {{}},
    controlTransferOut: async () => ({{ status: 'ok' }}),
    transferOut: async (_ep, buf) => {{
      sentCmds.push(new Uint8Array(buf.slice ? buf.slice(0) : buf));
      return {{ status: 'ok', bytesWritten: buf.byteLength }};
    }},
    transferIn: async () => ({{ status: 'ok', data: new DataView(new ArrayBuffer(0)) }}),
    close: async () => {{}}
  }};
  await T.rebootPicobootDeviceNormal(mockUsb, 'TX');
  assert.strictEqual(sentCmds.length, 2);
  const c0 = new DataView(sentCmds[0].buffer);
  const c1 = new DataView(sentCmds[1].buffer);
  assert.strictEqual(c0.getUint8(8), 0x01); // PC_EXCLUSIVE_ACCESS
  assert.strictEqual(c1.getUint8(8), 0x0a); // PC_REBOOT2
  assert.strictEqual(c1.getUint32(16, true), 0x10); // REBOOT2_FLAG_REBOOT_TYPE_NORMAL | REBOOT2_FLAG_REBOOT_TO_ARM
  assert.strictEqual(c1.getUint32(20, true), 150);
  assert.strictEqual(c1.getUint32(24, true), 0);
  await runHidRegression();
  console.log(JSON.stringify({{ node_ran: true, missing_ids: missingIds.length, tested_sectors: secs.length, normal_reboot_tested: true }}));
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(harness)
        tmp_path = tf.name
    try:
        proc = subprocess.run([node_exe, tmp_path], capture_output=True, text=True)
        if proc.returncode != 0:
            raise AssertionError(f"Node JS test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return json.loads(proc.stdout.strip())
    finally:
        pathlib.Path(tmp_path).unlink(missing_ok=True)


def main() -> int:
    text = WEB_HTML.read_text(encoding="utf-8")
    head = "\n".join(text.splitlines()[:6])
    assert "SPDX-License-Identifier: MIT" in head, "Missing SPDX MIT header in web/index.html"
    assert "Copyright (c) 2026 mugicha_xtx" in head, "Missing Copyright header in web/index.html"

    emojis = check_no_emojis(text)
    assert not emojis, f"Emojis prohibited in Adrenalin UI: {emojis[:5]}"

    # Ensure no external URLs anywhere in CSS or HTML/JS
    ext_urls = re.findall(r"https?://[^\s'\"<>)]+", text, flags=re.IGNORECASE)
    assert not ext_urls, f"External URLs prohibited in self-contained web tool: {ext_urls}"

    inspector = DomInspector()
    inspector.feed(text)
    assert not inspector.duplicate_ids, f"Duplicate HTML IDs: {inspector.duplicate_ids}"
    assert not inspector.external_attrs, f"External attributes prohibited: {inspector.external_attrs}"
    assert inspector.csp == EXPECTED_CSP, f"CSP mismatch: {inspector.csp!r} != {EXPECTED_CSP!r}"
    assert len(inspector.scripts) == 1, f"Expected exactly 1 inline script, found {len(inspector.scripts)}"

    js_code = inspector.scripts[0]

    # Static check: every $('someId') literal in JS must exist in HTML IDs
    static_ids = set(re.findall(r"\$\(\s*'([A-Za-z0-9_-]+)'\s*\)", js_code))
    missing_static = sorted(static_ids - inspector.ids)
    assert not missing_static, f"Static $('id') missing from HTML: {missing_static}"

    # Static check: every data-i18n key in HTML must exist in both ja and en dictionaries
    i18n_keys = set(re.findall(r'data-i18n="([A-Za-z0-9_]+)"', text))
    for k in sorted(i18n_keys):
        assert re.search(rf"\b{re.escape(k)}\s*:", js_code), f"Missing i18n key in JS: {k}"

    node_res = run_node_js_tests(js_code, inspector.ids, i18n_keys)
    print(json.dumps({
        "web_tool_test": "passed",
        "html_ids": len(inspector.ids),
        "checked_i18n_keys": len(i18n_keys),
        **node_res,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
