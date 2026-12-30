# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
"""Automated security, DOM integrity, and JS protocol/math test for web/index.html."""

import base64
import html.parser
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

sys.dont_write_bytecode = True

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
        self.id_attrs = {}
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
            self.id_attrs[el_id] = attr_map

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
                is_inline_icon = (
                    attr_map.get("rel", "").strip().lower() == "icon"
                    and re.match(r"^data:image/png;base64,[A-Za-z0-9+/=]+\Z", v)
                )
                if is_inline_icon:
                    raw_png = base64.b64decode(v.split(",", 1)[1], validate=True)
                    assert raw_png.startswith(b"\x89PNG\r\n\x1a\n") and raw_png.endswith(b"IEND\xaeB`\x82"), (
                        "Invalid inline PNG favicon payload"
                    )
                else:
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
    slot: 0, savedSlot: 0, saves: 100, lastOpId: 0, master: -4500, liveName: 'xm6',
    micSend: false, savedMicSend: false, obsActive: false, rxBcd: 0x0100,
    names: ['xm6', 'paraII', 'Profile 3', 'Profile 4', 'Profile 5', 'Profile 6'],
    slotMasters: [-4500, -4500, -4500, -4500, -4500, -4500],
    band2GainX100: 0,
    slotBand2Gains: [0, 0, 0, 0, 0, 0],
    page: 0, cmds: [], failSwitch: false, ignoreSwitch: false, ignoreSave: false, failSendOnce: false, delay: 3
  };
  const enc = (s) => Array.from(new TextEncoder().encode(s));
  const isSlotDirty = () => (
    fw.master !== fw.slotMasters[fw.slot] ||
    fw.liveName !== fw.names[fw.slot] ||
    fw.band2GainX100 !== fw.slotBand2Gains[fw.slot]
  );
  const isBootDirty = () => (fw.slot !== fw.savedSlot || fw.micSend !== fw.savedMicSend);
  function page(p) {
    const buf = new Uint8Array(63);
    const dv = new DataView(buf.buffer);
    buf.set([0x55, 0x41, 0x50, 0x32], 0);
    buf[4] = 2; buf[5] = p;
    if (p === 0) {
      const sDirty = isSlotDirty();
      const bDirty = isBootDirty();
      const anyDirty = sDirty || bDirty;
      buf[6] = 0x08 | 0x10 | 0x40 | (fw.obsActive ? 0x01 : 0) | (anyDirty ? 0x80 : 0);
      buf[7] = (fw.slot & 0x07) | (sDirty ? 0x08 : 0) | (bDirty ? 0x10 : 0);
      dv.setInt16(8, fw.master, true);
      dv.setUint16(10, fw.lastOpId, true);
      dv.setUint32(48, fw.saves, true);
      dv.setUint16(60, fw.rxBcd, true);
      buf[62] = fw.micSend ? 0x02 : 0x00;
    } else if (p === 1) {
      buf.set(enc(fw.liveName), 8);
    } else if (p >= 2 && p <= 7) {
      dv.setInt16(10, fw.slotMasters[p - 2], true);
      buf.set(enc(fw.names[p - 2]), 24);
    } else if (p >= 8 && p <= 10) {
      const n = p === 10 ? 3 : 4;
      for (let k = 0; k < n; k++) {
        const bandIdx = (p - 8) * 4 + k;
        const o = 8 + k * 12;
        buf[o] = 0; buf[o + 1] = 1;
        dv.setInt16(o + 2, bandIdx === 2 ? fw.band2GainX100 : 0, true);
        dv.setFloat32(o + 4, 1000, true);
        dv.setFloat32(o + 8, 1.41, true);
      }
    }
    return new DataView(buf.buffer);
  }
  const dev = {
    opened: true,
    fw,
    close: async () => { dev.opened = false; },
    sendFeatureReport: async (_id, data) => {
      await sleep(fw.delay);
      const b = Array.from(data);
      // B-06: verify 63-byte framing marker (0xB2) + non-zero tag + IEEE CRC32 on every command
      assert.strictEqual(b.length, 63);
      assert.strictEqual(b[56], 0xb2, 'HID command must include framing marker 0xB2');
      const tag = b[57] | (b[58] << 8);
      assert(tag !== 0, 'HID command tag must be non-zero');
      const gotCrc = ((b[59]) | (b[60] << 8) | (b[61] << 16) | (b[62] << 24)) >>> 0;
      assert.strictEqual(gotCrc, T.crc32Bytes(data, 59), 'HID command CRC32 mismatch');
      if (fw.failSendOnce) { fw.failSendOnce = false; throw new Error('injected send error'); }
      fw.cmds.push(b);
      if (b[0] === 0x10) fw.page = b[1];
      else if (b[0] === 0x21) { fw.micSend = b[1] === 1; }
      else if (b[0] === 0x30) {
        if (fw.failSwitch) throw new Error('boom');
        if (!fw.ignoreSwitch && b[1] < 6) {
          fw.slot = b[1];
          fw.liveName = fw.names[fw.slot];
          fw.master = fw.slotMasters[fw.slot];
          fw.band2GainX100 = fw.slotBand2Gains[fw.slot];
        }
      } else if (b[0] === 0x31) {
        const name = decodeName(b, 2);
        if (b[1] === 0xff) fw.liveName = name;
        else if (!fw.ignoreSave) {
          fw.names[b[1]] = name;
          if (b[1] === fw.slot) fw.liveName = name;
          fw.saves++;
          fw.lastOpId = tag;
        }
      } else if (b[0] === 0x40) {
        fw.master = ((b[2] | (b[3] << 8)) << 16) >> 16;
      } else if (b[0] === 0x41) {
        if (b[1] === 2) fw.band2GainX100 = ((b[4] | (b[5] << 8)) << 16) >> 16;
      } else if (b[0] === 0x50) {
        assert(b[2] < 6, 'B-07: invalid slot must never be sent');
        if (!fw.ignoreSave) {
          const slot = b[2];
          if (b[3] === 1 && b[4]) fw.names[slot] = decodeName(b, 4);
          else if (slot === fw.slot) fw.names[slot] = fw.liveName;
          fw.slotMasters[slot] = fw.master;
          fw.slotBand2Gains[slot] = fw.band2GainX100;
          fw.slot = slot;
          fw.savedSlot = slot;
          fw.savedMicSend = fw.micSend;
          fw.liveName = fw.names[slot];
          fw.saves++;
          fw.lastOpId = tag;
        }
      } else if (b[0] === 0x51 && b[1] === 0xa5) {
        const sDirty = isSlotDirty();
        const target = sDirty ? fw.slot : fw.savedSlot;
        fw.micSend = fw.savedMicSend;
        fw.slot = target;
        fw.liveName = fw.names[target];
        fw.master = fw.slotMasters[target];
        fw.band2GainX100 = fw.slotBand2Gains[target];
      } else if (b[0] === 0x52 && b[1] === 0xa5) {
        if (b[2] === 1) {
          if (!fw.ignoreSave) {
            fw.slot = 0; fw.savedSlot = 0; fw.micSend = false; fw.savedMicSend = false;
            fw.slotMasters.fill(-4500); fw.slotBand2Gains.fill(0);
            fw.master = -4500; fw.band2GainX100 = 0;
            fw.names = ['Profile 1', 'Profile 2', 'Profile 3', 'Profile 4', 'Profile 5', 'Profile 6'];
            fw.liveName = 'Profile 1';
            fw.saves++; fw.lastOpId = tag;
          }
        } else if (b[2] === 0) {
          fw.master = -4500;
          fw.band2GainX100 = 0;
          fw.liveName = `Profile ${fw.slot + 1}`;
        }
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

  // --- High-2: Help text must describe RAM-immediate mic toggle + explicit Save (never claim auto-save on toggle)
  assert(!T.HELP_TOPICS_BY_LANG.ja[1].body.includes('切り替えた時点でミキサー本体に記憶され'), 'JA help must not claim mic toggle auto-saves');
  assert(!T.HELP_TOPICS_BY_LANG.en[1].body.includes('Toggling saves immediately'), 'EN help must not claim mic toggle auto-saves');
  assert(T.HELP_TOPICS_BY_LANG.ja[1].body.includes('ライン (Mic to Switch2)'), 'JA help must use updated Line (Mic to Switch2) label');
  assert(!T.HELP_TOPICS_BY_LANG.ja[1].body.includes('Biwamasu Mic to Switch2'), 'JA help must not retain old Biwamasu Mic to Switch2 label');
  assert(T.HELP_TOPICS_BY_LANG.en[1].body.includes('Line (Mic to Switch2)'), 'EN help must use updated Line (Mic to Switch2) label');
  assert(!T.HELP_TOPICS_BY_LANG.en[1].body.includes('Biwamasu Mic to Switch2'), 'EN help must not retain old Biwamasu Mic to Switch2 label');

  // --- Profile switch must finish (old code self-deadlocked in waitForSaveIncrement) and UI must follow the device
  let dev = makeFakeMixer();
  T.state.dev = dev;
  await withDeadline(T.syncFullDeviceState(), 4000, 'initial sync hung');
  assert.strictEqual(T.state.activeSlot, 0);
  assert.strictEqual(T.state.liveName, 'xm6');
  assert.strictEqual(T.state.dirty, false);
  assert.strictEqual(T.state.slotDirty, false);
  let confirmCalls = 0;
  globalThis.confirm = () => { confirmCalls++; return true; };
  await withDeadline(T.switchSlot(1), 6000, 'switchSlot deadlocked');
  assert.strictEqual(T.state.activeSlot, 1);
  assert.strictEqual(T.state.liveName, 'paraII');
  assert.strictEqual(sel.value, '1');
  assert.strictEqual(confirmCalls, 0, 'High-1: switching from clean slot must not prompt');
  assert.strictEqual(T.state.dirty, true, 'High-1: RAM slot switch differs from savedSlot so bootDirty makes state.dirty true');
  assert.strictEqual(T.state.slotDirty, false, 'High-1: unedited switched slot must keep slotDirty false');
  // Switching again across unedited slots (1 -> 2) must NOT trigger discard prompt!
  await withDeadline(T.switchSlot(2), 6000, 'second unedited switchSlot hung');
  assert.strictEqual(confirmCalls, 0, 'High-1: switching away from unedited RAM-switched slot must not prompt');
  assert.strictEqual(T.state.activeSlot, 2);
  // Clicking Revert (0x51 0xa5) when !slotDirty must restore savedSlot (0) and clear dirty!
  await withDeadline(T.revertUnsavedChanges(), 6000, 'revertUnsavedChanges hung');
  assert.strictEqual(T.state.activeSlot, 0, 'High-1: Revert on unedited switched slot must restore savedSlot');
  assert.strictEqual(T.state.dirty, false, 'High-1: Revert must clear dirty');
  // Switch back to slot 1 for subsequent tests, and verify editing slot 1 DOES prompt on switchSlot
  await withDeadline(T.switchSlot(1), 6000, 'switchSlot back to 1 hung');
  assert.strictEqual(confirmCalls, 0);
  T.state.masterDb = -38;
  T.scheduleParamsSend();
  await sleep(40);
  await withDeadline(T.syncFullDeviceState(), 4000, 'sync after master edit hung');
  assert.strictEqual(T.state.slotDirty, true, 'High-1: edited slot must set slotDirty true');
  globalThis.confirm = () => { confirmCalls++; return false; };
  await withDeadline(T.switchSlot(2), 6000, 'canceled dirty switchSlot hung');
  assert.strictEqual(confirmCalls, 1, 'High-1: switching away from edited slot must prompt');
  assert.strictEqual(T.state.activeSlot, 1, 'canceling dirty prompt must stay on slot 1');
  globalThis.confirm = () => true;
  // Revert on edited slot 1 restores slot 1 saved master (-45.0 dB) without jumping back to slot 0
  await withDeadline(T.revertUnsavedChanges(), 6000, 'revertUnsavedChanges on edited slot hung');
  assert.strictEqual(T.state.activeSlot, 1);
  assert.strictEqual(T.state.masterDb, -45);
  assert.strictEqual(T.state.slotDirty, false);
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
    'Filter 1: ON PK Fc 1000 Hz Gain 0,024 dB Q 1.41',
    'Preamp: -24,0 dB\nFilter 1: ON PK Fc 1000 Hz Gain 24.0 dB Q 1.41',
    'If: true\nFilter 1: ON PK Fc 1000 Hz Gain 10.0 dB Q 1.41\nElse:\nFilter 2: ON PK Fc 1000 Hz Gain 10.0 dB Q 1.41\nEndIf:',
    'Device: Headphones\nFilter 1: ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41',
    'Preamp -6.0 dB\nFilter 1: ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41',
    'Pre-amp: -6.0 dB\nFilter 1: ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41',
    'Filter 1 ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41',
    'Filter 1: ON PK Fc 1000 Hz Gain 2.0 dB BW Oct 0',
    'Filter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q ...',
    'Filter 1: ON HP Fc 80 Hz',
    'Filter 1: ON PK Fc'
  ]) {
    assert.throws(() => T.parseEqText(bad, false), undefined, `must reject: ${bad}`);
  }

  // --- #18: Benign 'Device: all', fenced AI blocks with comments/prose, and .peace INI rejections
  const devAll = T.parseEqText('```txt\n- 低音を整える設定\nDevice: all\nPreamp: -3.5 dB // headroom\nFilter 1: ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41 // mid\n```\n', false);
  assert.strictEqual(devAll.preampDb, -3.5);
  assert.strictEqual(devAll.bands[0].fc, 1000);
  assert.throws(() => T.parseEqText('[General]\nGraphicEQ=1\n[Frequencies]\nFrequency1=1000\n[Gains]\nGain1=3\n', true), /GraphicEQ/);
  assert.throws(() => T.parseEqText('[Speakers]\nSpeakerId0=L\n[Frequencies]\nFrequency1=1000\n[Gains]\nGain1=3\n', true), /Speakers|スピーカー/);

  // --- D-01 & #16: Peak search must not miss narrow Q=20, HSC 18kHz Q20, or sub-10 Hz LSC 10 Hz Q20 resonance
  const savedBands = T.state.bands.map(b => Object.assign({}, b));
  const savedPre = T.state.preampDb;
  T.state.preampDb = 0;
  for (const fc of [15, 22000, 3333]) {
    T.state.bands = T.state.bands.map(b => Object.assign({}, b, { enabled: false, gain: 0 }));
    T.state.bands[5] = { type: 0, enabled: true, fc, gain: 12, q: 20 };
    const pk = T.computeEqPeaks();
    assert(pk.rawPeak > 11.9, `peak at ${fc} Hz underestimated: ${pk.rawPeak}`);
  }
  T.state.bands = T.state.bands.map(b => Object.assign({}, b, { enabled: false, gain: 0 }));
  T.state.bands[10] = { type: 2, enabled: true, fc: 18000, gain: 6, q: 20 };
  const hscPk = T.computeEqPeaks();
  assert(hscPk.rawPeak > 26.02 && hscPk.rawPeak < 26.03, `D-01 HSC 18kHz Q20 resonance missed: ${hscPk.rawPeak}`);
  T.state.bands = T.state.bands.map(b => Object.assign({}, b, { enabled: false, gain: 0 }));
  T.state.bands[0] = { type: 1, enabled: true, fc: 10, gain: 24, q: 20 };
  const lsc10Pk = T.computeEqPeaks();
  assert(lsc10Pk.rawPeak > 36.0, `#16 LSC 10Hz +24dB Q20 sub-10Hz peak underestimated: ${lsc10Pk.rawPeak}`);
  T.state.bands = savedBands;
  T.state.preampDb = savedPre;

  // --- M-04: Mic Send status reflects actual PCM streaming (ext bit 6), not just Switch2 mic alt=1
  dev = makeFakeMixer();
  T.state.dev = dev;
  const p0Mute = new Uint8Array(63);
  const dvMute = new DataView(p0Mute.buffer);
  dvMute.setUint8(6, 0x08 | 0x10 | 0x20); // rxOk | txOk | swMic
  dvMute.setUint8(62, 0x02 | (8 << 2));    // micSendEnabled=1, userMute mic=1, micStreaming=0
  T.parsePage0(dvMute, false, false);
  assert.strictEqual(T.state.links.micStreaming, false);
  assert(elements.get('lblMicSendStatus').textContent.includes('ミュート'), 'M-04: muted mic must not show Sending');
  dvMute.setUint8(62, 0x02 | 0x40);        // micSendEnabled=1, unmuted, micStreaming=1
  T.parsePage0(dvMute, false, false);
  assert.strictEqual(T.state.links.micStreaming, true);
  assert(elements.get('lblMicSendStatus').textContent.includes('送信中'), 'M-04: active PCM must show Sending');

  // --- C-01 / #11: HID cancel/absence must NEVER auto-flash or blindly fall through to an existing BOOTSEL board
  {
    const prevUsb = navigator.usb;
    const prevHid = navigator.hid;
    let usbRequested = false;
    let openedOther = false;
    const otherBoardInBootsel = {
      vendorId: 0x2e8a, productId: 0x000f,
      open: async () => { openedOther = true; throw new Error('must not auto-open wrong board'); }
    };
    Object.defineProperty(globalThis, 'navigator', {
      configurable: true,
      value: Object.assign({}, navigator, {
        hid: { getDevices: async () => [], requestDevice: async () => [] },
        usb: {
          getDevices: async () => [otherBoardInBootsel],
          requestDevice: async () => { usbRequested = true; const e = new Error('cancel'); e.name = 'NotFoundError'; throw e; }
        }
      })
    });
    const txImg = Uint8Array.from(txRoleBytes);
    await T.flashViaWebUsb(txImg.buffer, 'TX');
    assert.strictEqual(openedOther, false, 'C-01: must never auto-flash existing BOOTSEL device when TX was not rebooted');
    assert.strictEqual(usbRequested, false, '#11: HID cancel/miss must not blindly fall through to WebUSB requestDevice');
    Object.defineProperty(globalThis, 'navigator', {
      configurable: true,
      value: Object.assign({}, navigator, { hid: prevHid, usb: prevUsb })
    });
  }

  // --- #11 & #12: PICOBOOT pre-erase role mismatch guard + boot sector 0x10000000 erased first & written LAST
  {
    function makeMockPicobootUsb(initialFlashMap) {
      const ops = [];
      const flash = new Map();
      for (const [addr, data] of initialFlashMap) flash.set(addr, Uint8Array.from(data));
      let pendingCmd = null;
      return {
        ops,
        usb: {
          productId: 0x000f,
          configuration: {
            interfaces: [{
              interfaceNumber: 1,
              alternates: [{
                interfaceClass: 0xff,
                endpoints: [{ direction: 'out', endpointNumber: 2 }, { direction: 'in', endpointNumber: 3 }]
              }]
            }]
          },
          open: async () => {},
          selectConfiguration: async () => {},
          claimInterface: async () => {},
          controlTransferOut: async () => ({ status: 'ok' }),
          transferOut: async (_ep, buf) => {
            const u8 = new Uint8Array(buf.buffer ? buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength) : buf.slice(0));
            if (u8.byteLength === 32 && new DataView(u8.buffer).getUint32(0, true) === 0x431fd10b) {
              const dv = new DataView(u8.buffer);
              const cmdId = dv.getUint8(8);
              const addr = dv.getUint32(16, true);
              const len = dv.getUint32(20, true);
              pendingCmd = { cmdId, addr, len };
              ops.push({ cmdId, addr, len });
              if (cmdId === 0x03) {
                const blank = new Uint8Array(4096); blank.fill(0xff);
                flash.set(addr, blank);
              }
            } else if (pendingCmd && pendingCmd.cmdId === 0x05 && u8.byteLength === 4096) {
              flash.set(pendingCmd.addr, u8);
            }
            return { status: 'ok', bytesWritten: u8.byteLength };
          },
          transferIn: async (_ep, len) => {
            if (pendingCmd && pendingCmd.cmdId === 0x84 && len === 4096) {
              const sec = flash.get(pendingCmd.addr) || new Uint8Array(4096).fill(0xff);
              return { status: 'ok', data: new DataView(sec.buffer.slice(0)) };
            }
            return { status: 'ok', data: new DataView(new ArrayBuffer(0)) };
          },
          close: async () => {}
        }
      };
    }

    // Wrong-board test: existing Flash has RX signature; flashing TX must fail BEFORE any 0x03 ERASE
    const rxExisting = new Uint8Array(4096).fill(0xff);
    rxExisting.set(Buffer.from('Biwamasu Mixer\x00', 'latin1'), 64);
    const wrongBoard = makeMockPicobootUsb([[0x10000000, rxExisting]]);
    const txSec = new Uint8Array(4096).fill(0xff);
    txSec.set(Buffer.from('Biwamasu Mixer TX\x00', 'latin1'), 64);
    await assert.rejects(
      T.executePicobootSectors(wrongBoard.usb, [[0x10000000, txSec]], 'TX'),
      /Wrong board|別の基板/
    );
    assert.strictEqual(wrongBoard.ops.filter(o => o.cmdId === 0x03).length, 0, '#11: wrong-role flash must issue 0 erase commands');
    assert.strictEqual(elements.get('btnContinueWebUsb').style.display, 'inline-flex', '#12: failed write must preserve retry button');

    // Boot-sector-last order test on 2-sector image (0x10000000 + 0x10001000) on virgin Flash
    const virgin = makeMockPicobootUsb([]);
    const sec0 = new Uint8Array(4096).fill(0xaa);
    const sec1 = new Uint8Array(4096).fill(0xbb);
    await T.executePicobootSectors(virgin.usb, [[0x10000000, sec0], [0x10001000, sec1]], 'TX');
    const erases = virgin.ops.filter(o => o.cmdId === 0x03).map(o => o.addr);
    const writes = virgin.ops.filter(o => o.cmdId === 0x05).map(o => o.addr);
    const readsAfterErase = virgin.ops.slice(virgin.ops.findIndex(o => o.cmdId === 0x03)).filter(o => o.cmdId === 0x84).map(o => o.addr);
    assert.deepStrictEqual(erases, [0x10000000, 0x10001000], '#12: boot sector 0x10000000 must be erased first');
    assert.deepStrictEqual(writes, [0x10001000, 0x10000000], '#12: boot sector 0x10000000 must be written LAST');
    assert.deepStrictEqual(readsAfterErase, [0x10001000, 0x10000000], '#12: body sector must verify before boot sector write/verify');
    assert.strictEqual(virgin.ops[virgin.ops.length - 1].cmdId, 0x0a, '#12: final op must be PC_REBOOT2');

    // RX post-flash auto-reconnect timeout/miss must guide manual connection instead of hanging on "Reconnecting..."
    const prevNavRx = globalThis.navigator;
    try {
      Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { usb: prevNavRx.usb } });
      const virginRx = makeMockPicobootUsb([]);
      await T.executePicobootSectors(virginRx.usb, [[0x10000000, sec0]], 'RX');
      assert(elements.get('fwLog').textContent.includes('接続する'), 'RX auto-reconnect miss must guide manual Connect');
    } finally {
      Object.defineProperty(globalThis, 'navigator', { configurable: true, value: prevNavRx });
    }
  }

  // --- #11: Confirmation modal must not be overwritten while already open
  {
    T.closeModal('modalFlashConfirm');
    let firstRan = false, secondRan = false;
    assert.strictEqual(T.askFlashConfirmation({ title: 'First', lead: 'L1', notes: 'N1', actionLabel: 'Go1', onConfirm: () => { firstRan = true; } }), true);
    assert.strictEqual(T.askFlashConfirmation({ title: 'Second', lead: 'L2', notes: 'N2', actionLabel: 'Go2', onConfirm: () => { secondRan = true; } }), false);
    assert.strictEqual(elements.get('dlgFlashTitle').textContent, 'First');
    T.closeModal('modalFlashConfirm');
    assert.strictEqual(firstRan || secondRan, false);
  }

  // --- #14: HID write failure must clear unsentParams and allow subsequent pollLoop() to resync UI
  {
    dev = makeFakeMixer();
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    const origSend = dev.sendFeatureReport.bind(dev);
    let failOnce = true;
    dev.sendFeatureReport = async (id, data) => {
      if (failOnce && data[0] === 0x40) {
        failOnce = false;
        throw new Error('transient HID write failure');
      }
      return origSend(id, data);
    };
    T.state.masterDb = -10;
    T.scheduleParamsSend();
    for (let i = 0; i < 40 && (T.state.paramDebounce || T.state.pendingWrites > 0 || T.state.syncInFlight); i++) {
      await sleep(15);
    }
    assert.strictEqual(failOnce, false, `#14: injected send failure never fired (slotBusy=${T.state.slotBusy} saveBusy=${T.state.saveBusy} syncInFlight=${T.state.syncInFlight})`);
    assert.strictEqual(T.state.unsentParams, false, '#14: failed HID write must clear unsentParams');
    dev.fw.master = -2200;
    await T.pollLoop();
    assert.strictEqual(T.state.masterDb, -22, '#14: pollLoop must recover and sync device value after write failure');
  }

  // --- #15: Explicit full sync (syncInputs=true) MUST update all volumes even when a number box has focus
  {
    dev = makeFakeMixer();
    dev.fw.master = -1800;
    T.state.dev = dev;
    T.state.connSeq++;
    T.state.masterDb = -45;
    globalThis.document.activeElement = elements.get('numMaster');
    await T.syncFullDeviceState();
    globalThis.document.activeElement = null;
    assert.strictEqual(T.state.masterDb, -18, '#15: syncFullDeviceState must override focused control with real slot volume');
  }

  // --- #17: Unconnected/error AI paste must keep modal open & preserve text; valid paste clears text & closes modal; rename flushes edits
  {
    const validPaste = 'Filter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q 1.41';
    T.state.dev = null;
    T.openModal('modalAi');
    elements.get('inpAiModel').value = 'Sony WH-1000XM6';
    elements.get('inpAiGoal').value = '足音重視';
    elements.get('txtEqPaste').value = validPaste;
    elements.get('btnApplyPaste').dispatch('click');
    await sleep(10);
    assert.strictEqual(elements.get('modalAi').classList.contains('open'), true, '#17: unconnected AI paste must keep modal open');
    assert.strictEqual(elements.get('txtEqPaste').value, validPaste, '#17: unconnected AI paste must preserve txtEqPaste.value');
    assert(elements.get('lblAiMsg').textContent.length > 0, '#17: unconnected AI paste must show error message');

    // Connected parse error keeps modalAi open and preserves txtEqPaste.value
    dev = makeFakeMixer();
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    const badPaste = 'Filter 1: ON BADTYPE Fc 1000 Hz Gain 2.0 dB Q 1.41';
    elements.get('txtEqPaste').value = badPaste;
    elements.get('lblAiMsg').textContent = '';
    elements.get('btnApplyPaste').dispatch('click');
    await sleep(10);
    assert.strictEqual(elements.get('modalAi').classList.contains('open'), true, '#17: parse error must keep modalAi open');
    assert.strictEqual(elements.get('txtEqPaste').value, badPaste, '#17: parse error must preserve txtEqPaste.value');
    assert(elements.get('lblAiMsg').textContent.length > 0, '#17: parse error must display error message');

    // Connected HID write failure keeps modalAi open and preserves txtEqPaste.value
    dev.fw.failSendOnce = true;
    elements.get('txtEqPaste').value = validPaste;
    elements.get('lblAiMsg').textContent = '';
    elements.get('btnApplyPaste').dispatch('click');
    for (let i = 0; i < 80 && (T.state.pendingWrites > 0 || T.state.syncInFlight || elements.get('lblAiMsg').textContent === ''); i++) await sleep(15);
    assert.strictEqual(elements.get('modalAi').classList.contains('open'), true, '#17: HID send error must keep modalAi open');
    assert.strictEqual(elements.get('txtEqPaste').value, validPaste, '#17: HID send error must preserve txtEqPaste.value');

    // Connected valid EQ paste applies settings, clears txtEqPaste & lblAiMsg (preserving model/goal), and closes modalAi
    const fullValidPaste = '# Preset: AI Footstep\nPreamp: -2.0 dB\nFilter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q 1.41';
    elements.get('txtEqPaste').value = fullValidPaste;
    elements.get('btnApplyPaste').dispatch('click');
    for (let i = 0; i < 60 && elements.get('modalAi').classList.contains('open'); i++) await sleep(10);
    assert.strictEqual(elements.get('modalAi').classList.contains('open'), false, '#17: valid AI paste must close modalAi');
    assert.strictEqual(elements.get('txtEqPaste').value, '', '#17: valid AI paste must clear txtEqPaste.value');
    assert.strictEqual(elements.get('lblAiMsg').textContent, '', '#17: valid AI paste must clear lblAiMsg');
    assert.strictEqual(elements.get('inpAiModel').value, 'Sony WH-1000XM6', '#17: valid AI paste must preserve inpAiModel');
    assert.strictEqual(elements.get('inpAiGoal').value, '足音重視', '#17: valid AI paste must preserve inpAiGoal');
    assert.strictEqual(T.state.liveName, 'AI Footstep', '#17: valid AI paste must apply preset name');
    elements.get('inpAiModel').value = '';
    elements.get('inpAiGoal').value = '';

    // Rename flushes pending debounced edits instead of dropping them
    dev = makeFakeMixer();
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    dev.fw.cmds.length = 0;
    T.state.masterDb = -25;
    T.scheduleParamsSend();
    globalThis.prompt = () => 'FlushedName';
    await withDeadline(T.promptRenameSlot(0), 6000, 'promptRenameSlot hung');
    const idxPar = idxOf(dev.fw.cmds, 0x40), idxRen = idxOf(dev.fw.cmds, 0x31);
    assert(idxPar >= 0 && idxRen >= 0 && idxPar < idxRen, '#17: rename must flush pending 0x40 before 0x31');
  }

  // --- #20: fetchSameOriginUf2 404 + fw-status.json yields user-friendly pending-PID message (no raw HTTP 404)
  {
    const prevFetch = globalThis.fetch;
    globalThis.fetch = async (url) => {
      if (String(url).includes('fw-status.json')) {
        return { ok: true, status: 200, json: async () => ({ uf2Hosted: false, reason: 'pending_official_pid' }) };
      }
      return { ok: false, status: 404 };
    };
    await assert.rejects(T.fetchSameOriginUf2('biwamasu-mixer-rx.uf2'), (err) => {
      assert(!/HTTP 404/.test(err.message), 'must not expose raw HTTP 404');
      assert(/PID/.test(err.message), 'must explain pending PID / local .uf2');
      assert(err.message.includes('.uf2 ファイルを選択して書き込む...') || err.message.includes('Choose .uf2 File...'),
        `fetchSameOriginUf2 message must match current UI button label, got: ${err.message}`);
      return true;
    });
    globalThis.fetch = prevFetch;
  }

  // --- B-08: disconnectMixer closes modalSave and prevents stale save onto another device
  dev = makeFakeMixer();
  T.state.dev = dev;
  T.state.connSeq++;
  T.openSaveDialog(0);
  assert.strictEqual(elements.get('modalSave').classList.contains('open'), true);
  await T.disconnectMixer();
  assert.strictEqual(elements.get('modalSave').classList.contains('open'), false);

  // --- M-06: 3 consecutive pollLoop timeouts disconnect even if dev.opened stays true
  dev = makeFakeMixer();
  dev.receiveFeatureReport = async () => { throw new Error('timeout'); };
  T.state.dev = dev;
  T.state.connSeq++;
  await T.pollLoop();
  assert(T.state.dev !== null);
  await T.pollLoop();
  assert(T.state.dev !== null);
  await T.pollLoop();
  assert.strictEqual(T.state.dev, null, 'M-06: 3 consecutive poll failures must disconnect');

  // --- P2-01: Rapid band edit arriving while sendWholeEqState is awaiting HID must NOT be lost
  {
    dev = makeFakeMixer();
    dev.fw.delay = 25;
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    dev.fw.cmds.length = 0;
    T.state.bands[0].gain = 5.0;
    const wholeP = T.sendWholeEqState(null);
    await sleep(10); // while 0x42 chunks are in flight
    T.state.bands[0].gain = 12.0;
    T.scheduleBandSend(0);
    await withDeadline(wholeP, 4000, 'sendWholeEqState hung');
    for (let i = 0; i < 40 && (T.state.bandDebounce || T.state.pendingWrites > 0 || T.state.pendingBands.size > 0); i++) {
      await sleep(20);
    }
    const band0Cmds = dev.fw.cmds.filter(c => c[0] === 0x41 && c[1] === 0);
    assert(band0Cmds.length >= 1, 'P2-01: newer band edit (+12 dB) must be flushed after sendWholeEqState');
    const lastB0 = band0Cmds[band0Cmds.length - 1];
    const sentGainX100 = ((lastB0[4] | (lastB0[5] << 8)) << 16) >> 16;
    assert.strictEqual(sentGainX100, 1200, 'P2-01: final transmitted band 0 gain must be +12.0 dB');
  }

  // --- P2-02: Silent device-side failures (slot stayed unchanged, save/rename/factory-reset unconfirmed) must alert
  {
    dev = makeFakeMixer();
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    T.state.dirty = false;
    dev.fw.ignoreSwitch = true;
    alerts.length = 0;
    await withDeadline(T.switchSlot(2), 6000, 'ignored switchSlot hung');
    dev.fw.ignoreSwitch = false;
    assert.strictEqual(T.state.activeSlot, 0);
    assert(alerts.length >= 1, 'P2-02: unconfirmed slot switch must alert the user');

    dev.fw.ignoreSave = true;
    alerts.length = 0;
    globalThis.prompt = () => 'ShouldFail';
    await withDeadline(T.promptRenameSlot(0), 6000, 'ignored rename hung');
    assert(alerts.length >= 1, 'P2-02: unconfirmed rename must alert the user');

    alerts.length = 0;
    await withDeadline(T.factoryResetAll(), 6000, 'ignored factoryResetAll hung');
    assert(alerts.length >= 1, 'P2-02: unconfirmed factoryResetAll must alert the user');
    dev.fw.ignoreSave = false;
  }

  // --- P2-03: Reloading full state while on the EQ tab must leave all 11 band inputs enabled
  {
    dev = makeFakeMixer();
    T.state.dev = dev;
    T.state.connSeq++;
    T.switchTab('eq');
    await T.syncFullDeviceState();
    for (let i = 0; i < 11; i++) {
      assert.strictEqual(elements.get(`eqOn${i}`).disabled, false, `P2-03: eqOn${i} stayed disabled after reload`);
      assert.strictEqual(elements.get(`eqGain${i}`).disabled, false, `P2-03: eqGain${i} stayed disabled after reload`);
    }
    T.switchTab('mixer');
    await T.disconnectMixer();
  }

  // --- P1-02 (Web): Active PC audio input replaces modalSave bottom hint in yellow without top confirm() popup
  {
    dev = makeFakeMixer();
    dev.fw.obsActive = true;
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    assert.strictEqual(T.state.links.obs, true);
    dev.fw.cmds.length = 0;
    let confirmCalled = false;
    globalThis.confirm = () => { confirmCalled = true; return false; };
    T.openSaveDialog(0);
    const saveHintEl = elements.get('lblSaveHint');
    assert(saveHintEl.textContent.includes('【注意: PC側で音声入力を使用中】'), 'P1-02: modalSave hint must show PC audio input warning');
    assert(!saveHintEl.textContent.includes('※保存時は数十msほど'), 'P1-02: modalSave hint must replace default bottom note');
    assert.strictEqual(saveHintEl.style.color, '#9a6700', 'P1-02: modalSave hint must use readable yellow/amber color');
    await T.confirmSaveDialog();
    assert.strictEqual(confirmCalled, false, 'P1-02: saving must NOT trigger browser confirm() popup');
    assert.strictEqual(dev.fw.cmds.filter(c => c[0] === 0x50).length, 1, 'P1-02: save must execute without popup interruption');

    let lastPromptMsg = '';
    let lastConfirmMsg = '';
    globalThis.prompt = (msg) => { lastPromptMsg = String(msg); return null; };
    globalThis.confirm = (msg) => { lastConfirmMsg = String(msg); return false; };
    await T.promptRenameSlot(0);
    assert(lastPromptMsg.includes('PC側で音声入力を使用中'), 'rename prompt must warn when PC audio input is active (ja)');
    await T.factoryResetAll();
    assert(lastConfirmMsg.includes('PC側で音声入力を使用中'), 'factoryResetAll confirm must warn when PC audio input is active (ja)');

    T.applyLang('en');
    await T.promptRenameSlot(0);
    assert(lastPromptMsg.includes('PC audio input is active'), 'rename prompt must warn when PC audio input is active (en)');
    await T.factoryResetAll();
    assert(lastConfirmMsg.includes('PC Audio Input Active'), 'factoryResetAll confirm must warn when PC audio input is active (en)');
    T.applyLang('ja');

    dev.fw.obsActive = false;
    await T.syncFullDeviceState();
    assert.strictEqual(T.state.links.obs, false);
    lastPromptMsg = '';
    lastConfirmMsg = '';
    await T.promptRenameSlot(0);
    assert(lastPromptMsg.includes('プロファイル 1 の新しい名前'), 'rename prompt must still fire when PC audio input is inactive');
    assert(!lastPromptMsg.includes('PC側で音声入力を使用中') && !lastPromptMsg.toLowerCase().includes('pc audio input'),
           'rename prompt must omit ja/en warning when PC audio input is inactive');
    await T.factoryResetAll();
    assert(lastConfirmMsg.includes('プロファイル 1〜6 の中身をすべて初期状態'), 'factoryResetAll confirm must still fire when PC audio input is inactive');
    assert(!lastConfirmMsg.includes('PC側で音声入力を使用中') && !lastConfirmMsg.toLowerCase().includes('pc audio input'),
           'factoryResetAll confirm must omit ja/en warning when PC audio input is inactive');
    globalThis.confirm = () => true;
    await T.disconnectMixer();
  }

  // --- P1-04: Failure AFTER first sector 0x10000000 erase must hide cancel-to-normal button and block rebootPicobootDeviceNormal
  {
    let eraseSeen = false;
    const failAfterEraseUsb = {
      productId: 0x000f,
      configuration: { interfaces: [{ interfaceNumber: 1, alternates: [{ interfaceClass: 0xff, endpoints: [{ direction: 'out', endpointNumber: 2 }, { direction: 'in', endpointNumber: 3 }] }] }] },
      open: async () => {},
      selectConfiguration: async () => {},
      claimInterface: async () => {},
      controlTransferOut: async () => ({ status: 'ok' }),
      transferOut: async (_ep, buf) => {
        const u8 = new Uint8Array(buf.buffer || buf, buf.byteOffset || 0, buf.byteLength || buf.length);
        if (u8.byteLength === 32 && new DataView(u8.buffer, u8.byteOffset, 32).getUint32(0, true) === 0x431fd10b) {
          const dv = new DataView(u8.buffer, u8.byteOffset, 32);
          const cmdId = dv.getUint8(8);
          if (cmdId === 0x03) {
            if (eraseSeen) throw new Error('simulated USB disconnect mid-write');
            eraseSeen = true;
          }
        }
        return { status: 'ok', bytesWritten: u8.byteLength };
      },
      transferIn: async (_ep, len) => {
        if (len === 4096) return { status: 'ok', data: new DataView(new Uint8Array(4096).fill(0xff).buffer) };
        return { status: 'ok', data: new DataView(new ArrayBuffer(0)) };
      },
      close: async () => {}
    };
    const s0 = new Uint8Array(4096).fill(0x11);
    const s1 = new Uint8Array(4096).fill(0x22);
    await assert.rejects(
      T.executePicobootSectors(failAfterEraseUsb, [[0x10000000, s0], [0x10001000, s1]], 'TX'),
      /Flash 消去|Flash erase|simulated USB/
    );
    assert.strictEqual(T.isFlashEraseActive(), true, 'P1-04: isFlashEraseActive() must be true after mid-erase failure');
    assert.strictEqual(elements.get('btnContinueWebUsb').style.display, 'inline-flex', 'P1-04: reflash button must remain visible');
    assert.strictEqual(elements.get('btnExitBootsel').style.display, 'none', 'P1-04: cancel-to-normal button MUST be hidden after erase');
    await assert.rejects(
      T.rebootPicobootDeviceNormal(failAfterEraseUsb, 'TX'),
      /消去|erase/
    );
    // Retrying flashViaWebUsb (HID chooser canceled) or hitting assertNoConcurrentBootselBeforeHidReboot MUST preserve post-erase cancel block (KNOWN_TRAPS 4-2)
    const origGetUsb = globalThis.navigator.usb.getDevices;
    const origGetHid = globalThis.navigator.hid.getDevices;
    const origReqHid = globalThis.navigator.hid.requestDevice;
    try {
      globalThis.navigator.usb.getDevices = async () => [{ vendorId: 0x2e8a, productId: 0x000f }];
      globalThis.navigator.hid.getDevices = async () => [];
      globalThis.navigator.hid.requestDevice = async () => {
        const e = new Error('User canceled');
        e.name = 'NotFoundError';
        throw e;
      };
      await T.flashViaWebUsb({ sectors: [[0x10000000, s0]], detectedRole: 'TX' }, 'TX');
      assert.strictEqual(T.isFlashEraseActive(), true, 'KNOWN_TRAPS 4-2: canceled HID retry must not clear flashEraseStarted');
      assert.strictEqual(elements.get('btnContinueWebUsb').style.display, 'inline-flex');
      assert.strictEqual(elements.get('btnExitBootsel').style.display, 'none', 'KNOWN_TRAPS 4-2: btnExitBootsel must remain hidden on retry');
      await assert.rejects(T.rebootPicobootDeviceNormal(failAfterEraseUsb, 'TX'), /消去|erase/);
      await assert.rejects(T.assertNoConcurrentBootselBeforeHidReboot('RX'), /RP2350 Boot/);
      assert.strictEqual(elements.get('btnExitBootsel').style.display, 'none', 'KNOWN_TRAPS 4-2: concurrent BOOTSEL guard must not unhide btnExitBootsel post-erase');
    } finally {
      globalThis.navigator.usb.getDevices = origGetUsb;
      globalThis.navigator.hid.getDevices = origGetHid;
      globalThis.navigator.hid.requestDevice = origReqHid;
    }
  }

  // --- 0x31 promptRenameSlot preserves bootDirty; modalSave shows persisted slot names while carrying over unsaved # Preset: name
  {
    dev = makeFakeMixer();
    T.state.dev = dev;
    T.state.connSeq++;
    await T.syncFullDeviceState();
    await withDeadline(T.switchSlot(1), 6000, 'switchSlot(1) hung');
    assert.strictEqual(T.state.dirty, true);
    assert.strictEqual(T.state.slotDirty, false);

    globalThis.prompt = () => 'RenamedFive';
    await withDeadline(T.promptRenameSlot(4), 6000, 'promptRenameSlot(4) hung');
    assert.strictEqual(T.state.slotMeta[4].name, 'RenamedFive');
    const p0AfterRen = await T.readHidPage(0);
    assert.strictEqual((p0AfterRen.getUint8(7) & 16) !== 0, true, '0x31 slot rename must preserve Page 0 boot_cfg_dirty bit');
    assert.strictEqual(T.state.slotDirty, false);
    assert.strictEqual(T.state.dirty, true, '0x31 slot rename must keep Save button dirty for unsaved slot switch');
    await withDeadline(T.revertUnsavedChanges(), 6000, 'revert after 0x31 rename hung');
    assert.strictEqual(T.state.activeSlot, 0, 'Revert after 0x31 rename must still restore saved active slot 0');
    assert.strictEqual(T.state.dirty, false);

    // Import # Preset: EarPods while on Slot 0 ('xm6'), then inspect modalSave rows & slot click behavior
    const parsedPreset = T.parseEqText('# Preset: EarPods\nPreamp: -2.0 dB\nFilter 1: ON PK Fc 1000 Hz Gain 3.0 dB Q 1.41', false);
    await withDeadline(T.applyParsedEq(parsedPreset, 'AI EQ'), 6000, 'applyParsedEq hung');
    assert.strictEqual(T.state.liveName, 'EarPods');
    assert.strictEqual(T.state.slotMeta[0].name, 'xm6');
    T.openSaveDialog(0);
    const saveRows = elements.get('saveSlotList').children;
    assert.strictEqual(saveRows.length, 6);
    assert.strictEqual(saveRows[0].children[1].textContent, 'xm6', 'modalSave row 0 must show persisted Flash name xm6');
    assert.strictEqual(elements.get('inpSaveName').value, 'EarPods', 'inpSaveName must pre-fill unsaved liveName on active slot');
    saveRows[2].dispatch('click'); // empty placeholder 'Profile 3'
    assert.strictEqual(elements.get('inpSaveName').value, 'EarPods', 'clicking empty placeholder slot must carry over unsaved # Preset: name');
    saveRows[1].dispatch('click'); // named slot 'paraII'
    assert.strictEqual(elements.get('inpSaveName').value, 'paraII', 'clicking named slot must show that slot existing name');
    T.closeModal('modalSave');
    await T.disconnectMixer();
  }

  // --- Dynamic i18n refresh (eqSourceLabel, diagClips, txtEqPaste placeholder, eqFilterBtns titles, Help Topic 4)
  {
    T.markManualEqLabel();
    T.applyLang('ja');
    assert(elements.get('lblEqSummary').textContent.includes('手動調整'));
    T.applyLang('en');
    assert(elements.get('lblEqSummary').textContent.includes('Edited') && !elements.get('lblEqSummary').textContent.includes('手動調整'),
      `Expected English Edited label after applyLang('en'), got: ${elements.get('lblEqSummary').textContent}`);
    assert.strictEqual(elements.get('diagClips').textContent, '0');
    assert(/Custom EQ/.test(elements.get('txtEqPaste').placeholder));
    assert(/Filter:.*click to switch/.test(T.eqFilterBtns[0].title));
    assert(/Flash消去/.test(T.HELP_TOPICS_BY_LANG.ja[3].body), 'Help JA topic 4 must clarify pre-erase vs post-erase');
    assert(/Before Flash erase/i.test(T.HELP_TOPICS_BY_LANG.en[3].body), 'Help EN topic 4 must clarify pre-erase vs post-erase');
    assert.strictEqual(T.I18N.ja.btn_load_peace, 'ファイルから読込...');
    assert.strictEqual(T.I18N.ja.btn_open_ai, 'AIで作る・貼付...');
    assert.strictEqual(T.I18N.ja.btn_open_detail, '手動で調整');
    assert.strictEqual(T.I18N.en.btn_load_peace, 'Load File...');
    assert.strictEqual(T.I18N.en.btn_open_ai, 'AI Assist / Paste...');
    assert.strictEqual(T.I18N.en.btn_open_detail, 'Adjust Sliders');
    assert(T.HELP_TOPICS_BY_LANG.ja[2].body.includes('ファイルから読込...') && T.HELP_TOPICS_BY_LANG.ja[2].body.includes('AIで作る・貼付...'),
      'Help JA topic 3 must reference updated EQ button labels');
    assert(!T.HELP_TOPICS_BY_LANG.ja[2].body.includes('「ファイル読込...」') && !T.HELP_TOPICS_BY_LANG.ja[2].body.includes('AI・テキスト貼付...'),
      'Help JA topic 3 must not retain old EQ button labels');
    assert(T.HELP_TOPICS_BY_LANG.en[2].body.includes('Load File...') && T.HELP_TOPICS_BY_LANG.en[2].body.includes('AI Assist / Paste...'),
      'Help EN topic 3 must reference updated EQ button labels');
    assert(!T.HELP_TOPICS_BY_LANG.en[2].body.includes('AI / Paste Text...'),
      'Help EN topic 3 must not retain old AI button label');
    T.applyLang('ja');

    // Full-screen unsupported browser / mobile / insecure view + JP/EN toggle
    const origNav = globalThis.navigator;
    const origSecure = globalThis.window.isSecureContext;
    try {
      assert.strictEqual(elements.get('mainWinForm').classList.contains('is-unsupported'), false, 'supported browser must not show unsupported screen');
      Object.defineProperty(globalThis, 'navigator', {
        configurable: true,
        value: { userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0', maxTouchPoints: 0 }
      });
      T.refreshBrowserWarning();
      assert.strictEqual(T.getUnsupportedReason(), 'browser');
      assert.strictEqual(elements.get('mainWinForm').classList.contains('is-unsupported'), true, 'desktop Firefox must activate full-screen unsupported view');
      assert(elements.get('unsupTitle').textContent.includes('WebHID に対応していません'));
      T.applyLang('en');
      assert(elements.get('unsupTitle').textContent.includes('Does Not Support WebHID'));

      Object.defineProperty(globalThis, 'navigator', {
        configurable: true,
        value: { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148', maxTouchPoints: 5 }
      });
      T.applyLang('ja');
      assert.strictEqual(T.getUnsupportedReason(), 'mobile');
      assert(elements.get('unsupTitle').textContent.includes('スマートフォン・タブレット'));
      T.applyLang('en');
      assert(elements.get('unsupTitle').textContent.includes('Mobile Devices'));

      globalThis.window.isSecureContext = false;
      T.applyLang('ja');
      assert.strictEqual(T.getUnsupportedReason(), 'insecure');
      assert(elements.get('unsupTitle').textContent.includes('WebHID が無効'));
    } finally {
      globalThis.window.isSecureContext = origSecure;
      Object.defineProperty(globalThis, 'navigator', { configurable: true, value: origNav });
      T.applyLang('ja');
    }
    assert.strictEqual(elements.get('mainWinForm').classList.contains('is-unsupported'), false, 'restoring hid must exit unsupported view');
  }

  // --- P2-04: Shared EQ import fixtures (identical cases checked against PowerShell CLI)
  {
    const kindCode = { PK: 0, LSC: 1, HSC: 2 };
    for (const vc of SHARED_EQ_CASES.valid) {
      const res = T.parseEqText(vc.body, vc.isIni);
      assert(Math.abs(res.preampDb - vc.preampDb) <= 0.01, `P2-04 valid ${vc.name}: preamp mismatch ${res.preampDb} != ${vc.preampDb}`);
      for (let i = 0; i < vc.expectBands.length; i++) {
        const eb = vc.expectBands[i], gb = res.bands[i];
        assert.strictEqual(gb.type, kindCode[eb.kind], `P2-04 valid ${vc.name} band ${i}: type`);
        assert.strictEqual(gb.enabled, eb.enabled, `P2-04 valid ${vc.name} band ${i}: enabled`);
        assert(Math.abs(gb.fc - eb.fc) <= eb.fcTol, `P2-04 valid ${vc.name} band ${i}: fc ${gb.fc} vs ${eb.fc}`);
        assert(Math.abs(gb.gain - eb.gain) <= 0.01, `P2-04 valid ${vc.name} band ${i}: gain ${gb.gain} vs ${eb.gain}`);
        assert(Math.abs(gb.q - eb.q) <= eb.qTol, `P2-04 valid ${vc.name} band ${i}: q ${gb.q} vs ${eb.q}`);
      }
    }
    for (const ic of SHARED_EQ_CASES.invalid) {
      assert.throws(() => T.parseEqText(ic.body, ic.isIni), undefined, `P2-04 invalid ${ic.name} must throw`);
    }
  }

  // --- A factory placeholder only counts for its own slot number
  T.applyLang('ja');
  assert.strictEqual(T.displaySlotName('Profile 3', 0), 'Profile 3');
  assert.strictEqual(T.displaySlotName('Profile 3', 2), 'プロファイル 3');

  // --- Failed test-tone toggle rolls UI state back and alerts
  dev = makeFakeMixer();
  dev.fw.failSendOnce = true;
  T.state.dev = dev;
  T.state.testTone = false;
  alerts.length = 0;
  await T.toggleTestTone();
  assert.strictEqual(T.state.testTone, false, 'failed toggleTestTone must roll state.testTone back');
  assert.strictEqual(alerts.length, 1, 'failed toggleTestTone must alert user');

  // --- Failed btnFlatEq and btnClearClips must alert user instead of silently swallowing HID errors
  dev.fw.failSendOnce = true;
  alerts.length = 0;
  elements.get('btnFlatEq').dispatch('click');
  for (let i = 0; i < 200 && (alerts.length === 0 || T.state.pendingWrites > 0 || T.state.syncInFlight); i++) await sleep(5);
  assert.strictEqual(alerts.length, 1, 'failed btnFlatEq must alert user');

  T.state.clips = 7;
  elements.get('diagClips').textContent = '7 回';
  dev.fw.failSendOnce = true;
  alerts.length = 0;
  elements.get('btnClearClips').dispatch('click');
  for (let i = 0; i < 200 && (alerts.length === 0 || T.state.pendingWrites > 0); i++) await sleep(5);
  assert.strictEqual(alerts.length, 1, 'failed btnClearClips must alert user');
  assert.strictEqual(T.state.clips, 7, 'failed btnClearClips must not clear clip count');

  await T.disconnectMixer();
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
    POLL_SLOW_MS, POLL_FAST_MS, displaySlotName, applyLang, refreshBrowserWarning, getUnsupportedReason, syncMicRowEnabled, switchTab,
    openModal, closeModal, bindModalBackdrop, updateStatusUi, blockWheelValueChange,
    parseFiniteOr, truncateUtf8Bytes, crc32Bytes, packHidReport,
    formatBcd, formatFwVersionState, computeBiquad, magDbForCoeffs,
    encodeBand12, decodeBand12, parsePage0, buildParamsCmd,
    parseEqText, parseUf2Image, makePicobootCmd,
    askFlashConfirmation, rebootPicobootDeviceNormal, flashViaWebUsb, executePicobootSectors, fetchSameOriginUf2, isFlashEraseActive,
    probePicobootExistingRole, enterRxBootselManual, enterTxBootselManual, exitBootselInteractive, assertNoConcurrentBootselBeforeHidReboot,
    HELP_TOPICS_BY_LANG, resolveEqSourceLabel, markManualEqLabel, defaultSaveNameForSlot,
    withHidLock, readHidPage, syncFullDeviceState, normalizeReportView, computeEqPeaks,
    switchSlot, openSaveDialog, confirmSaveDialog, promptRenameSlot, revertUnsavedChanges, factoryResetAll, disconnectMixer,
    pollLoop, scheduleParamsSend, scheduleBandSend, sendWholeEqState, toggleTestTone,
    applyParsedEq, renderSaveSlotList, syncControlsFromState, sldMaster, sldGame, sldPc, sldMic, sldPreamp, eqSliders, eqFilterBtns
  };
"""
    instrumented_js = js_code.replace(hook_target, export_snippet + hook_target, 1)

    sample_peace_str = json.dumps(SAMPLE_PEACE.read_text(encoding="utf-8"))
    shared_eq_json = (ROOT / "tests/eq_import_cases.json").read_text(encoding="utf-8")
    ref_biquad = rbj_peak_ref(1000.0, 6.0, 1.41)

    # Valid RP2350 boot page prefix: SRAM initial SP (0x20080000), Thumb reset vector (0x10000041),
    # PICOBIN IMAGE_DEF start/end markers (0xFFFFDED3 .. 0xAB123579), followed by role string.
    rp2350_boot_hdr = struct.pack("<IIII", 0x20080000, 0x10000041, 0xFFFFDED3, 0xAB123579)
    uf2_valid = (
        make_fake_uf2_block(0x10FFFF00, 0xE48BFF57, 0xA000, 0xEE, 0, 1)
        + make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x11, 0, 2, rp2350_boot_hdr + b"Biwamasu Mixer\x00")
        + make_fake_uf2_block(0x10000100, 0xE48BFF59, 0x2000, 0x22, 1, 2)
    )
    uf2_tx_role = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x44, 0, 1, rp2350_boot_hdr + b"Biwamasu Mixer TX\x00")
    uf2_zero_payload = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x00, 0, 1)
    uf2_truncated = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x2000, 0x11, 0, 2, rp2350_boot_hdr)
    uf2_overlap_cfg = make_fake_uf2_block(0x103FD000, 0xE48BFF59, 0x2000, 0x11, 0, 1)
    uf2_rp2040 = make_fake_uf2_block(0x10000000, 0xE48BFF56, 0x2000, 0x33, 0, 1)
    uf2_no_fam_flag = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x0000, 0x11, 0, 1, rp2350_boot_hdr + b"Biwamasu Mixer\x00")
    uf2_file_flag = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x3000, 0x11, 0, 1, rp2350_boot_hdr + b"Biwamasu Mixer\x00")
    uf2_md5_flag = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0x6000, 0x11, 0, 1, rp2350_boot_hdr + b"Biwamasu Mixer\x00")
    uf2_ext_flag = make_fake_uf2_block(0x10000000, 0xE48BFF59, 0xA000, 0x11, 0, 1, rp2350_boot_hdr + b"Biwamasu Mixer\x00")

    harness = f"""
'use strict';
const assert = require('assert');
const htmlIds = new Set({json.dumps(sorted(html_ids))});
const htmlI18nKeys = {json.dumps(sorted(i18n_keys))};

function makeMockEl(id) {{
  const classes = new Set();
  const listeners = new Map();
  const children = [];
  let txt = '';
  return {{
    id,
    value: '',
    placeholder: '',
    title: '',
    children,
    get textContent() {{ return txt; }},
    set textContent(v) {{ txt = String(v === undefined || v === null ? '' : v); if (txt === '') children.length = 0; }},
    checked: false,
    disabled: false,
    width: 600,
    height: 230,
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
    appendChild: (c) => {{ children.push(c); return c; }},
    append: (...cs) => {{ children.push(...cs); }},
    click: () => {{}},
    focus: () => {{}},
    select: () => {{}},
    setPointerCapture: () => {{}},
    getContext: () => ({{
      setTransform: () => {{}}, clearRect: () => {{}}, fillRect: () => {{}}, strokeRect: () => {{}},
      beginPath: () => {{}}, moveTo: () => {{}}, lineTo: () => {{}}, stroke: () => {{}},
      fillText: () => {{}}, closePath: () => {{}}, fill: () => {{}}, rect: () => {{}}, arc: () => {{}},
      save: () => {{}}, restore: () => {{}}, setLineDash: () => {{}}
    }})
  }};
}}

const elements = new Map();
for (const id of htmlIds) elements.set(id, makeMockEl(id));
const dynamicIdPattern = /^(eqRow|eqOn|eqFiltBtn|eqFc|eqCvs|eqRng|eqGain|eqQ)\\d+$/;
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
const hidListeners = new Map();
Object.defineProperty(globalThis, 'navigator', {{
  configurable: true,
  value: {{
    hid: {{
      addEventListener: (type, fn) => {{
        if (!hidListeners.has(type)) hidListeners.set(type, []);
        hidListeners.get(type).push(fn);
      }},
      dispatch: (type, ev) => {{
        for (const fn of (hidListeners.get(type) || [])) fn(ev);
      }},
      getDevices: async () => []
    }},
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
const SHARED_EQ_CASES = {shared_eq_json};
{HID_REGRESSION_JS}
// B-01 & unified -25..+25 dB trim range: Game / PC / Mic sliders & numeric boxes all match [-25, +25] with ticks [-25, -10, 0, 10, 25]
for (const [sld, numId] of [[T.sldGame, 'numGame'], [T.sldPc, 'numPc'], [T.sldMic, 'numMic']]) {{
  assert.strictEqual(sld.minDb, -25);
  assert.strictEqual(sld.maxDb, 25);
  assert.strictEqual(sld.defaultDb, 0);
  assert.strictEqual(sld.bipolar, true);
  assert.deepStrictEqual(sld.ticks, [-25, -10, 0, 10, 25]);
}}
{{
  T.sldGame.enabled = true;
  elements.get('numGame').value = '-60.0';
  elements.get('numGame').dispatch('change', {{}});
  assert.strictEqual(T.state.gameDb, -25);
  assert.strictEqual(T.sldGame.value, -25);
  // Click thumb at left edge (x=12) and drag 1 px right (x=13) -> must stay near -25 dB (never jump)
  elements.get('cvsGame').dispatch('pointerdown', {{ button: 0, clientX: 12, pointerId: 1 }});
  elements.get('cvsGame').dispatch('pointermove', {{ buttons: 1, clientX: 13, pointerId: 1 }});
  elements.get('cvsGame').dispatch('pointerup', {{ button: 0, clientX: 13, pointerId: 1 }});
  assert(T.state.gameDb <= -24.0, `B-01: 1px drag from -25 dB jumped to ${{T.state.gameDb}}`);
  // +25.0 dB upper bound & out-of-range clamp on PC / Mic
  elements.get('numPc').value = '30.0';
  elements.get('numPc').dispatch('change', {{}});
  assert.strictEqual(T.state.pcDb, 25);
  elements.get('numMic').value = '-40.0';
  elements.get('numMic').dispatch('change', {{}});
  assert.strictEqual(T.state.micDb, -25);
  const cmd40 = T.buildParamsCmd();
  const dv40 = new DataView(cmd40.buffer);
  assert.strictEqual(dv40.getInt16(6, true), 2500);
  assert.strictEqual(dv40.getInt16(8, true), -2500);
  T.sldGame.enabled = false;
  T.state.gameDb = 0; T.sldGame.value = 0;
  T.state.pcDb = 0; T.sldPc.value = 0;
  T.state.micDb = 0; T.sldMic.value = 0;
  if (T.state.paramDebounce) {{ clearTimeout(T.state.paramDebounce); T.state.paramDebounce = null; }}
  T.state.unsentParams = false;
}}
// E-06: Double-clicking track away from thumb to lower volume must NOT reset Master to -45 dB
{{
  T.sldMaster.enabled = true;
  T.state.masterDb = -70;
  T.sldMaster.value = -70;
  const cvsM = elements.get('cvsMaster');
  cvsM.dispatch('pointerdown', {{ button: 0, clientX: 20, pointerId: 1 }});
  cvsM.dispatch('pointerup', {{ button: 0, clientX: 20, pointerId: 1 }});
  cvsM.dispatch('pointerdown', {{ button: 0, clientX: 20, pointerId: 1 }});
  cvsM.dispatch('pointerup', {{ button: 0, clientX: 20, pointerId: 1 }});
  cvsM.dispatch('dblclick', {{ button: 0, clientX: 20 }});
  assert.strictEqual(T.state.masterDb, -76, 'E-06: double-clicking track must page-step, never reset to -45 dB');
  T.sldMaster.enabled = false;
  T.state.masterDb = -45;
  T.sldMaster.value = -45;
  if (T.state.paramDebounce) {{ clearTimeout(T.state.paramDebounce); T.state.paramDebounce = null; }}
  T.state.unsentParams = false;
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

// Band 12B roundtrip (M-05: preserves 0.01 dB Gain and 4-decimal Q)
const bEnc = T.encodeBand12({{ type: 2, enabled: true, fc: 12000.25, gain: -3.24, q: 1.234 }});
assert.strictEqual(bEnc.byteLength, 12);
const bDec = T.decodeBand12(new DataView(bEnc.buffer), 0);
assert.strictEqual(bDec.type, 2);
assert.strictEqual(bDec.enabled, true);
assert.strictEqual(bDec.gain, -3.24);
assert.strictEqual(bDec.fc, 12000.25);
assert.strictEqual(bDec.q, 1.234);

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
assert.strictEqual(T.isRxMixerHid({{ productName: 'Biwamasu Mixer', collections: [{{ usagePage: 0xff42, usage: 0x01 }}] }}), false);
assert.strictEqual(T.isTxBridgeHid({{ collections: [{{ usagePage: 0xff42, usage: 0x01 }}] }}), true);
assert.strictEqual(T.isTxBridgeHid({{ productName: 'Biwamasu Mixer TX', collections: [{{ usagePage: 0xff42, usage: 0x02 }}] }}), false);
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
fakeDv.setUint8(62, 0x02); // micSendEnabled bit 1
T.parsePage0(fakeDv, false);
assert.strictEqual(T.state.micSendEnabled, true);
assert.strictEqual(elements.get('chkMicSendEn').checked, true);
assert.strictEqual(elements.get('numMic').disabled, false);
assert.strictEqual(elements.get('muteMic').disabled, false);
fakeDv.setUint8(62, 0x00);
T.parsePage0(fakeDv, false);
assert.strictEqual(T.state.micSendEnabled, false);
assert.strictEqual(elements.get('chkMicSendEn').checked, false);
assert.strictEqual(elements.get('numMic').disabled, true);
assert.strictEqual(elements.get('muteMic').disabled, true);
T.state.dev = null;

// Upper horizontal tab navigation switching check + vertical EQ slider / Preamp slider sync
assert.strictEqual(T.state.activeTab, 'mixer');
T.switchTab('eq');
assert.strictEqual(T.state.activeTab, 'eq');
assert.strictEqual(elements.get('tabBtnEq').classList.contains('active'), true);
assert.strictEqual(elements.get('pane-eq').classList.contains('active'), true);
assert.strictEqual(elements.get('pane-mixer').classList.contains('active'), false);
assert.strictEqual(T.eqSliders.length, 11);
{{
  const v0 = T.eqSliders[0];
  const cvs0 = v0.cvs;
  const inpG0 = elements.get('eqGain0');
  v0.enabled = true;
  // Mock height is 230, top=10, th=210; 0 dB is at y = 10 + (24/54)*210 = 103.33
  const y0 = v0.dbToY(0, 10, 210);
  const yUp = v0.dbToY(6, 10, 210);
  cvs0.dispatch('pointerdown', {{ button: 0, clientY: y0, pointerId: 2 }});
  cvs0.dispatch('pointermove', {{ buttons: 1, clientY: yUp, pointerId: 2 }});
  cvs0.dispatch('pointerup', {{ button: 0, clientY: yUp, pointerId: 2 }});
  assert(Math.abs(T.state.bands[0].gain - 6.0) <= 0.5, `EQ vertical slider drag expected ~+6.0 dB, got ${{T.state.bands[0].gain}}`);
  assert.strictEqual(v0.value, T.state.bands[0].gain, 'vertical slider value must track state.bands[0].gain');
  T.switchTab('eq');
  assert(Math.abs(Number(inpG0.value) - T.state.bands[0].gain) < 0.01, 'eqGain0 input must follow vertical slider');
  // Double-click thumb resets band 0 gain to 0.0 dB
  v0.enabled = true;
  const yCur = v0.dbToY(T.state.bands[0].gain, 10, 210);
  cvs0.dispatch('pointerdown', {{ button: 0, clientY: yCur, pointerId: 2 }});
  cvs0.dispatch('pointerup', {{ button: 0, clientY: yCur, pointerId: 2 }});
  cvs0.dispatch('pointerdown', {{ button: 0, clientY: yCur, pointerId: 2 }});
  cvs0.dispatch('pointerup', {{ button: 0, clientY: yCur, pointerId: 2 }});
  cvs0.dispatch('dblclick', {{ button: 0, clientY: yCur }});
  assert.strictEqual(T.state.bands[0].gain, 0, 'Double-clicking EQ vertical slider thumb must reset to 0.0 dB');
  v0.enabled = false;
  // Preamp horizontal slider <-> numeric input two-way sync
  T.sldPreamp.enabled = true;
  elements.get('numPreamp').value = '-6.5';
  elements.get('numPreamp').dispatch('change', {{}});
  assert.strictEqual(T.state.preampDb, -6.5);
  assert.strictEqual(T.sldPreamp.value, -6.5);
  T.sldPreamp.setValueFromUser(-3.0);
  assert.strictEqual(T.state.preampDb, -3.0);
  assert.strictEqual(elements.get('numPreamp').value, '-3.0');
  T.sldPreamp.setValueFromUser(0.0);
  T.sldPreamp.enabled = false;
  // Peace EQ Power Switch, Target Select Sync, Mute Checkbox & Filter Icon Button cycling
  T.state.dev = {{ opened: true, sendFeatureReport: async () => {{}} }};
  T.state.eqEnabled = false;
  T.state.eqTarget = 0;
  T.state.userMute = 0;
  T.syncControlsFromState();
  elements.get('btnEqPower').disabled = false;
  assert.strictEqual(T.state.eqEnabled, false);
  elements.get('btnEqPower').dispatch('click');
  assert.strictEqual(T.state.eqEnabled, true);
  assert.strictEqual(elements.get('btnEqPower').classList.contains('on'), true);
  assert.strictEqual(elements.get('chkEq').checked, true);
  elements.get('btnEqPower').dispatch('click');
  assert.strictEqual(T.state.eqEnabled, false);
  assert.strictEqual(elements.get('btnEqPower').classList.contains('on'), false);

  elements.get('selEqTargetEq').value = '1';
  elements.get('selEqTargetEq').dispatch('change');
  assert.strictEqual(T.state.eqTarget, 1);
  assert.strictEqual(elements.get('selEqTarget').value, '1');
  elements.get('selEqTarget').value = '0';
  elements.get('selEqTarget').dispatch('change');
  assert.strictEqual(T.state.eqTarget, 0);

  elements.get('muteGame').disabled = false;
  elements.get('muteGame').checked = true;
  elements.get('muteGame').dispatch('change');
  assert.strictEqual((T.state.userMute & 2) !== 0, true);
  elements.get('muteGame').checked = false;
  elements.get('muteGame').dispatch('change');
  assert.strictEqual((T.state.userMute & 2) !== 0, false);
  elements.get('muteGame').disabled = true;

  // Band 0 starts as LSC (type=1, q=0.71); clicking filter icon cycles LSC -> HSC -> PK (q=1.41)
  T.eqFilterBtns[0].disabled = false;
  assert.strictEqual(T.state.bands[0].type, 1);
  T.eqFilterBtns[0].dispatch('click');
  assert.strictEqual(T.state.bands[0].type, 2);
  assert.strictEqual(T.state.bands[0].q, 0.71);
  T.eqFilterBtns[0].dispatch('click');
  assert.strictEqual(T.state.bands[0].type, 0);
  assert.strictEqual(T.state.bands[0].q, 1.41);
  T.eqFilterBtns[0].dispatch('click');
  assert.strictEqual(T.state.bands[0].type, 1);
  assert.strictEqual(T.state.bands[0].q, 0.71);
  T.state.dev = null;
  T.eqFilterBtns[0].disabled = true;
  T.state.dirty = false;
  T.updateStatusUi();
  if (T.state.paramDebounce) {{ clearTimeout(T.state.paramDebounce); T.state.paramDebounce = null; }}
  if (T.state.bandDebounce) {{ clearTimeout(T.state.bandDebounce); T.state.bandDebounce = null; }}
  T.state.pendingBands.clear();
  T.state.unsentParams = false;
}}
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

// C-02: Zero-payload / unbootable UF2 must be rejected before any Flash erase
const zeroPayloadBytes = Uint8Array.from({json.dumps(list(uf2_zero_payload))});
assert.throws(() => T.parseUf2Image(zeroPayloadBytes.buffer));

const truncBytes = Uint8Array.from({json.dumps(list(uf2_truncated))});
assert.throws(() => T.parseUf2Image(truncBytes.buffer));

const overlapBytes = Uint8Array.from({json.dumps(list(uf2_overlap_cfg))});
assert.throws(() => T.parseUf2Image(overlapBytes.buffer));

const rp2040Bytes = Uint8Array.from({json.dumps(list(uf2_rp2040))});
assert.throws(() => T.parseUf2Image(rp2040Bytes.buffer), /RP2040/);

// #13: Reject missing FAMILY_ID_PRESENT (0x2000) and unsupported flags (FILE_CONTAINER / MD5 / EXTENSION_TAGS)
for (const badUf2 of [
  Uint8Array.from({json.dumps(list(uf2_no_fam_flag))}),
  Uint8Array.from({json.dumps(list(uf2_file_flag))}),
  Uint8Array.from({json.dumps(list(uf2_md5_flag))}),
  Uint8Array.from({json.dumps(list(uf2_ext_flag))}),
]) {{
  assert.throws(() => T.parseUf2Image(badUf2.buffer));
}}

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

// Mouse-wheel value increment/decrement must be disabled on focused controls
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
  await assert.rejects(
    T.rebootPicobootDeviceNormal({{ productId: 0x0003, open: async () => {{ throw new Error('must not open RP2040'); }} }}, 'TX'),
    /RP2350/
  );
  // High-3 (2): probePicobootExistingRole must detect signature in Sector 2 even when Sector 0 & 1 were erased to 0xFF
  {{
    let pendingReadAddr = 0;
    const mockPartialUsb = {{
      transferOut: async (_ep, buf) => {{
        if (buf.byteLength === 32) {{
          const dv = new DataView(buf.slice ? buf.slice(0) : buf);
          if (dv.getUint8(8) === 0x84) pendingReadAddr = dv.getUint32(16, true);
        }}
        return {{ status: 'ok', bytesWritten: buf.byteLength }};
      }},
      transferIn: async (_ep, len) => {{
        const sec = new Uint8Array(len);
        sec.fill(0xff);
        if (pendingReadAddr === 0x10002000) {{
          sec.set(new TextEncoder().encode('Biwamasu Mixer'), 64);
        }}
        return {{ status: 'ok', data: new DataView(sec.buffer) }};
      }}
    }};
    const probedRole = await T.probePicobootExistingRole(mockPartialUsb, 2, 3);
    assert.strictEqual(probedRole, 'RX', 'High-3: erased Sector 0..1 must not hide role signature in Sector 2');
  }}
  // High-3 (1): assertNoConcurrentBootselBeforeHidReboot must block dropping a second board into BOOTSEL when an RP2350 Boot is already present
  {{
    const origGetUsb = globalThis.navigator.usb.getDevices;
    globalThis.navigator.usb.getDevices = async () => [{{ vendorId: 0x2e8a, productId: 0x000f }}];
    try {{
      await assert.rejects(T.assertNoConcurrentBootselBeforeHidReboot('RX'), /RP2350 Boot/);
    }} finally {{
      globalThis.navigator.usb.getDevices = origGetUsb;
    }}
  }}
  // Manual BOOTSEL lifecycle: TX manual BOOTSEL -> HID 'connect' (or empty Exit chooser cancel) must clear manualBootselActiveRole so 2nd board (RX) is not deadlocked
  {{
    const origReqHid = globalThis.navigator.hid.requestDevice;
    const origReqUsb = globalThis.navigator.usb.requestDevice;
    const fakeTxHid = {{
      opened: false,
      collections: [{{ usagePage: T.HID_USAGE_PAGE, usage: T.TX_HID_USAGE }}],
      open: async () => {{ fakeTxHid.opened = true; }},
      close: async () => {{ fakeTxHid.opened = false; }},
      sendFeatureReport: async () => {{}}
    }};
    try {{
      globalThis.navigator.hid.requestDevice = async () => [fakeTxHid];
      await T.enterTxBootselManual();
      await assert.rejects(T.assertNoConcurrentBootselBeforeHidReboot('RX'), /RP2350 Boot/);
      // Case A: TX finishes manual UF2 copy on PC and re-enumerates as HID before user unplugs cable
      globalThis.navigator.hid.dispatch('connect', {{ device: fakeTxHid }});
      await T.assertNoConcurrentBootselBeforeHidReboot('RX');
      // Case B: TX updated across VID/PID or unplugged while in BOOTSEL -> Exit chooser canceled (NotFoundError) clears stale lock
      await T.enterTxBootselManual();
      await assert.rejects(T.assertNoConcurrentBootselBeforeHidReboot('RX'), /RP2350 Boot/);
      globalThis.navigator.usb.requestDevice = async () => {{
        const e = new Error('No device selected');
        e.name = 'NotFoundError';
        throw e;
      }};
      await T.exitBootselInteractive();
      await T.assertNoConcurrentBootselBeforeHidReboot('RX');
    }} finally {{
      globalThis.navigator.hid.requestDevice = origReqHid;
      globalThis.navigator.usb.requestDevice = origReqUsb;
    }}
  }}
  // parsePage0 polling sync: external CLI changes to eqEnabled / preampDb must redraw #cvsEqGraph and refresh #lblEqSummary & #lblModalPeak
  {{
    let graphStrokes = [];
    const origGetCtx = elements.get('cvsEqGraph').getContext;
    elements.get('cvsEqGraph').getContext = () => ({{
      setTransform: () => {{}}, clearRect: () => {{}}, fillRect: () => {{}}, strokeRect: () => {{}},
      beginPath: () => {{}}, moveTo: () => {{}}, lineTo: () => {{}}, fillText: () => {{}},
      closePath: () => {{}}, fill: () => {{}}, rect: () => {{}}, arc: () => {{}},
      save: () => {{}}, restore: () => {{}}, setLineDash: () => {{}},
      strokeStyle: '',
      stroke: function () {{ graphStrokes.push(this.strokeStyle); }}
    }});
    try {{
      T.switchTab('eq');
      T.state.bands[2].enabled = true;
      T.state.bands[2].gain = 6.0;
      T.state.eqEnabled = false;
      T.state.preampDb = 0.0;
      T.syncControlsFromState();
      assert(graphStrokes.includes('#9a9a9a'), 'Expected gray disabled EQ curve when eqEnabled=false');
      graphStrokes = [];
      const p0Buf = new Uint8Array(63);
      const p0Dv = new DataView(p0Buf.buffer);
      p0Buf.set([0x55, 0x41, 0x50, 0x32, 2, 0], 0);
      p0Buf[7] = 0x80; // eq_enabled = true on slot 0
      p0Dv.setInt16(8, -4500, true);
      p0Dv.setInt16(18, 0, true);
      p0Dv.setUint16(60, 0x0100, true);
      T.parsePage0(p0Dv, false, false);
      assert(graphStrokes.includes('#1eb800') || graphStrokes.includes('#e01414'), 'parsePage0 must redraw #cvsEqGraph when eqEnabled flips ON');
      assert(elements.get('lblModalPeak').textContent.includes('+6.0'), `Expected +6.0 dB peak before preamp cut, got ${{elements.get('lblModalPeak').textContent}}`);
      p0Dv.setInt16(18, -600, true); // external CLI sets PreampDb = -6.0 dB
      T.parsePage0(p0Dv, false, false);
      assert(elements.get('lblEqSummary').textContent.includes('Preamp -6.0 dB'), `parsePage0 must refresh #lblEqSummary when preampDb changes, got ${{elements.get('lblEqSummary').textContent}}`);
      assert(elements.get('lblModalPeak').textContent.includes('0.0'), `parsePage0 must refresh #lblModalPeak when preampDb changes, got ${{elements.get('lblModalPeak').textContent}}`);
    }} finally {{
      elements.get('cvsEqGraph').getContext = origGetCtx;
      T.state.bands[2].gain = 0.0;
      T.state.eqEnabled = false;
      T.state.preampDb = 0.0;
      T.switchTab('mixer');
    }}
  }}
  await runHidRegression();
  await T.disconnectMixer();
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


def run_powershell_cli_tests() -> dict:
    ps_exe = shutil.which("powershell") or shutil.which("pwsh")
    if not ps_exe or os.name != "nt":
        return {"cli_checked": False}
    cli_path = str(ROOT / "scripts" / "Control-BiwamasuMixer.ps1")
    sample_path = str(SAMPLE_PEACE)
    cases_path = str(ROOT / "tests" / "eq_import_cases.json")
    ps_harness = """
$ErrorActionPreference = 'Stop'
. $env:BIWAMASU_CLI_PATH -DevTestIds
if ($null -eq ('BiwamasuHid' -as [type])) { throw 'BiwamasuHid C# class did not compile' }
$sample = Parse-PeaceBandDefs -Path $env:BIWAMASU_SAMPLE_PATH
if ($sample.Bands.Count -ne 11) { throw 'sample-peace.txt band count != 11' }
$raw12 = Encode-Band12B ([PSCustomObject]@{ Kind = 'PK'; Enabled = $false; Fc = 0.0; Gain = 99.0; Q = 0.0 })
$fc = [BitConverter]::ToSingle($raw12, 4)
$q  = [BitConverter]::ToSingle($raw12, 8)
$g  = [BitConverter]::ToInt16($raw12, 2)
if ($fc -lt 10.0 -or $fc -gt 23500.0 -or $q -lt 0.10 -or $q -gt 20.0 -or $g -ne 2400) {
    throw "Disabled band clamp failed: fc=$fc q=$q g=$g"
}
$blocked = $false
try { Assert-NoExistingRp2350Bootsel @('USB:VID_2E8A&PID_000F') } catch { $blocked = $true }
if (-not $blocked) { throw 'Assert-NoExistingRp2350Bootsel failed to block' }
foreach ($badCombo in @(
    @{ Bootsel = $true; Save = $true },
    @{ Bootsel = $true; MasterDb = -30.0 },
    @{ Revert = $true; Save = $true },
    @{ Revert = $true; Slot = 2 },
    @{ TargetTx = $true; ForceSaveDuringCapture = $true }
)) {
    $rejected = $false
    try { Assert-ValidCliOptionCombinations $badCombo } catch { $rejected = $true }
    if (-not $rejected) { throw "Assert-ValidCliOptionCombinations failed to reject $($badCombo.Keys -join '+')" }
}
Assert-ValidCliOptionCombinations @{ Bootsel = $true; TargetTx = $true; DevTestIds = $true }
Assert-ValidCliOptionCombinations @{ Revert = $true; DevTestIds = $true }
$tmpDir = Join-Path ([IO.Path]::GetTempPath()) ('biwamasu-cli-' + [IO.Path]::GetRandomFileName())
New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
$cnt = 0
try {
    $shared = Get-Content -Raw -Encoding UTF8 -LiteralPath $env:BIWAMASU_CASES_PATH | ConvertFrom-Json
    foreach ($vc in $shared.valid) {
        $ext = if ($vc.isIni) { '.peace' } else { '.txt' }
        $fp = Join-Path $tmpDir ("v_$cnt$ext")
        [IO.File]::WriteAllText($fp, [string]$vc.body, [Text.UTF8Encoding]::new($false))
        $res = Parse-PeaceBandDefs -Path $fp
        if ([Math]::Abs($res.PreampDb - [double]$vc.preampDb) -gt 0.01) { throw "CLI preamp mismatch on $($vc.name)" }
        for ($i = 0; $i -lt $vc.expectBands.Count; $i++) {
            $eb = $vc.expectBands[$i]; $gb = $res.Bands[$i]
            if ($gb.Kind -ne $eb.kind -or $gb.Enabled -ne [bool]$eb.enabled) { throw "CLI kind/enabled mismatch on $($vc.name)" }
            if ([Math]::Abs($gb.Fc - [double]$eb.fc) -gt [double]$eb.fcTol) { throw "CLI Fc mismatch on $($vc.name)" }
            if ([Math]::Abs($gb.Gain - [double]$eb.gain) -gt 0.01) { throw "CLI Gain mismatch on $($vc.name)" }
            if ([Math]::Abs($gb.Q - [double]$eb.q) -gt [double]$eb.qTol) { throw "CLI Q mismatch on $($vc.name)" }
        }
        $cnt++
    }
    foreach ($ic in $shared.invalid) {
        $ext = if ($ic.isIni) { '.peace' } else { '.txt' }
        $fp = Join-Path $tmpDir ("i_$cnt$ext")
        [IO.File]::WriteAllText($fp, [string]$ic.body, [Text.UTF8Encoding]::new($false))
        $threw = $false
        try { $null = Parse-PeaceBandDefs -Path $fp } catch { $threw = $true }
        if (-not $threw) { throw "CLI failed to reject $($ic.name)" }
        $cnt++
    }
} finally {
    Remove-Item -Recurse -Force -LiteralPath $tmpDir -ErrorAction SilentlyContinue
}
[ordered]@{ cli_checked = $true; cli_eq_fixtures = $cnt } | ConvertTo-Json -Compress
"""
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", encoding="utf-8", delete=False) as tf:
        tf.write(ps_harness)
        ps_tmp = tf.name
    try:
        env = dict(os.environ)
        env["BIWAMASU_CLI_PATH"] = cli_path
        env["BIWAMASU_SAMPLE_PATH"] = sample_path
        env["BIWAMASU_CASES_PATH"] = cases_path
        cmd = [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_tmp]
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if proc.returncode != 0:
            raise AssertionError(f"PowerShell CLI test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return json.loads(proc.stdout.strip())
    finally:
        pathlib.Path(ps_tmp).unlink(missing_ok=True)


def main() -> int:
    text = WEB_HTML.read_text(encoding="utf-8")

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

    # Every data-i18n key in HTML is verified against both ja and en dictionaries in Node
    i18n_keys = set(re.findall(r'data-i18n="([A-Za-z0-9_]+)"', text))

    # Static check: trim numeric inputs must match unified -25..+25 dB range while Master remains -80..+6 dB
    for num_id in ("numGame", "numPc", "numMic"):
        assert inspector.id_attrs[num_id].get("min") == "-25", f"{num_id} min != -25"
        assert inspector.id_attrs[num_id].get("max") == "25", f"{num_id} max != 25"
    assert inspector.id_attrs["numMaster"].get("min") == "-80"
    assert inspector.id_attrs["numMaster"].get("max") == "6"

    node_res = run_node_js_tests(js_code, inspector.ids, i18n_keys)
    cli_res = run_powershell_cli_tests()

    print(json.dumps({
        "web_tool_test": "passed",
        "html_ids": len(inspector.ids),
        "checked_i18n_keys": len(i18n_keys),
        **node_res,
        **cli_res,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
